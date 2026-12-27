"""Data coordinator for Fermax Blue integration."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import Coroutine
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from ._compat import UpdateFailedUnreachable, httpx
from .api import (
    CallLogEntry,
    DeviceInfo,
    DivertResponse,
    FermaxApiError,
    FermaxAuthError,
    FermaxBlueApi,
    OpeningRecord,
    Pairing,
    describe_error,
)
from .const import (
    CALL_MODE_AUTO_RESPOND,
    CALL_MODE_NOTIFY,
    DEFAULT_CONVERSATION_TIMEOUT,
    DEFAULT_STREAM_DURATION,
    DOMAIN,
    FCM_REGISTER_RETRY_INTERVAL,
    RECORDINGS_DIR,
    SIGNAL_CALL_ENDED,
    SIGNAL_CALL_STATUS,
    SIGNAL_CAMERA_ON,
    SIGNAL_DOOR_OPENED,
    SIGNAL_DOORBELL_RING,
    WEBRTC_START_TIMEOUT,
)
from .notification import FermaxNotificationListener, _redact_notification
from .streaming import DEFAULT_SIGNALING_URL, FermaxStreamSession

_LOGGER = logging.getLogger(__name__)

DOORBELL_RESET_SECONDS = 30
# Pushes about a call taken or ended on another device, as doorbell event types (#197)
CALL_STATUS_EVENTS = {"CallAttend": "call_attended", "CallEnd": "call_ended"}
# Why a call ended, from the push's title key (#197)
CALL_END_REASONS = {
    "notification_call_answered_by_device_title": "answered_on_monitor",
    "notification_call_missed_title": "missed",
}
CAMERA_TIMEOUT_SECONDS = 90
# The server bounds unattended preview sessions by the push payload's
# PreviewTimeout field (29 s by default), independent of our local timer.
DEFAULT_PREVIEW_TIMEOUT = 29
# FCM re-delivers recent notifications when the listener reconnects after a
# reload/restart, causing phantom doorbell rings. Ignore them briefly.
NOTIFICATION_GRACE_PERIOD = 10
# Fermax lists a call, and its photo, some time after its push: seconds between
# the looks at the call log that follow a ring
RING_PHOTO_RETRY_DELAYS = (3, 5, 10, 15, 30, 60)
# The call is dated a few seconds before its push reaches us
RING_CALL_DATE_MARGIN = timedelta(seconds=15)
# Wake-up progress drawn on the waiting image: each stage creeps towards the
# next one, so the bar keeps moving while the cloud or the intercom is slow
WAKE_STAGES = {"request": (2, 30), "accepted": (30, 60), "joining": (60, 95)}
WAKE_CREEP_SECONDS = 4.0
WAKE_FAILED_SHOWN_SECONDS = 10
ALLOWED_SIGNALING_DOMAIN = ".fermax.io"


def _positive_int(value: str | int | None, default: int) -> int:
    """Parse a push payload timeout, falling back to the default when unusable."""
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _is_trusted_signaling_url(url: str) -> bool:
    """Reject signaling URLs outside known Fermax domains."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return host.endswith(ALLOWED_SIGNALING_DOMAIN) or host == "fermax.io"
    except ValueError:
        return False


class FermaxBlueCoordinator(DataUpdateCoordinator):
    """Coordinate data updates and notifications for a Fermax Blue device."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: FermaxBlueApi,
        pairing: Pairing,
        scan_interval: int = 5,
        auto_response_file: str = "",
        firebase_config: dict[str, str | int] | None = None,
        *,
        config_entry: FermaxBlueConfigEntry,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{pairing.device_id}",
            update_interval=timedelta(minutes=scan_interval),
        )
        self.api = api
        self.pairing = pairing
        # Account data this coordinator was built from; a change means reload.
        self.config_entry_data = dict(config_entry.data)
        self.device_info: DeviceInfo | None = None
        self.notification_listener: FermaxNotificationListener | None = None
        self._last_photo: bytes | None = None
        self._last_photo_id: str | None = None
        self._doorbell_ringing: bool = False
        self._ring_room_id: str | None = None
        self._camera_active: bool = False
        self._selected_preview_panel_id: str | None = None
        self._wake_lock = asyncio.Lock()
        self._session_lock = asyncio.Lock()
        # (stage, monotonic time it was reached); stage "failed" or a WAKE_STAGES key
        self._wake: tuple[str, float] | None = None

        # When the ring whose photo is still to come was heard
        self._photo_pending_since: datetime | None = None
        self._call_log_lock = asyncio.Lock()
        self._doorbell_reset_unsub: CALLBACK_TYPE | None = None
        self._camera_timeout_unsub: CALLBACK_TYPE | None = None
        self._dnd_enabled: bool | None = None
        self._last_opening: OpeningRecord | None = None
        self._last_call: CallLogEntry | None = None
        self._call_log: list[CallLogEntry] = []
        self._stream_session: FermaxStreamSession | None = None
        self._stream_start_tasks: dict[asyncio.Task[None], bool] = {}
        self._session_is_doorbell_call = False
        # (device, unit) the live session's push named, for in-call actions
        self._session_target: tuple[str, str] | None = None
        self._storage_path: Path | None = None
        self._auto_response_file = auto_response_file
        self._ring_preview = False
        self._ring_photo = False
        self._call_mode = CALL_MODE_NOTIFY
        self._stream_duration = DEFAULT_STREAM_DURATION
        self._stream_stop_unsub: CALLBACK_TYPE | None = None
        self._conversation_timeout = DEFAULT_CONVERSATION_TIMEOUT
        # Gates the go2rtc signaling endpoint for this intercom (see webrtc_bridge)
        self.webrtc_token = secrets.token_urlsafe(16)
        # MJPEG viewers currently connected: the session decodes every frame for them
        self.mjpeg_clients = 0
        # The session a WebRTC viewer joined while it was live (see _leave_after_first_frame)
        self._watched_session: FermaxStreamSession | None = None
        self._firebase_config = firebase_config or {}
        self._processed_notifications: deque[str] = deque(maxlen=100)
        self._notification_start_time: float | None = None
        # Set while push registration is failing: when the watchdog tries again
        self._push_retry_at: float | None = None
        self._push_token_refused = False

    def _background[T](self, target: Coroutine[Any, Any, T], name: str) -> asyncio.Task[T]:
        """Run a task tied to the entry: unloading it cancels the task."""
        assert self.config_entry is not None
        return self.config_entry.async_create_background_task(
            self.hass, target, f"{DOMAIN} {name}", eager_start=False
        )

    @property
    def call_mode(self) -> str:
        """Return the current call mode."""
        return self._call_mode

    @call_mode.setter
    def call_mode(self, value: str) -> None:
        """Set the call mode."""
        self._call_mode = value

    @property
    def ring_preview(self) -> bool:
        """Return whether the receive-only ring preview is enabled."""
        return self._ring_preview

    @ring_preview.setter
    def ring_preview(self, value: bool) -> None:
        """Enable or disable the receive-only ring preview."""
        self._ring_preview = value

    @property
    def ring_photo(self) -> bool:
        """Return whether a ring takes one photo of the visitor and leaves."""
        return self._ring_photo

    @ring_photo.setter
    def ring_photo(self, value: bool) -> None:
        """Enable or disable the photo on ring."""
        self._ring_photo = value

    @property
    def stream_duration(self) -> int:
        """Return the configured stream duration in seconds."""
        return self._stream_duration

    @stream_duration.setter
    def stream_duration(self, value: int) -> None:
        """Set the stream duration in seconds."""
        self._stream_duration = value

    @property
    def last_photo(self) -> bytes | None:
        """Return the last captured photo."""
        return self._last_photo

    @staticmethod
    def _overlay_snapshot_indicator(jpeg: bytes | None) -> bytes | None:
        """Burn a blue "SNAPSHOT HH:MM:SS" badge into a preview photo.

        Counterpart of the red LIVE badge in streaming.py - it lets the user
        tell a frozen still preview apart from a live stream. Recordings and
        call photos saved to /media stay clean; only the camera preview frame
        shown by the camera entity is stamped.
        """
        if not jpeg:
            return jpeg
        try:
            import io
            from datetime import datetime

            from PIL import Image, ImageDraw, ImageFont

            img = Image.open(io.BytesIO(jpeg)).convert("RGB")
            draw = ImageDraw.Draw(img)
            now = datetime.now().strftime("%H:%M:%S")
            font = ImageFont.load_default(size=16)

            # Blue "SNAPSHOT" badge top-left (the LIVE badge is red); the dot
            # is drawn as an ellipse because the default PIL font has no glyph
            # for U+25CF, and the badge width is sized to the rendered text
            text = f"SNAPSHOT {now}"
            text_w = draw.textlength(text, font=font)
            draw.rectangle([(6, 6), (26 + text_w + 8, 28)], fill=(20, 80, 180))
            draw.ellipse([(12, 12), (22, 22)], fill=(255, 255, 255))
            draw.text((26, 7), text, fill=(255, 255, 255), font=font)

            buf = io.BytesIO()
            # 90: this is a second lossy pass over an already-encoded JPEG;
            # 75 left the preview visibly softer than the /media copy
            img.save(buf, format="JPEG", quality=90)
            return buf.getvalue()
        except Exception:
            return jpeg  # Never let overlay failure lose the photo

    def _last_frame_path(self) -> Path | None:
        """Return the path for persisting the last camera frame."""
        if self._storage_path:
            return self._storage_path / f"last_frame_{self.pairing.device_id}.jpg"
        return None

    async def _save_last_photo(self, photo: bytes | None = None) -> None:
        """Persist last photo to disk for survival across restarts.

        Pass the raw (unbadged) frame explicitly: persisting the stamped
        preview would resurrect a stale SNAPSHOT timestamp on the next start.
        """
        path = self._last_frame_path()
        data = photo if photo is not None else self._last_photo
        if path and data:
            await asyncio.to_thread(path.write_bytes, data)

    async def _keep_preview(self, raw: bytes | None, notify: bool = False) -> None:
        """Show a stream's last frame as the badged preview and persist it unbadged."""
        self._last_photo = await asyncio.to_thread(self._overlay_snapshot_indicator, raw)
        if notify:
            self.async_update_listeners()
        self._background(self._save_last_photo(raw), "preview save")

    async def _save_call_photo(self, photo: bytes) -> None:
        """Save a doorbell call photo to the recordings directory."""
        from datetime import datetime

        media_root = self.hass.config.media_dirs.get("local", "/media")
        recordings_dir = Path(media_root) / RECORDINGS_DIR
        await asyncio.to_thread(recordings_dir.mkdir, parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = recordings_dir / f"{timestamp}_photo.jpg"
        await asyncio.to_thread(path.write_bytes, photo)
        _LOGGER.info("Call photo saved: %s (%d KB)", path, len(photo) // 1024)

    async def _load_last_photo(self) -> None:
        """Load persisted last photo from disk."""
        path = self._last_frame_path()
        if path:

            def _read() -> bytes | None:
                if path.exists():
                    return path.read_bytes()
                return None

            photo = await asyncio.to_thread(_read)
            if photo:
                self._last_photo = photo
                _LOGGER.info("Loaded persisted camera frame (%d bytes)", len(photo))

    @property
    def doorbell_ringing(self) -> bool:
        """Return True if the doorbell is currently ringing."""
        return self._doorbell_ringing

    @property
    def camera_active(self) -> bool:
        """Return True if camera preview is active."""
        return self._camera_active

    @property
    def dnd_enabled(self) -> bool | None:
        """Return DND state."""
        return self._dnd_enabled

    @property
    def last_opening(self) -> OpeningRecord | None:
        """Return the last door opening record."""
        return self._last_opening

    @property
    def last_call(self) -> CallLogEntry | None:
        """Return the most recent call log entry."""
        return self._last_call

    @property
    def last_call_photo_loaded(self) -> bool:
        """Return whether the photo of the last call has been downloaded."""
        return bool(
            self._photo_pending_since is None
            and self._last_call
            and self._last_call.photo_id
            and self._last_call.photo_id == self._last_photo_id
        )

    @property
    def call_log(self) -> list[CallLogEntry]:
        """Return recent call log entries."""
        return self._call_log

    @property
    def stream_session(self) -> FermaxStreamSession | None:
        """Return the active stream session, if any."""
        return self._stream_session

    async def _update_call_log(self) -> None:
        """Fetch the call log and, after a ring, the photo of that call."""
        if not (self.notification_listener and self.notification_listener.fcm_token):
            return
        # One look at a time: an older ring's slow download must not end up on
        # top of a newer ring's photo
        async with self._call_log_lock:
            try:
                call_log = await self.api.get_call_log(self.notification_listener.fcm_token)
                # Also what a refused request gives: keep the last known calls
                if not call_log:
                    return
                self._call_log = call_log
                latest = self._last_call = max(call_log, key=lambda c: c.call_date)

                # Until Fermax lists the call that just rang, the newest one is the
                # previous visitor's: keep waiting instead of taking its photo
                ring_at = self._photo_pending_since
                if ring_at is None or not latest.photo_id or latest.photo_id == self._last_photo_id:
                    return
                call_date = latest.call_date
                if call_date.tzinfo is None:
                    call_date = call_date.replace(tzinfo=UTC)
                if call_date < ring_at - RING_CALL_DATE_MARGIN:
                    return

                photo = await self.api.get_call_photo(latest.photo_id)
                if photo:
                    # Badge only the preview; the call photo saved
                    # to /media stays clean
                    self._last_photo = await asyncio.to_thread(
                        self._overlay_snapshot_indicator, photo
                    )
                    self._last_photo_id = latest.photo_id
                    # A ring heard during the download still waits for its own
                    if self._photo_pending_since == ring_at:
                        self._photo_pending_since = None
                    self._background(self._save_call_photo(photo), "call photo")
            except Exception as err:
                _LOGGER.debug("Failed to fetch call log/photo (%s)", describe_error(err))

    async def _refresh_after_ring(self, ring_at: datetime) -> None:
        """Refresh, then look at the call log until this ring's photo is in.

        With no photo by the last look, the regular poll can still find it.
        """
        await self.async_request_refresh()
        for delay in RING_PHOTO_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if self._photo_pending_since != ring_at:
                return  # Got it, or a newer ring is looking for its own
            await self._update_call_log()
            self.async_update_listeners()

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from the API.

        Only fetches device info on each poll (1 API call per 5 min).
        Photos are only fetched after a doorbell ring event to minimize
        unnecessary API requests.
        """
        try:
            device_info = await self.api.get_device_info(self.pairing.device_id)
        except FermaxAuthError as err:
            raise ConfigEntryAuthFailed(f"Fermax rejected the credentials: {err}") from err
        except FermaxApiError as err:
            raise UpdateFailed(f"Error fetching device info: {err}") from err
        except httpx.TransportError as err:
            raise UpdateFailedUnreachable(
                f"Fermax cannot be reached: {describe_error(err)}"
            ) from err
        except Exception as err:
            raise UpdateFailed(f"Unexpected error: {err}") from err

        self.device_info = device_info

        await self._update_call_log()

        # Fetch DND status
        if self.notification_listener and self.notification_listener.fcm_token:
            try:
                self._dnd_enabled = await self.api.get_dnd_status(
                    self.pairing.device_id,
                    self.notification_listener.fcm_token,
                )
            except Exception as err:
                _LOGGER.debug("Failed to fetch DND status (%s)", describe_error(err))

        # Fetch latest door opening (1 API call, lightweight)
        try:
            openings = await self.api.get_opening_history(
                self.pairing.device_id, master=self.pairing.master
            )
            if openings:
                self._last_opening = openings[0]
        except Exception as err:
            _LOGGER.debug("Failed to fetch opening history (%s)", describe_error(err))

        return {
            "device_id": device_info.device_id,
            "connection_state": device_info.connection_state,
            "status": device_info.status,
            "family": device_info.family,
            "type": device_info.device_type,
            "subtype": device_info.subtype,
            "unit_number": device_info.unit_number,
            "photocaller": device_info.photocaller,
            "streaming_mode": device_info.streaming_mode,
            "is_monitor": device_info.is_monitor,
            "wireless_signal": device_info.wireless_signal,
        }

    async def setup_notifications(self, storage_path: Path) -> None:
        """Set up the FCM notification listener."""
        self._storage_path = storage_path
        if not self._firebase_config:
            _LOGGER.info(
                "No Firebase credentials for device %s: doors and sensors work, "
                "doorbell rings and live video are off",
                self.pairing.device_id,
            )
            await self._load_last_photo()
            return
        self.notification_listener = FermaxNotificationListener(
            hass=self.hass,
            notification_callback=self._handle_notification,
            firebase_api_key=str(self._firebase_config.get("firebase_api_key", "")),
            firebase_sender_id=self._firebase_config.get("firebase_sender_id", 0),
            firebase_app_id=str(self._firebase_config.get("firebase_app_id", "")),
            firebase_project_id=str(self._firebase_config.get("firebase_project_id", "")),
            firebase_package_name=str(self._firebase_config.get("firebase_package_name", "")),
        )

        # Load persisted last photo for camera preview
        await self._load_last_photo()
        await self._register_notifications()

    async def _register_notifications(self) -> bool:
        """Register for push and start the listener; on failure schedule a retry.

        Google can refuse the registration for a while (PHONE_REGISTRATION_ERROR,
        #150). The rest of the integration works without push, so it must not
        keep the entry from loading.

        Returns False when there is no registration to listen with. A token that
        only Fermax refused still listens, and is offered again later.
        """
        assert self.notification_listener is not None
        was_stopped = self.notification_listener.is_stopped
        try:
            fcm_token = await self.notification_listener.register()
            accepted = not fcm_token or await self.api.register_app_token(fcm_token, active=True)
        except Exception as err:
            self._push_retry_at = time.monotonic() + FCM_REGISTER_RETRY_INTERVAL
            _LOGGER.warning(
                "Push registration failed for device %s (%s): doorbell notifications "
                "are off, retrying in %d minutes",
                self.pairing.device_id,
                describe_error(err),
                FCM_REGISTER_RETRY_INTERVAL // 60,
            )
            return False
        # A token only Fermax refused is offered again, also when stopped meanwhile
        self._push_retry_at = None if accepted else time.monotonic() + FCM_REGISTER_RETRY_INTERVAL
        if self.notification_listener.is_stopped and not was_stopped:
            return True  # unloaded or switched off while registering
        if fcm_token:
            if not self.notification_listener.is_started:
                self._notification_start_time = time.monotonic()
            await self.notification_listener.start()
            _LOGGER.info(
                "Notification listener started for device %s",
                self.pairing.device_id,
            )
        if not accepted:
            # Listen anyway: Fermax may still know the token from before
            # Said once: a refusal can last, and it is retried every few minutes
            _LOGGER.log(
                logging.DEBUG if self._push_token_refused else logging.WARNING,
                "Fermax did not accept the push token of device %s: doorbell "
                "notifications may not arrive, retrying in %d minutes",
                self.pairing.device_id,
                FCM_REGISTER_RETRY_INTERVAL // 60,
            )
        self._push_token_refused = not accepted
        return True

    async def start_notifications(self) -> bool:
        """Notifications switch: start the listener, registering first if that failed."""
        if self._push_retry_at is not None:
            return await self._register_notifications()
        assert self.notification_listener is not None
        await self.notification_listener.start()
        return True

    async def stop_notifications(self) -> None:
        """Stop the notification listener.

        Fermax keeps the push token active: switching it off and on again on
        every reload or restart may be what makes the app warn of a new login
        (#207). Only removing the entry turns it off.
        """
        if self.notification_listener:
            await self.notification_listener.stop()

    async def ensure_notifications_running(self) -> None:
        """Watchdog hook: revive the FCM listener if it died."""
        listener = self.notification_listener
        if listener:
            was_started = listener.is_started
            if self._push_retry_at is None:
                await listener.ensure_running()
            elif time.monotonic() >= self._push_retry_at and not listener.is_stopped:
                await self._register_notifications()
            if listener.is_started != was_started:
                # The notifications switch shows the connection: refresh it
                self.async_update_listeners()

    def _notification_owner(self, data: dict[str, Any]) -> FermaxBlueCoordinator | None:
        """Return the other intercom a push names, if it names one set up here.

        All the intercoms of an account share one push registration, so each
        hears the pushes of the others. `CallAs` carries the called unit;
        `DeviceId` is that unit too, or its street panel on a unit without
        WiFi. A push that names no intercom we know stays here: a ring is
        never dropped.
        """
        named = {data.get("CallAs"), data.get("DeviceId")}
        if self.pairing.device_id in named:
            return None
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            # An entry that is still starting has no runtime_data yet
            others: list[FermaxBlueCoordinator] = getattr(entry, "runtime_data", None) or []
            for other in others:
                if other is not self and other.pairing.device_id in named:
                    return other
        return None

    @callback
    def _handle_notification(self, notification: dict[str, Any], persistent_id: str) -> None:
        """Handle an incoming FCM doorbell notification."""
        owner = self._notification_owner(notification.get("data", notification))
        if owner is not None:
            owner._handle_notification(notification, persistent_id)
            return

        # After a reload/restart, FCM re-delivers recent notifications.
        # Ignore them during the grace period to avoid phantom doorbell rings.
        if (
            self._notification_start_time is not None
            and time.monotonic() - self._notification_start_time < NOTIFICATION_GRACE_PERIOD
        ):
            _LOGGER.debug(
                "Ignoring re-delivered notification during grace period: %s",
                persistent_id,
            )
            return

        # Skip already-processed notifications (re-delivered on FCM reconnect)
        if persistent_id in self._processed_notifications:
            _LOGGER.debug("Skipping duplicate notification: %s", persistent_id)
            return
        self._processed_notifications.append(persistent_id)

        _LOGGER.info(
            "Doorbell notification for %s: %s",
            self.pairing.device_id,
            _redact_notification(notification),
        )

        # Notification data may be nested under "data" key
        data = notification.get("data", notification)

        # ACK the notification for reliability
        fcm_message_id = (
            notification.get("fcmMessageId") or data.get("fcmMessageId") or persistent_id
        )
        notification_type = data.get("FermaxNotificationType", "")
        is_call = notification_type in ("Call", "CallAttend", "CallEnd")
        self._background(self.api.ack_notification(fcm_message_id, is_call=is_call), "push ack")

        # Start video stream based on call mode:
        # - Autoon (camera preview button): always start stream
        # - ChangeVideoSource (switch camera): the panel tears the current room
        #   down and announces a new one, so the stream has to follow it or the
        #   camera goes idle right after switching
        # - Call (doorbell): depends on call_mode setting; with the ring
        #   preview option a receive-only stream starts even in notify mode,
        #   showing the current visitor without answering the call; the ring
        #   photo option does the same but leaves at the first picture
        room_id = data.get("RoomId")
        attend = notification_type == "Call" and self._call_mode != CALL_MODE_NOTIFY
        should_stream = room_id and (
            notification_type in ("Autoon", "ChangeVideoSource")
            or attend
            or (notification_type == "Call" and (self._ring_preview or self._ring_photo))
        )
        if should_stream:
            socket_url = data.get("SocketUrl", DEFAULT_SIGNALING_URL)
            if not _is_trusted_signaling_url(socket_url):
                _LOGGER.warning(
                    "Rejected untrusted signaling URL from notification: %s",
                    socket_url,
                )
                socket_url = DEFAULT_SIGNALING_URL
            fermax_token = data.get("FermaxToken", "")
            receive_only = notification_type == "Call" and not attend
            # In-call actions go to whoever the session names: the unit itself,
            # or its street panel on a pairing whose doors hang off the panel (#185)
            own = self.pairing.device_id
            target = (data.get("DeviceId") or own, data.get("CallAs") or own)
            # A source-change push can replace a doorbell call before its room exists.
            doorbell_call = notification_type == "Call" or (
                notification_type == "ChangeVideoSource"
                and (
                    self._session_is_doorbell_call
                    or any(
                        is_call and not task.done()
                        for task, is_call in self._stream_start_tasks.items()
                    )
                )
            )
            task = self._background(
                self._start_stream(
                    room_id,
                    socket_url,
                    fermax_token,
                    receive_only=receive_only,
                    photo_only=receive_only and not self._ring_preview,
                    preview_timeout=data.get("PreviewTimeout"),
                    conversation_timeout=data.get("ConversationTimeout"),
                    session_target=target,
                    doorbell_call=doorbell_call,
                ),
                "stream start",
            )
            self._stream_start_tasks[task] = doorbell_call
            task.add_done_callback(self._stream_start_tasks.pop)
            if (
                notification_type == "Call"
                and self._call_mode == CALL_MODE_AUTO_RESPOND
                and self._auto_response_file
            ):
                self._background(self._auto_respond(self._stream_session), "auto-response")

        # Only trigger doorbell ring for actual calls, not auto-on
        if notification_type == "Call":
            self._doorbell_ringing = True
            self._ring_room_id = room_id
            ring_at = self._photo_pending_since = dt_util.utcnow()
            # photo_loaded goes false before automations hear the ring
            self.async_update_listeners()

            # Per device, whatever door rang: the push's AccessDoorKey does not
            # match the door names of every pairing type (#97). The raw key still
            # goes out with the ring so automations can tell panels apart (#115),
            # and so does the call's room, which names the panel when the key
            # can't (#215) and matches the room_id of the call's later events
            async_dispatcher_send(
                self.hass,
                SIGNAL_DOORBELL_RING.format(self.pairing.device_id),
                data.get("AccessDoorKey"),
                room_id,
            )

            # Cancel previous reset timer if still pending
            if self._doorbell_reset_unsub:
                self._doorbell_reset_unsub()

            self._doorbell_reset_unsub = async_call_later(
                self.hass, DOORBELL_RESET_SECONDS, self._end_ringing
            )

            # Trigger a data refresh and wait for the visitor's photo
            self._background(self._refresh_after_ring(ring_at), "refresh after ring")
        elif event_type := CALL_STATUS_EVENTS.get(notification_type):
            # Taken or hung up on the monitor or the app: automations hear it
            # now, and the ring of that same call stops without its timer (#197)
            async_dispatcher_send(
                self.hass,
                SIGNAL_CALL_STATUS.format(self.pairing.device_id),
                event_type,
                room_id,
                CALL_END_REASONS.get(data.get("NotificationTitleLocKey", "")),
            )
            if self._doorbell_ringing and room_id and room_id == self._ring_room_id:
                if self._doorbell_reset_unsub:
                    self._doorbell_reset_unsub()
                self._end_ringing(None)

    @callback
    def _end_ringing(self, _now: Any) -> None:
        """Reset doorbell ringing state."""
        self._doorbell_ringing = False
        async_dispatcher_send(
            self.hass,
            SIGNAL_CALL_ENDED.format(self.pairing.device_id),
        )
        self.async_set_updated_data(self.data)
        self._doorbell_reset_unsub = None

    async def open_door(self, door_name: str = "GENERAL") -> bool:
        """Open a specific door. Uses in-call endpoint if stream is active."""
        success = False
        door = self.pairing.access_doors.get(door_name)

        # If there's an active stream, use the in-call endpoint. It carries no
        # door: it opens the session's panel, so another panel's door goes direct.
        # A session on the unit itself (a WiFi monitor) is no panel's: in-call as ever
        context = self._incall_context()
        panels = {d.panel_id for d in self.pairing.access_doors.values() if d.panel_id}
        other_panel = bool(
            context
            and door
            and door.panel_id
            and context["device_id"] in panels
            and door.panel_id != context["device_id"]
        )
        if context and not other_panel:
            success = await self.api.open_door_incall(**context)
            if not success:
                _LOGGER.warning("In-call door open failed, falling back to the standard endpoint")

        if not success:
            if not door:
                for d in self.pairing.access_doors.values():
                    door = d
                    break

            if not door:
                _LOGGER.error("No accessible door found for %s", door_name)
                return False

            success = await self.api.open_door(
                self.pairing.device_id, door.access_id, door.panel_id
            )

        if success:
            async_dispatcher_send(
                self.hass,
                SIGNAL_DOOR_OPENED.format(self.pairing.device_id),
            )

        return success

    async def start_camera_preview(
        self, panel_id: str | None = None, *, raise_on_conflict: bool = False
    ) -> DivertResponse | None:
        """Start camera preview (auto-on) to view the intercom camera."""
        if not self.notification_listener or not self.notification_listener.fcm_token:
            _LOGGER.error("Cannot start camera: no FCM token available")
            return None

        # A NOWIFI home unit has no connection of its own: the request goes
        # to the street panel on the unit's behalf, as for its doors (#165)
        panel_id = panel_id or self._preview_panel_id()
        self._set_wake("request")
        try:
            # Keep the ordinary preview call unchanged; switching needs to
            # distinguish a closing session (409) from other failures.
            options = {"raise_on_conflict": True} if raise_on_conflict else {}
            result = await self.api.auto_on(
                panel_id or self.pairing.device_id,
                self.notification_listener.fcm_token,
                self.pairing.device_id if panel_id else None,
                **options,
            )
        except httpx.HTTPStatusError:
            self._set_wake("failed")
            raise
        # The push may already have started the session while auto-on answered
        if self._wake and self._wake[0] == "request":
            self._set_wake("accepted" if result else "failed")

        if result:
            self._selected_preview_panel_id = panel_id
            self._camera_active = True

            _LOGGER.info(
                "Camera preview started: %s (%s)",
                result.reason,
                result.description,
            )

            # Cancel previous camera timeout if still pending
            if self._camera_timeout_unsub:
                self._camera_timeout_unsub()

            @callback
            def _deactivate_camera(_now: Any) -> None:
                """Deactivate camera after timeout."""
                self._camera_active = False
                self.async_set_updated_data(self.data)
                self._camera_timeout_unsub = None

            self._camera_timeout_unsub = async_call_later(
                self.hass, CAMERA_TIMEOUT_SECONDS, _deactivate_camera
            )
            self.async_set_updated_data(self.data)

        return result

    @property
    def _wakes_itself(self) -> bool:
        """Whether the unit answers a preview itself, as a WiFi monitor does.

        Such a monitor can still list street panels as doors, and those refuse
        a preview asked on its behalf (#221). Only a unit without a connection
        of its own is woken through one (#165).
        """
        return bool(self.device_info and self.device_info.subtype == "WIFI")

    def _preview_panel_id(self) -> str | None:
        """Street panel to wake for a preview: the first visible panel door's, if any."""
        if self._wakes_itself:
            return None
        doors = [d for d in self.pairing.access_doors.values() if d.panel_id]
        doors.sort(key=lambda d: not d.visible)
        return doors[0].panel_id if doors else None

    @property
    def has_active_stream(self) -> bool:
        """Whether a live video session is up right now."""
        return bool(self._stream_session and self._stream_session.is_active)

    def _set_wake(self, stage: str | None) -> None:
        self._wake = (stage, time.monotonic()) if stage else None

    def wake_progress(self) -> float | None:
        """Percent of the intercom wake-up, -1 if it just failed, None when nothing is waking."""
        if self._wake is None or self.has_active_stream:
            return None
        stage, since = self._wake
        elapsed = time.monotonic() - since
        if stage == "failed":
            return -1.0 if elapsed < WAKE_FAILED_SHOWN_SECONDS else None
        if elapsed > WEBRTC_START_TIMEOUT:
            return None
        start, cap = WAKE_STAGES[stage]
        return start + (cap - start) * (1 - math.exp(-elapsed / WAKE_CREEP_SECONDS))

    def _incall_context(self) -> dict[str, Any] | None:
        """Session context for in-call actions, or None when no stream is up."""
        if not self.has_active_stream or not self._stream_session:
            return None

        device_id, call_as = self._session_target or (self.pairing.device_id,) * 2
        return {
            "device_id": device_id,
            "room_id": self._stream_session._room_id,
            "fcm_token": (
                self.notification_listener.fcm_token if self.notification_listener else None
            ),
            "call_as": call_as,
        }

    async def change_video_source(self) -> DivertResponse | None:
        """Switch the intercom to the next video source.

        Multiple visible panels need a fresh auto-on session on the next panel.
        With one panel, keep the native source-change action for its cameras.
        Mirrors open_door: while a stream is up the intercom only accepts the
        action addressed to that session, so the in-call endpoint is tried first
        and the standard one is the fallback.
        """
        panels = list(
            dict.fromkeys(
                door.panel_id
                for door in self.pairing.access_doors.values()
                if door.panel_id and door.visible
            )
        )
        if len(panels) > 1 and not self._wakes_itself:
            return await self._switch_panel_by_restart(panels)

        context = self._incall_context()
        if context:
            result = await self.api.change_video_source_incall(**context)
            if result:
                return result
            _LOGGER.warning(
                "In-call video source change failed, falling back to the standard endpoint"
            )

        if not self.notification_listener or not self.notification_listener.fcm_token:
            return None

        return await self.api.change_video_source(
            self.pairing.device_id,
            self.notification_listener.fcm_token,
        )

    async def _switch_panel_by_restart(self, panels: list[str]) -> DivertResponse | None:
        """Release the current preview before waking the next visible panel."""
        async with self._wake_lock:
            if (
                self._doorbell_ringing
                or self._session_is_doorbell_call
                or self._stream_start_tasks
                or not self.has_active_stream
            ):
                return None
            if not self.notification_listener or not self.notification_listener.fcm_token:
                return None

            current = self._session_target[0] if self._session_target else None
            if current not in panels:
                current = self._selected_preview_panel_id or self._preview_panel_id()
            index = panels.index(current) if current in panels else 0
            next_panel = panels[(index + 1) % len(panels)]

            for attr in ("_camera_timeout_unsub", "_stream_stop_unsub"):
                if unsubscribe := getattr(self, attr):
                    unsubscribe()
                    setattr(self, attr, None)
            await self.stop_stream()
            if self._stream_session is None:
                self.async_set_updated_data(self.data)

            # The cloud can still own the old room after local teardown.
            # Bound retries to the delays used by the two-panel workaround.
            for delay in (2, 4, 8, 18):
                await asyncio.sleep(delay)
                # A real call or another push may have arrived during teardown.
                if (
                    self._doorbell_ringing
                    or self._stream_start_tasks
                    or self._stream_session is not None
                ):
                    return None
                try:
                    return await self.start_camera_preview(next_panel, raise_on_conflict=True)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code != 409:
                        raise
                    _LOGGER.debug("Previous camera session is still closing")

            _LOGGER.warning("Camera panel switch failed after four auto-on conflicts")
            return None

    async def set_dnd(self, enabled: bool) -> None:
        """Set Do Not Disturb."""
        if not self.notification_listener or not self.notification_listener.fcm_token:
            return
        await self.api.set_dnd(
            self.pairing.device_id,
            self.notification_listener.fcm_token,
            enabled=enabled,
        )
        self._dnd_enabled = enabled

    async def press_f1(self) -> None:
        """Press the F1 auxiliary button, following the stream when one is up."""
        context = self._incall_context()
        if context:
            if await self.api.press_f1_incall(**context):
                return
            _LOGGER.warning("In-call F1 failed, falling back to the standard endpoint")

        await self.api.press_f1(self.pairing.device_id)

    async def call_guard(self) -> None:
        """Call the building guard."""
        await self.api.call_guard(self.pairing.device_id)

    async def set_photo_caller(self, enabled: bool) -> None:
        """Enable or disable photo caller."""
        await self.api.set_photo_caller(self.pairing.device_id, enabled=enabled)
        if self.device_info:
            self.device_info = replace(self.device_info, photocaller=enabled)

    async def _start_stream(
        self,
        room_id: str,
        signaling_url: str,
        fermax_token: str = "",
        receive_only: bool = False,
        photo_only: bool = False,
        preview_timeout: str | int | None = None,
        conversation_timeout: str | int | None = None,
        session_target: tuple[str, str] | None = None,
        *,
        doorbell_call: bool = False,
    ) -> None:
        """Start a video stream session for the given room."""
        self._conversation_timeout = _positive_int(
            conversation_timeout, DEFAULT_CONVERSATION_TIMEOUT
        )
        # In order of arrival: two rooms announced together would otherwise both
        # replace the same session, and one of them would be left running
        async with self._session_lock:
            await self.stop_stream()

            if not self.notification_listener:
                return
            fcm_token = self.notification_listener.fcm_token
            if not fcm_token:
                return
            self._set_wake("joining")
            oauth_token = fermax_token or await self.api.get_access_token()

            @callback
            def _on_stream_end() -> None:
                if self._stream_session is not session:
                    return
                # Cancel auto-stop timer if still pending
                if self._stream_stop_unsub:
                    self._stream_stop_unsub()
                    self._stream_stop_unsub = None
                # Save last frame as photo preview before releasing the session
                if session.latest_frame:
                    raw = session.latest_frame_raw
                    self._background(self._keep_preview(raw, notify=True), "stream preview")
                self._stream_session = None
                self._session_is_doorbell_call = False
                self._camera_active = False
                self.async_set_updated_data(self.data)

            media_root = self.hass.config.media_dirs.get("local", "/media")
            # Set together with the session, so the two always describe the same room
            self._session_target = session_target
            session = self._stream_session = FermaxStreamSession(
                signaling_url=signaling_url,
                oauth_token=oauth_token,
                fcm_token=fcm_token,
                room_id=room_id,
                on_end=_on_stream_end,
                media_root=media_root,
                receive_only=receive_only,
                record=not photo_only,
                full_decode=lambda: self.mjpeg_clients > 0,
            )
            self._session_is_doorbell_call = doorbell_call

        success = await session.start()
        if self._stream_session is not session:
            # A newer room replaced this one while it was starting
            return
        self._set_wake(None if success else "failed")
        if success:
            self._camera_active = True
            _LOGGER.info("Video stream started for room %s", room_id)
            self.async_set_updated_data(self.data)
            async_dispatcher_send(self.hass, SIGNAL_CAMERA_ON.format(self.pairing.device_id))

            # Schedule auto-stop after configured duration. Receive-only
            # sessions are torn down server-side after PreviewTimeout
            # (carried in the push payload, 29 s by default), so clamp the
            # local timer to it: a longer stream_duration would leave the
            # entities reporting a live stream after teardown.
            stop_after = self._stream_duration
            if receive_only:
                stop_after = min(
                    stop_after, _positive_int(preview_timeout, DEFAULT_PREVIEW_TIMEOUT)
                )
            self._schedule_stream_stop(stop_after)
            if photo_only:
                self._background(self._leave_after_first_frame(session), "ring photo")
        else:
            _LOGGER.warning("Failed to start video stream for room %s", room_id)
            self._stream_session = None
            self._session_is_doorbell_call = False
            # Otherwise the next viewer waits for this dead preview instead of waking the intercom
            self._camera_active = False
            self.async_set_updated_data(self.data)

    async def _leave_after_first_frame(self, session: FermaxStreamSession) -> None:
        """Ring photo: leave the call as soon as the first picture is in.

        With no picture the stream's own stop timer ends the session. The same
        when someone opened the camera or answered in the meantime: the photo
        is saved, but the call is theirs now.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(DEFAULT_PREVIEW_TIMEOUT):
                await session.first_frame.wait()
        if self._stream_session is not session or not (raw := session.latest_frame_raw):
            return
        self._background(self._save_call_photo(raw), "ring photo save")
        if session.picked_up or self.mjpeg_clients > 0 or self._watched_session is session:
            return
        await self.stop_stream()

    @callback
    def _schedule_stream_stop(self, seconds: int) -> None:
        """(Re)arm the local auto-stop timer of the current stream."""
        if self._stream_stop_unsub:
            self._stream_stop_unsub()

        @callback
        def _auto_stop_stream(_now: Any) -> None:
            _LOGGER.info("Stream auto-stop after %ds", seconds)
            self._stream_stop_unsub = None
            self._background(self.stop_stream(), "stream auto-stop")

        self._stream_stop_unsub = async_call_later(self.hass, seconds, _auto_stop_stream)

    async def pickup(self) -> bool:
        """Answer the current call (a viewer opened the microphone).

        The server bounds an answered call by ConversationTimeout, so the local
        timer follows it instead of the preview clamp.
        """
        session = self._stream_session
        if not session or not session.is_active:
            return False
        # An auto-on session is answered from the start; the viewer talking is
        # what turns it into a conversation, so the timer follows either way
        if not session.picked_up and not await session.pickup():
            return False
        self._schedule_stream_stop(max(self._stream_duration, self._conversation_timeout))
        return True

    async def ensure_stream(self) -> FermaxStreamSession | None:
        """Return the live session, waking the intercom when a viewer opens the camera."""
        # One wake-up at a time: a second auto-on while the first is pending
        # answers 409, and its push would replace the session being started
        async with self._wake_lock:
            if self.has_active_stream:
                self._watched_session = self._stream_session
                return self._stream_session
            # _camera_active is set by a preview request whose push has not landed yet
            if not self._camera_active and not await self.start_camera_preview():
                return None
            deadline = time.monotonic() + WEBRTC_START_TIMEOUT
            while time.monotonic() < deadline:
                await asyncio.sleep(0.1)
                if self.has_active_stream:
                    self._watched_session = self._stream_session
                    return self._stream_session
            _LOGGER.warning("Intercom did not start a stream within %ss", WEBRTC_START_TIMEOUT)
            self._set_wake("failed")
            # Otherwise the next viewer waits for this dead preview too; a room
            # still being joined is not dead
            if self._stream_session is None:
                self._camera_active = False
            return None

    async def _auto_respond(self, previous: FermaxStreamSession | None = None) -> None:
        """Send auto-response audio once the call's own session is up.

        ``previous`` is the session the ring found running, about to be replaced.
        """
        for _ in range(20):
            session = self._stream_session
            if session and session is not previous and session.is_active:
                await asyncio.sleep(1)  # Extra delay for audio transport
                if session is not self._stream_session:
                    continue  # replaced meanwhile (camera switch): wait for the new one
                if await session.send_audio(self._auto_response_file):
                    _LOGGER.info("Auto-response sent: %s", self._auto_response_file)
                else:
                    _LOGGER.warning("Auto-response not sent: the audio could not be played")
                return
            await asyncio.sleep(0.5)
        _LOGGER.warning("Auto-response not sent: the call's video did not start in time")

    async def stop_stream(self) -> None:
        """Stop the current video stream session."""
        if not (session := self._stream_session):
            return
        # Save last frame before stopping (stop() may clear internal state)
        if session.latest_frame:
            await self._keep_preview(session.latest_frame_raw)
        await session.stop()
        if self._watched_session is session:
            self._watched_session = None
        if self._stream_session is session:
            self._stream_session = None
            self._session_is_doorbell_call = False
            self._camera_active = False


type FermaxBlueConfigEntry = ConfigEntry[list[FermaxBlueCoordinator]]
