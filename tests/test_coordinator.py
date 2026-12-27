"""Tests for the Fermax Blue coordinator."""

import asyncio
import logging
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.fermax_blue.api import (
    AccessDoor,
    CallLogEntry,
    DeviceInfo,
    DivertResponse,
    FermaxApiError,
    FermaxAuthError,
    FermaxBlueApi,
    OpeningRecord,
    Pairing,
)
from custom_components.fermax_blue.const import (
    CALL_MODE_AUTO_RESPOND,
    CALL_MODE_NOTIFY,
    CALL_MODE_RECORD,
    DEFAULT_CONVERSATION_TIMEOUT,
    DEFAULT_STREAM_DURATION,
    RECORDINGS_DIR,
    SIGNAL_CALL_ENDED,
    SIGNAL_CALL_STATUS,
    SIGNAL_CAMERA_ON,
    SIGNAL_DOOR_OPENED,
    SIGNAL_DOORBELL_RING,
    WEBRTC_START_TIMEOUT,
)
from custom_components.fermax_blue.coordinator import (
    CAMERA_TIMEOUT_SECONDS,
    DEFAULT_PREVIEW_TIMEOUT,
    RING_PHOTO_RETRY_DELAYS,
    FermaxBlueCoordinator,
    _is_trusted_signaling_url,
    _positive_int,
)
from custom_components.fermax_blue.streaming import DEFAULT_SIGNALING_URL


@pytest.fixture
def mock_hass():
    """Return a mock HomeAssistant instance."""
    hass = MagicMock()
    hass.async_create_task = MagicMock()
    return hass


def _entry(hass):
    """A config entry whose background tasks go through hass.async_create_task."""
    entry = MagicMock()
    entry.async_create_background_task.side_effect = lambda hass_, target, name, eager_start=True: (
        hass.async_create_task(target) or MagicMock()
    )
    return entry


@pytest.fixture
def mock_api():
    """Return a mock API."""
    api = AsyncMock(spec=FermaxBlueApi)
    api.register_app_token = AsyncMock(return_value=True)
    api.get_device_info = AsyncMock(
        return_value=DeviceInfo(
            device_id="dev1",
            connection_state="Connected",
            status="ACTIVATED",
            family="MONITOR",
            device_type="VEO-XL",
            subtype="WIFI",
            unit_number=42,
            photocaller=True,
            streaming_mode="video_call",
            is_monitor=True,
            wireless_signal=4,
        )
    )
    api.get_dnd_status = AsyncMock(return_value=False)
    api.set_dnd = AsyncMock()
    api.press_f1 = AsyncMock()
    api.call_guard = AsyncMock()
    api.set_photo_caller = AsyncMock()
    api.get_opening_history = AsyncMock(return_value=[])
    api.ack_notification = AsyncMock()
    return api


@pytest.fixture
def pairing():
    """Return a test pairing."""
    return Pairing(
        device_id="dev1",
        tag="Home",
        installation_id="inst_1",
        access_doors={
            "GENERAL": AccessDoor(
                name="GENERAL",
                title="Portal",
                access_id={"block": 100, "subblock": -1, "number": 0},
                visible=True,
            ),
        },
    )


@pytest.fixture
def coordinator(mock_hass, mock_api, pairing):
    """Create a coordinator with patched HA internals."""
    with patch(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
        return_value=None,
    ):
        coord = FermaxBlueCoordinator.__new__(FermaxBlueCoordinator)
        coord.api = mock_api
        coord.pairing = pairing
        coord.hass = mock_hass
        coord.config_entry = _entry(mock_hass)
        coord.device_info = None
        coord.notification_listener = None
        coord._stream_session = None
        coord._stream_start_tasks = {}
        coord._session_is_doorbell_call = False
        coord._session_target = None
        coord._watched_session = None
        coord.mjpeg_clients = 0
        coord._last_photo = None
        coord._last_photo_id = None
        coord._doorbell_ringing = False
        coord._camera_active = False
        coord.data = {}
        coord.async_set_updated_data = MagicMock()
        coord.async_update_listeners = MagicMock()
        coord._wake_lock = asyncio.Lock()
        coord._session_lock = asyncio.Lock()
        coord._wake = None
        coord._last_divert_response = None
        coord._photo_pending_since = None
        coord._call_log_lock = asyncio.Lock()
        coord._call_mode = CALL_MODE_NOTIFY
        coord._auto_response_file = ""
        coord._ring_preview = False
        coord._doorbell_reset_unsub = None
        coord._camera_timeout_unsub = None
        coord._dnd_enabled = None
        coord._last_opening = None
        coord._notification_start_time = None
        coord._push_retry_at = None
        coord._processed_notifications = []
        coord.update_interval = None
    return coord


class TestCoordinatorDnd:
    """Test DND coordination."""

    @pytest.mark.asyncio
    async def test_set_dnd_calls_api(self, coordinator, mock_api):
        coordinator.notification_listener = MagicMock()
        coordinator.notification_listener.fcm_token = "tok"

        await coordinator.set_dnd(True)
        mock_api.set_dnd.assert_called_once_with("dev1", "tok", enabled=True)
        assert coordinator.dnd_enabled is True

    @pytest.mark.asyncio
    async def test_set_dnd_no_listener(self, coordinator, mock_api):
        coordinator.notification_listener = None

        await coordinator.set_dnd(True)
        mock_api.set_dnd.assert_not_called()


class TestCoordinatorF1:
    """Test F1 coordination."""

    @pytest.mark.asyncio
    async def test_press_f1_calls_api(self, coordinator, mock_api):
        await coordinator.press_f1()
        mock_api.press_f1.assert_called_once_with("dev1")


class TestCoordinatorCallGuard:
    """Test call guard coordination."""

    @pytest.mark.asyncio
    async def test_call_guard_calls_api(self, coordinator, mock_api):
        await coordinator.call_guard()
        mock_api.call_guard.assert_called_once_with("dev1")


class TestCoordinatorFcmWatchdog:
    """Test the FCM listener watchdog hook."""

    @pytest.mark.asyncio
    async def test_no_listener_is_noop(self, coordinator):
        coordinator.notification_listener = None
        await coordinator.ensure_notifications_running()

    @pytest.mark.asyncio
    async def test_delegates_to_listener(self, coordinator):
        listener = MagicMock()
        listener.ensure_running = AsyncMock(return_value=True)
        coordinator.notification_listener = listener
        coordinator._notification_start_time = 12345.0

        await coordinator.ensure_notifications_running()

        listener.ensure_running.assert_awaited_once()
        assert coordinator._notification_start_time == 12345.0

    @pytest.mark.asyncio
    async def test_publishes_a_listener_state_change(self, coordinator):
        """A listener that drops or reconnects on its own updates the switch."""
        listener = MagicMock(is_started=True)

        async def drop():
            listener.is_started = False

        listener.ensure_running = AsyncMock(side_effect=drop)
        coordinator.notification_listener = listener

        await coordinator.ensure_notifications_running()

        coordinator.async_update_listeners.assert_called_once()

    @pytest.mark.asyncio
    async def test_steady_listener_publishes_nothing(self, coordinator):
        listener = MagicMock(is_started=True)
        listener.ensure_running = AsyncMock()
        coordinator.notification_listener = listener

        await coordinator.ensure_notifications_running()

        coordinator.async_update_listeners.assert_not_called()


class TestCoordinatorPhotoCaller:
    """Test photo caller coordination."""

    @pytest.mark.asyncio
    async def test_set_photo_caller_calls_api(self, coordinator, mock_api):
        coordinator.device_info = DeviceInfo(
            device_id="dev1",
            connection_state="Connected",
            status="ACTIVATED",
            family="MONITOR",
            device_type="VEO-XL",
            subtype="WIFI",
            unit_number=42,
            photocaller=False,
            streaming_mode="video_call",
            is_monitor=True,
            wireless_signal=4,
        )

        await coordinator.set_photo_caller(True)
        mock_api.set_photo_caller.assert_called_once_with("dev1", enabled=True)
        assert coordinator.device_info.photocaller is True


class TestRingPreview:
    """The ring preview option starts a receive-only stream without answering."""

    def _ring(self, coordinator, persistent_id="n1"):
        notification = {
            "data": {
                "FermaxNotificationType": "Call",
                "RoomId": "room1",
                "SocketUrl": "https://signaling-pro-duoxme.fermax.io",
                "FermaxToken": "ftok",
                "PreviewTimeout": "29",
                "ConversationTimeout": "90",
            }
        }
        with (
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ),
        ):
            coordinator._handle_notification(notification, persistent_id)

    def test_ring_starts_receive_only_stream(self, coordinator):
        coordinator.hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())
        coordinator._ring_preview = True
        coordinator._start_stream = MagicMock()

        self._ring(coordinator)

        coordinator._start_stream.assert_called_once_with(
            "room1",
            "https://signaling-pro-duoxme.fermax.io",
            "ftok",
            receive_only=True,
            photo_only=False,
            preview_timeout="29",
            conversation_timeout="90",
            session_target=("dev1", "dev1"),
            doorbell_call=True,
        )

    def test_ring_photo_starts_a_photo_only_stream(self, coordinator):
        coordinator.hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())
        coordinator._ring_photo = True
        coordinator._start_stream = MagicMock()

        self._ring(coordinator)

        kwargs = coordinator._start_stream.call_args.kwargs
        assert (kwargs["receive_only"], kwargs["photo_only"]) == (True, True)

    def test_live_preview_wins_over_ring_photo(self, coordinator):
        coordinator.hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())
        coordinator._ring_photo = coordinator._ring_preview = True
        coordinator._start_stream = MagicMock()

        self._ring(coordinator)

        assert coordinator._start_stream.call_args.kwargs["photo_only"] is False

    @pytest.mark.asyncio
    async def test_ring_photo_leaves_at_the_first_picture(self, coordinator):
        session = MagicMock(latest_frame_raw=b"jpeg", first_frame=asyncio.Event(), picked_up=False)
        coordinator._stream_session = session
        coordinator.stop_stream = AsyncMock()
        coordinator._save_call_photo = MagicMock()
        coordinator._background = MagicMock()

        task = asyncio.ensure_future(coordinator._leave_after_first_frame(session))
        await asyncio.sleep(0)
        coordinator.stop_stream.assert_not_awaited()
        session.first_frame.set()
        await task

        coordinator._save_call_photo.assert_called_once_with(b"jpeg")
        coordinator.stop_stream.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("taken_over", ["answered", "mjpeg", "webrtc"])
    async def test_ring_photo_keeps_a_call_someone_is_on(self, coordinator, taken_over):
        session = MagicMock(
            latest_frame_raw=b"jpeg", first_frame=asyncio.Event(), picked_up=False, is_active=True
        )
        session.first_frame.set()
        coordinator._stream_session = session
        coordinator.stop_stream = AsyncMock()
        coordinator._save_call_photo = MagicMock()
        coordinator._background = MagicMock()
        if taken_over == "answered":
            session.picked_up = True
        elif taken_over == "mjpeg":
            coordinator.mjpeg_clients = 1
        else:
            assert await coordinator.ensure_stream() is session

        await coordinator._leave_after_first_frame(session)

        coordinator._save_call_photo.assert_called_once_with(b"jpeg")
        coordinator.stop_stream.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ring_photo_keeps_a_call_a_waiting_viewer_joined(self, coordinator):
        session = MagicMock(
            latest_frame_raw=b"jpeg", first_frame=asyncio.Event(), picked_up=False, is_active=True
        )
        session.first_frame.set()
        coordinator._camera_active = True  # the viewer is waiting for the ring's session
        coordinator.stop_stream = AsyncMock()
        coordinator._save_call_photo = MagicMock()
        coordinator._background = MagicMock()

        waiting = asyncio.ensure_future(coordinator.ensure_stream())
        await asyncio.sleep(0)
        coordinator._stream_session = session
        assert await waiting is session
        await coordinator._leave_after_first_frame(session)

        coordinator.stop_stream.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ring_photo_does_nothing_once_the_session_is_gone(self, coordinator):
        session = MagicMock(first_frame=asyncio.Event())
        session.first_frame.set()
        coordinator._stream_session = None
        coordinator.stop_stream = AsyncMock()

        await coordinator._leave_after_first_frame(session)

        coordinator.stop_stream.assert_not_awaited()


class TestPreviewTimeoutClamp:
    """Receive-only sessions honour the server-side PreviewTimeout ceiling."""

    async def _start(self, coordinator, *, receive_only, preview_timeout, stream_duration):
        coordinator._stream_session = None
        coordinator._stream_stop_unsub = None
        coordinator._stream_duration = stream_duration
        listener = MagicMock()
        listener.fcm_token = "tok"
        coordinator.notification_listener = listener
        session = MagicMock()
        session.start = AsyncMock(return_value=True)
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                return_value=session,
            ),
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ) as call_later,
        ):
            await coordinator._start_stream(
                "room1",
                "https://signaling-pro-duoxme.fermax.io",
                "ftok",
                receive_only=receive_only,
                preview_timeout=preview_timeout,
            )
        return call_later.call_args.args[1]

    @pytest.mark.asyncio
    async def test_photo_only_session_does_not_record_and_leaves_early(self, coordinator):
        coordinator._stream_session = None
        coordinator._stream_stop_unsub = None
        coordinator._stream_duration = 30
        coordinator.notification_listener = MagicMock(fcm_token="tok")
        coordinator._background = MagicMock(side_effect=lambda coro, _name: coro.close())
        session = MagicMock()
        session.start = AsyncMock(return_value=True)
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                return_value=session,
            ) as session_cls,
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch("custom_components.fermax_blue.coordinator.async_call_later"),
        ):
            await coordinator._start_stream(
                "room1",
                "https://signaling-pro-duoxme.fermax.io",
                "ftok",
                receive_only=True,
                photo_only=True,
            )

        assert session_cls.call_args.kwargs["record"] is False
        assert coordinator._background.call_args.args[1] == "ring photo"

    @pytest.mark.asyncio
    async def test_clamped_to_payload_timeout(self, coordinator):
        delay = await self._start(
            coordinator, receive_only=True, preview_timeout="29", stream_duration=120
        )
        assert delay == 29

    @pytest.mark.asyncio
    async def test_defaults_to_29_when_absent(self, coordinator):
        delay = await self._start(
            coordinator, receive_only=True, preview_timeout=None, stream_duration=60
        )
        assert delay == 29

    @pytest.mark.asyncio
    async def test_shorter_stream_duration_wins(self, coordinator):
        delay = await self._start(
            coordinator, receive_only=True, preview_timeout="60", stream_duration=15
        )
        assert delay == 15

    @pytest.mark.asyncio
    async def test_invalid_timeout_falls_back(self, coordinator):
        delay = await self._start(
            coordinator, receive_only=True, preview_timeout="garbage", stream_duration=120
        )
        assert delay == 29

    @pytest.mark.asyncio
    async def test_attended_stream_not_clamped(self, coordinator):
        delay = await self._start(
            coordinator, receive_only=False, preview_timeout="29", stream_duration=120
        )
        assert delay == 120


class TestOpenDoorFallback:
    """In-call door opening falls back to the standard endpoint on failure."""

    def _active_session(self, coordinator):
        session = MagicMock()
        session.is_active = True
        session._room_id = "room1"
        coordinator._stream_session = session

    @pytest.mark.asyncio
    async def test_incall_endpoint_used_during_stream(self, coordinator, mock_api):
        self._active_session(coordinator)
        mock_api.open_door_incall = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await coordinator.open_door() is True
        mock_api.open_door.assert_not_called()

    @pytest.mark.asyncio
    async def test_falls_back_when_incall_fails(self, coordinator, mock_api):
        self._active_session(coordinator)
        mock_api.open_door_incall = AsyncMock(return_value=False)
        mock_api.open_door = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await coordinator.open_door() is True
        mock_api.open_door_incall.assert_awaited_once()
        mock_api.open_door.assert_awaited_once_with(
            "dev1", {"block": 100, "subblock": -1, "number": 0}, None
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("door", "in_call"), [("street", True), ("garage", False)])
    async def test_only_the_sessions_own_panel_opens_in_call(
        self, coordinator, mock_api, door, in_call
    ):
        """The in-call request names no door, so another panel's door is opened directly."""
        coordinator.pairing = replace(
            coordinator.pairing,
            access_doors={
                "street": AccessDoor("street", "Street", {"block": 1}, True, "panel1"),
                "garage": AccessDoor("garage", "Garage", {"block": 2}, True, "panel2"),
            },
        )
        self._active_session(coordinator)
        coordinator._session_target = ("panel1", "dev1")
        mock_api.open_door_incall = AsyncMock(return_value=True)
        mock_api.open_door = AsyncMock(return_value=True)

        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await coordinator.open_door(door) is True

        assert mock_api.open_door_incall.await_count == in_call
        if not in_call:
            mock_api.open_door.assert_awaited_once_with("dev1", {"block": 2}, "panel2")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("in_call_opens", [True, False])
    async def test_monitor_that_lists_a_panel_door_still_opens_in_call(
        self, coordinator, mock_api, in_call_opens
    ):
        """A WiFi monitor's session names the monitor, never one of its panels (#221)."""
        coordinator.pairing = replace(
            coordinator.pairing,
            access_doors={"street": AccessDoor("street", "Street", {"block": 1}, True, "panel1")},
        )
        self._active_session(coordinator)
        coordinator._session_target = ("dev1", "dev1")
        mock_api.open_door_incall = AsyncMock(return_value=in_call_opens)
        mock_api.open_door = AsyncMock(return_value=True)

        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await coordinator.open_door("street") is True

        mock_api.open_door_incall.assert_awaited_once()
        assert mock_api.open_door.await_count == (not in_call_opens)

    @pytest.mark.asyncio
    async def test_standard_endpoint_without_stream(self, coordinator, mock_api):
        coordinator._stream_session = None
        mock_api.open_door = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await coordinator.open_door() is True
        mock_api.open_door_incall.assert_not_called()


class TestInCallActionRouting:
    """F1 and video source switching follow the stream, like door opening does."""

    def _active_session(self, coordinator):
        session = MagicMock()
        session.is_active = True
        session._room_id = "room1"
        coordinator._stream_session = session

    @pytest.mark.asyncio
    async def test_f1_uses_the_incall_endpoint_during_a_stream(self, coordinator, mock_api):
        self._active_session(coordinator)
        mock_api.press_f1_incall = AsyncMock(return_value=True)

        await coordinator.press_f1()

        mock_api.press_f1_incall.assert_awaited_once()
        assert mock_api.press_f1_incall.await_args.kwargs["room_id"] == "room1"
        mock_api.press_f1.assert_not_called()

    @pytest.mark.asyncio
    async def test_f1_falls_back_when_the_incall_call_fails(self, coordinator, mock_api):
        self._active_session(coordinator)
        mock_api.press_f1_incall = AsyncMock(return_value=False)

        await coordinator.press_f1()

        mock_api.press_f1_incall.assert_awaited_once()
        mock_api.press_f1.assert_awaited_once_with("dev1")

    @pytest.mark.asyncio
    async def test_f1_uses_the_standard_endpoint_without_a_stream(self, coordinator, mock_api):
        coordinator._stream_session = None
        mock_api.press_f1_incall = AsyncMock(return_value=True)

        await coordinator.press_f1()

        mock_api.press_f1_incall.assert_not_called()
        mock_api.press_f1.assert_awaited_once_with("dev1")

    @pytest.mark.asyncio
    async def test_video_source_uses_the_incall_endpoint_during_a_stream(
        self, full_coordinator, mock_api
    ):
        self._active_session(full_coordinator)
        divert = DivertResponse(
            reason="", divert_service="blueStream", code=1, description="", directed_to=""
        )
        mock_api.change_video_source_incall = AsyncMock(return_value=divert)

        assert await full_coordinator.change_video_source() is divert

        mock_api.change_video_source_incall.assert_awaited_once()
        mock_api.change_video_source.assert_not_called()

    @pytest.mark.asyncio
    async def test_video_source_falls_back_when_the_incall_call_fails(
        self, full_coordinator, mock_api
    ):
        self._active_session(full_coordinator)
        listener = MagicMock()
        listener.fcm_token = "tok"
        full_coordinator.notification_listener = listener
        divert = DivertResponse(
            reason="", divert_service="blueStream", code=1, description="", directed_to=""
        )
        mock_api.change_video_source_incall = AsyncMock(return_value=None)
        mock_api.change_video_source = AsyncMock(return_value=divert)

        assert await full_coordinator.change_video_source() is divert

        mock_api.change_video_source_incall.assert_awaited_once()
        mock_api.change_video_source.assert_awaited_once()


class TestCoordinatorScanInterval:
    """Test configurable scan interval."""

    def test_default_interval(self, mock_hass, mock_api, pairing):
        with patch(
            "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__"
        ) as mock_init:
            FermaxBlueCoordinator(mock_hass, mock_api, pairing, config_entry=_entry(mock_hass))
            call_kwargs = mock_init.call_args
            assert call_kwargs.kwargs["update_interval"].total_seconds() == 300

    def test_custom_interval(self, mock_hass, mock_api, pairing):
        with patch(
            "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__"
        ) as mock_init:
            FermaxBlueCoordinator(
                mock_hass, mock_api, pairing, scan_interval=10, config_entry=_entry(mock_hass)
            )
            call_kwargs = mock_init.call_args
            assert call_kwargs.kwargs["update_interval"].total_seconds() == 600


class TestSignalingUrlValidation:
    """Test signaling URL domain validation."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://signaling-pro-duoxme.fermax.io",
            "https://signaling.fermax.io/path",
            "wss://signaling-pro-duoxme.fermax.io",
            "https://fermax.io",
        ],
    )
    def test_trusted_urls_accepted(self, url):
        assert _is_trusted_signaling_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.com",
            "https://notfermax.io",
            "https://fermax.io.evil.com",
            "https://evil-fermax.io",
            "",
            "not-a-url",
        ],
    )
    def test_untrusted_urls_rejected(self, url):
        assert _is_trusted_signaling_url(url) is False


class TestSnapshotOverlay:
    """The blue SNAPSHOT badge burned into still previews."""

    @staticmethod
    def _jpeg() -> bytes:
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (368, 288), (0, 0, 0)).save(buf, format="JPEG")
        return buf.getvalue()

    def test_badge_is_burned_into_the_photo(self):
        import io

        from PIL import Image

        out = FermaxBlueCoordinator._overlay_snapshot_indicator(self._jpeg())

        img = Image.open(io.BytesIO(out))
        # Blue badge background, white dot (JPEG is lossy, so approximate)
        r, g, b = img.getpixel((8, 8))
        assert b > 100
        assert b > r
        r, g, b = img.getpixel((17, 17))
        assert min(r, g, b) > 180

    def test_none_passthrough(self):
        assert FermaxBlueCoordinator._overlay_snapshot_indicator(None) is None

    def test_invalid_jpeg_returned_unchanged(self):
        data = b"not a jpeg"
        assert FermaxBlueCoordinator._overlay_snapshot_indicator(data) == data


class TestPersistedPreviewIsUnbadged:
    """The frame persisted to .storage must be the raw, unstamped one.

    Persisting the badged preview would resurrect a stale SNAPSHOT
    timestamp after a restart via _load_last_photo().
    """

    @pytest.mark.asyncio
    async def test_stop_stream_persists_raw_frame(self, coordinator):
        raw = TestSnapshotOverlay._jpeg()
        session = MagicMock()
        session.latest_frame = b"badged-display-frame"
        session.latest_frame_raw = raw
        session.stop = AsyncMock()
        coordinator._stream_session = session
        coordinator._save_last_photo = MagicMock(return_value=None)
        coordinator.hass.async_create_task = MagicMock()

        await coordinator.stop_stream()

        coordinator._save_last_photo.assert_called_once_with(raw)
        # the in-memory preview still gets the badge
        assert coordinator._last_photo != raw

    @pytest.mark.asyncio
    async def test_stop_stream_draws_the_badge_off_the_loop(self, coordinator):
        session = MagicMock()
        session.latest_frame = b"display"
        session.latest_frame_raw = TestSnapshotOverlay._jpeg()
        session.stop = AsyncMock()
        coordinator._stream_session = session
        coordinator._save_last_photo = MagicMock(return_value=None)
        threads = []

        def overlay(jpeg):
            threads.append(threading.get_ident())
            return jpeg

        with patch.object(
            FermaxBlueCoordinator, "_overlay_snapshot_indicator", staticmethod(overlay)
        ):
            await coordinator.stop_stream()

        assert threads
        assert threading.get_ident() not in threads

    @pytest.mark.asyncio
    async def test_save_last_photo_prefers_explicit_photo(self, coordinator, tmp_path):
        coordinator._storage_path = tmp_path
        coordinator._last_photo = b"stamped"
        await coordinator._save_last_photo(b"raw-bytes")
        assert (tmp_path / "last_frame_dev1.jpg").read_bytes() == b"raw-bytes"

    @pytest.mark.asyncio
    async def test_save_last_photo_falls_back_to_last_photo(self, coordinator, tmp_path):
        coordinator._storage_path = tmp_path
        coordinator._last_photo = b"fallback"
        await coordinator._save_last_photo()
        assert (tmp_path / "last_frame_dev1.jpg").read_bytes() == b"fallback"


@pytest.fixture
def full_coordinator(mock_hass, mock_api, pairing):
    """Create a coordinator through the real __init__ (base class patched out).

    Unlike the hand-built ``coordinator`` fixture above, this exercises the
    real attribute initialization, so every internal field gets its true
    default (deque for processed notifications, stream duration, etc.).
    """
    with patch(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
        return_value=None,
    ):
        coord = FermaxBlueCoordinator(
            mock_hass,
            mock_api,
            pairing,
            firebase_config={"firebase_api_key": "AIza-key", "firebase_sender_id": 1},
            config_entry=_entry(mock_hass),
        )
    coord.hass = mock_hass  # normally set by the patched-out base __init__
    coord.config_entry = _entry(mock_hass)
    coord.data = {}
    coord.async_set_updated_data = MagicMock()
    coord.async_update_listeners = MagicMock()
    return coord


def _close_coro_tasks(coordinator):
    """Make hass.async_create_task close the coroutine instead of running it."""
    coordinator.hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())


class TestRingGoesToTheIntercomItNames:
    """Every intercom of the account hears every push: only the one it names rings."""

    @staticmethod
    def _sibling(coordinator, device_id):
        other = MagicMock()
        other.pairing.device_id = device_id
        entry = MagicMock()
        entry.runtime_data = [coordinator, other]
        coordinator.hass.config_entries.async_entries.return_value = [entry]
        return other

    @staticmethod
    def _push(**ids):
        return {"data": {"FermaxNotificationType": "Call", "RoomId": "room1", **ids}}

    def _rings_here(self, coordinator, push):
        _close_coro_tasks(coordinator)
        with (
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch,
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ),
        ):
            coordinator._handle_notification(push, "n1")
        return dispatch.called

    @pytest.mark.parametrize("key", ["CallAs", "DeviceId"])
    def test_ring_for_the_other_intercom_is_handed_to_it(self, full_coordinator, key):
        other = self._sibling(full_coordinator, "dev2")
        push = self._push(**{key: "dev2"})

        assert not self._rings_here(full_coordinator, push)
        other._handle_notification.assert_called_once_with(push, "n1")

    def test_ring_for_this_intercom_stays_here(self, full_coordinator):
        other = self._sibling(full_coordinator, "dev2")

        assert self._rings_here(full_coordinator, self._push(CallAs="dev1", DeviceId="panel9"))
        other._handle_notification.assert_not_called()

    def test_ring_naming_nobody_we_know_still_rings(self, full_coordinator):
        """A home unit without WiFi is named by its street panel: never drop a ring."""
        other = self._sibling(full_coordinator, "dev2")

        assert self._rings_here(full_coordinator, self._push(DeviceId="panel9"))
        other._handle_notification.assert_not_called()

    def test_ring_without_any_name_still_rings(self, full_coordinator):
        other = self._sibling(full_coordinator, "dev2")

        assert self._rings_here(full_coordinator, self._push())
        other._handle_notification.assert_not_called()

    def test_entry_still_starting_is_skipped(self, full_coordinator):
        starting = MagicMock(spec=[])  # no runtime_data yet
        full_coordinator.hass.config_entries.async_entries.return_value = [starting]

        assert self._rings_here(full_coordinator, self._push(CallAs="dev2"))


class TestMalformedSignalingUrl:
    """urlparse failures must be treated as untrusted, not crash the handler."""

    def test_malformed_url_rejected(self):
        # An unclosed IPv6 literal makes urlparse raise ValueError
        assert _is_trusted_signaling_url("http://[") is False


class TestCoordinatorDefaultsAndSetters:
    """Initial state exposed to entities, and the writable knobs."""

    def test_initial_state(self, full_coordinator):
        coord = full_coordinator
        assert coord.call_mode == CALL_MODE_NOTIFY
        assert coord.ring_preview is False
        assert coord.stream_duration == DEFAULT_STREAM_DURATION
        assert coord.last_photo is None
        assert coord.doorbell_ringing is False
        assert coord.camera_active is False
        assert coord.dnd_enabled is None
        assert coord.last_opening is None
        assert coord.last_call is None
        assert coord.call_log == []
        assert coord.stream_session is None

    def test_setters_round_trip(self, full_coordinator):
        coord = full_coordinator
        coord.call_mode = CALL_MODE_RECORD
        coord.ring_preview = True
        coord.stream_duration = 60
        assert coord.call_mode == CALL_MODE_RECORD
        assert coord.ring_preview is True
        assert coord.stream_duration == 60


class TestPhotoPersistence:
    """Disk persistence of the camera preview and doorbell call photos."""

    async def test_no_storage_path_is_noop(self, full_coordinator):
        assert full_coordinator._last_frame_path() is None
        await full_coordinator._save_last_photo(b"data")  # must not raise
        await full_coordinator._load_last_photo()
        assert full_coordinator.last_photo is None

    async def test_load_last_photo_restores_persisted_frame(self, full_coordinator, tmp_path):
        full_coordinator._storage_path = tmp_path
        (tmp_path / "last_frame_dev1.jpg").write_bytes(b"persisted-frame")
        await full_coordinator._load_last_photo()
        assert full_coordinator.last_photo == b"persisted-frame"

    async def test_load_last_photo_missing_file(self, full_coordinator, tmp_path):
        full_coordinator._storage_path = tmp_path
        await full_coordinator._load_last_photo()
        assert full_coordinator.last_photo is None

    async def test_save_call_photo_writes_to_recordings_dir(self, full_coordinator, tmp_path):
        full_coordinator.hass.config.media_dirs = {"local": str(tmp_path)}
        await full_coordinator._save_call_photo(b"call-photo")
        files = list((tmp_path / RECORDINGS_DIR).glob("*_photo.jpg"))
        assert len(files) == 1
        assert files[0].read_bytes() == b"call-photo"


class TestAsyncUpdateData:
    """Polling: device info, call log, ring-driven photo fetch, DND, history."""

    @staticmethod
    def _attach_listener(coordinator, token="tok"):
        listener = MagicMock()
        listener.fcm_token = token
        coordinator.notification_listener = listener

    async def test_device_info_poll_without_listener(self, full_coordinator, mock_api):
        data = await full_coordinator._async_update_data()

        assert data == {
            "device_id": "dev1",
            "connection_state": "Connected",
            "status": "ACTIVATED",
            "family": "MONITOR",
            "type": "VEO-XL",
            "subtype": "WIFI",
            "unit_number": 42,
            "photocaller": True,
            "streaming_mode": "video_call",
            "is_monitor": True,
            "wireless_signal": 4,
        }
        assert full_coordinator.device_info is mock_api.get_device_info.return_value
        # Without an FCM token neither the call log nor DND may be queried
        mock_api.get_call_log.assert_not_called()
        mock_api.get_dnd_status.assert_not_called()

    async def test_api_error_raises_update_failed(self, full_coordinator, mock_api):
        mock_api.get_device_info.side_effect = FermaxApiError("boom")
        with pytest.raises(UpdateFailed, match="Error fetching device info"):
            await full_coordinator._async_update_data()

    async def test_rejected_credentials_start_reauth(self, full_coordinator, mock_api):
        mock_api.get_device_info.side_effect = FermaxAuthError("invalid_grant")
        with pytest.raises(ConfigEntryAuthFailed):
            await full_coordinator._async_update_data()

    async def test_call_photo_badge_is_drawn_off_the_loop(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        _close_coro_tasks(full_coordinator)
        mock_api.get_call_log = AsyncMock(
            return_value=[CallLogEntry("c1", "dev1", datetime(2026, 8, 9), photo_id="p1")]
        )
        mock_api.get_call_photo = AsyncMock(return_value=b"photo")
        full_coordinator._photo_pending_since = datetime(2026, 8, 9, tzinfo=UTC)
        threads = []

        def overlay(jpeg):
            threads.append(threading.get_ident())
            return jpeg

        with patch.object(
            FermaxBlueCoordinator, "_overlay_snapshot_indicator", staticmethod(overlay)
        ):
            await full_coordinator._async_update_data()

        assert threads
        assert threading.get_ident() not in threads

    async def test_lost_connection_is_unavailable_not_an_error(self, full_coordinator, mock_api):
        class _Unreachable(UpdateFailed):
            """Stands in for the one of Home Assistant 2026.12."""

        mock_api.get_device_info.side_effect = httpx.ConnectError("https://x/?token=secret")
        with (
            patch(
                "custom_components.fermax_blue.coordinator.UpdateFailedUnreachable", _Unreachable
            ),
            pytest.raises(_Unreachable, match=r"cannot be reached: ConnectError$"),
        ):
            await full_coordinator._async_update_data()

    async def test_unexpected_error_raises_update_failed(self, full_coordinator, mock_api):
        mock_api.get_device_info.side_effect = ValueError("weird")
        with pytest.raises(UpdateFailed, match="Unexpected error"):
            await full_coordinator._async_update_data()

    async def test_ring_pending_fetches_newest_call_photo(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        _close_coro_tasks(full_coordinator)
        older = CallLogEntry("c1", "dev1", datetime(2026, 8, 1, 10, 0), photo_id="p1")
        newer = CallLogEntry("c2", "dev1", datetime(2026, 8, 9, 10, 0), photo_id="p2")
        mock_api.get_call_log = AsyncMock(return_value=[older, newer])
        mock_api.get_call_photo = AsyncMock(return_value=b"raw-photo")
        mock_api.get_dnd_status = AsyncMock(return_value=True)
        mock_api.get_opening_history = AsyncMock(
            return_value=[
                OpeningRecord(timestamp="2026-08-09T10:00:00Z", user="app", door="ZERO"),
            ]
        )
        full_coordinator._photo_pending_since = datetime(2026, 8, 9, tzinfo=UTC)

        await full_coordinator._async_update_data()

        mock_api.get_call_log.assert_awaited_once_with("tok")
        assert full_coordinator.last_call is newer  # newest by date, not list order
        assert full_coordinator.call_log == [older, newer]
        mock_api.get_call_photo.assert_awaited_once_with("p2")
        # Overlay is a no-op on non-JPEG bytes, so the raw photo comes through
        assert full_coordinator.last_photo == b"raw-photo"
        assert full_coordinator._last_photo_id == "p2"
        assert full_coordinator._photo_pending_since is None
        assert full_coordinator.dnd_enabled is True
        assert full_coordinator.last_opening.door == "ZERO"
        mock_api.get_opening_history.assert_awaited_once_with(
            "dev1", master=full_coordinator.pairing.master
        )
        # The clean copy is scheduled for /media persistence
        full_coordinator.hass.async_create_task.assert_called_once()

    async def test_photo_skipped_when_already_seen(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        entry = CallLogEntry("c1", "dev1", datetime(2026, 8, 9), photo_id="p1")
        mock_api.get_call_log = AsyncMock(return_value=[entry])
        full_coordinator._photo_pending_since = datetime(2026, 8, 9, tzinfo=UTC)
        full_coordinator._last_photo_id = "p1"

        await full_coordinator._async_update_data()

        mock_api.get_call_photo.assert_not_called()
        # That one is from an earlier ring: this ring's is still to come
        assert full_coordinator._photo_pending_since is not None

    async def test_previous_visitor_photo_is_not_taken_for_this_ring(
        self, full_coordinator, mock_api
    ):
        # Right after the push Fermax's list still ends at the previous call
        self._attach_listener(full_coordinator)
        ring_at = datetime(2026, 8, 9, 10, 0, 5, tzinfo=UTC)
        previous = CallLogEntry("c1", "dev1", ring_at - timedelta(hours=16), photo_id="p1")
        mock_api.get_call_log = AsyncMock(return_value=[previous])
        full_coordinator._photo_pending_since = ring_at

        await full_coordinator._async_update_data()

        mock_api.get_call_photo.assert_not_called()
        assert full_coordinator.last_photo is None
        assert full_coordinator.last_call is previous
        assert full_coordinator.last_call_photo_loaded is False
        assert full_coordinator._photo_pending_since == ring_at

    async def test_ring_waits_until_its_own_photo_is_in(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        _close_coro_tasks(full_coordinator)
        ring_at = datetime(2026, 8, 9, 10, 0, 5, tzinfo=UTC)
        previous = CallLogEntry("c1", "dev1", ring_at - timedelta(hours=16), photo_id="p1")
        # The call is dated a little before its push arrives
        listed = CallLogEntry("c2", "dev1", ring_at - timedelta(seconds=5))
        complete = replace(listed, photo_id="p2")
        mock_api.get_call_log = AsyncMock(
            side_effect=[[previous], [previous, listed], [previous, complete], [previous, complete]]
        )
        # Listed before it can be downloaded
        mock_api.get_call_photo = AsyncMock(side_effect=[None, b"raw-photo"])
        full_coordinator._photo_pending_since = ring_at
        full_coordinator.async_request_refresh = AsyncMock()
        full_coordinator.async_update_listeners = MagicMock()

        with patch(
            "custom_components.fermax_blue.coordinator.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            await full_coordinator._refresh_after_ring(ring_at)

        full_coordinator.async_request_refresh.assert_awaited_once_with()
        assert [c.args[0] for c in mock_api.get_call_photo.await_args_list] == ["p2", "p2"]
        assert full_coordinator.last_photo == b"raw-photo"
        assert full_coordinator.last_call_photo_loaded is True
        assert full_coordinator._photo_pending_since is None
        # It stops looking once the photo is in
        assert mock_api.get_call_log.await_count == 4
        assert sleep.await_count == 5
        assert full_coordinator.async_update_listeners.call_count == 4

    async def test_ring_without_photo_stops_looking(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        ring_at = datetime(2026, 8, 9, 10, 0, 5, tzinfo=UTC)
        full_coordinator._photo_pending_since = ring_at
        full_coordinator.async_request_refresh = AsyncMock()
        full_coordinator.async_update_listeners = MagicMock()

        with patch(
            "custom_components.fermax_blue.coordinator.asyncio.sleep", new_callable=AsyncMock
        ):
            await full_coordinator._refresh_after_ring(ring_at)

        assert mock_api.get_call_log.await_count == len(RING_PHOTO_RETRY_DELAYS)
        mock_api.get_call_photo.assert_not_called()

    async def test_ring_during_the_download_waits_for_its_own_photo(
        self, full_coordinator, mock_api
    ):
        self._attach_listener(full_coordinator)
        _close_coro_tasks(full_coordinator)
        ring_at = datetime(2026, 8, 9, 10, 0, 5, tzinfo=UTC)
        next_ring = ring_at + timedelta(minutes=1)
        entry = CallLogEntry("c1", "dev1", ring_at, photo_id="p1")
        mock_api.get_call_log = AsyncMock(return_value=[entry])
        full_coordinator._photo_pending_since = ring_at

        async def download(_photo_id):
            full_coordinator._photo_pending_since = next_ring
            return b"raw-photo"

        mock_api.get_call_photo = AsyncMock(side_effect=download)

        await full_coordinator._async_update_data()

        assert full_coordinator.last_photo == b"raw-photo"
        assert full_coordinator._photo_pending_since == next_ring
        assert full_coordinator.last_call_photo_loaded is False

    async def test_slow_download_does_not_replace_a_newer_rings_photo(
        self, full_coordinator, mock_api
    ):
        self._attach_listener(full_coordinator)
        _close_coro_tasks(full_coordinator)
        first_ring = datetime(2026, 8, 9, 10, 0, 5, tzinfo=UTC)
        second_ring = first_ring + timedelta(minutes=1)
        first = CallLogEntry("c1", "dev1", first_ring, photo_id="p1")
        second = CallLogEntry("c2", "dev1", second_ring, photo_id="p2")
        mock_api.get_call_log = AsyncMock(side_effect=[[first], [first, second]])
        started, release = asyncio.Event(), asyncio.Event()

        async def download(photo_id):
            if photo_id == "p1":
                started.set()
                await release.wait()
            return photo_id.encode()

        mock_api.get_call_photo = AsyncMock(side_effect=download)
        full_coordinator._photo_pending_since = first_ring
        slow = asyncio.create_task(full_coordinator._update_call_log())
        await started.wait()
        full_coordinator._photo_pending_since = second_ring
        newer = asyncio.create_task(full_coordinator._update_call_log())
        # Long enough for the newer look to start if nothing held it back
        await asyncio.sleep(0.05)
        assert mock_api.get_call_log.await_count == 1
        release.set()
        await asyncio.gather(slow, newer)

        assert full_coordinator.last_photo == b"p2"
        assert full_coordinator.last_call_photo_loaded is True

    async def test_empty_answer_keeps_the_last_known_calls(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        entry = CallLogEntry("c1", "dev1", datetime(2026, 8, 9), photo_id="p1")
        mock_api.get_call_log = AsyncMock(side_effect=[[entry], []])

        await full_coordinator._update_call_log()
        await full_coordinator._update_call_log()

        assert full_coordinator.call_log == [entry]

    async def test_photo_not_fetched_without_pending_ring(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        entry = CallLogEntry("c1", "dev1", datetime(2026, 8, 9), photo_id="p1")
        mock_api.get_call_log = AsyncMock(return_value=[entry])

        await full_coordinator._async_update_data()

        mock_api.get_call_photo.assert_not_called()
        assert full_coordinator.last_call is entry

    async def test_side_channel_failures_do_not_break_poll(self, full_coordinator, mock_api):
        self._attach_listener(full_coordinator)
        mock_api.get_call_log = AsyncMock(side_effect=RuntimeError("log down"))
        mock_api.get_dnd_status = AsyncMock(side_effect=RuntimeError("dnd down"))
        mock_api.get_opening_history = AsyncMock(side_effect=RuntimeError("history down"))

        data = await full_coordinator._async_update_data()

        assert data["device_id"] == "dev1"
        assert full_coordinator.dnd_enabled is None
        assert full_coordinator.last_opening is None


class TestNotificationLifecycle:
    """FCM listener setup and teardown, including app-token registration."""

    async def test_setup_registers_token_and_starts_listener(
        self, full_coordinator, mock_api, tmp_path
    ):
        (tmp_path / "last_frame_dev1.jpg").write_bytes(b"persisted-frame")
        listener = MagicMock(is_started=False)
        listener.register = AsyncMock(return_value="fcm_tok")
        listener.start = AsyncMock()
        with patch(
            "custom_components.fermax_blue.coordinator.FermaxNotificationListener",
            return_value=listener,
        ) as listener_cls:
            await full_coordinator.setup_notifications(tmp_path)

        callback_arg = listener_cls.call_args.kwargs["notification_callback"]
        assert callback_arg == full_coordinator._handle_notification
        mock_api.register_app_token.assert_awaited_once_with("fcm_tok", active=True)
        listener.start.assert_awaited_once()
        assert full_coordinator._notification_start_time is not None
        assert full_coordinator._storage_path == tmp_path
        # Persisted camera frame restored for the preview
        assert full_coordinator.last_photo == b"persisted-frame"

    async def test_setup_without_firebase_credentials_skips_push(
        self, full_coordinator, mock_api, tmp_path
    ):
        """Set up for doors and sensors only (#203): no listener, nothing registered."""
        (tmp_path / "last_frame_dev1.jpg").write_bytes(b"persisted-frame")
        full_coordinator._firebase_config = {}
        with patch(
            "custom_components.fermax_blue.coordinator.FermaxNotificationListener"
        ) as listener_cls:
            await full_coordinator.setup_notifications(tmp_path)

        listener_cls.assert_not_called()
        assert full_coordinator.notification_listener is None
        mock_api.register_app_token.assert_not_called()
        assert full_coordinator.last_photo == b"persisted-frame"
        # The watchdog and the unload have nothing to do
        await full_coordinator.ensure_notifications_running()
        await full_coordinator.stop_notifications()

    async def test_setup_without_token_does_not_register(
        self, full_coordinator, mock_api, tmp_path
    ):
        listener = MagicMock()
        listener.register = AsyncMock(return_value=None)
        listener.start = AsyncMock()
        with patch(
            "custom_components.fermax_blue.coordinator.FermaxNotificationListener",
            return_value=listener,
        ):
            await full_coordinator.setup_notifications(tmp_path)

        mock_api.register_app_token.assert_not_called()
        listener.start.assert_not_awaited()
        assert full_coordinator._notification_start_time is None

    async def test_setup_survives_a_failed_registration(self, full_coordinator, mock_api, tmp_path):
        """Google can refuse the registration: load without push, retry later (#150)."""
        listener = MagicMock()
        listener.register = AsyncMock(side_effect=RuntimeError("PHONE_REGISTRATION_ERROR"))
        listener.start = AsyncMock()
        with patch(
            "custom_components.fermax_blue.coordinator.FermaxNotificationListener",
            return_value=listener,
        ):
            await full_coordinator.setup_notifications(tmp_path)

        mock_api.register_app_token.assert_not_called()
        listener.start.assert_not_awaited()
        assert full_coordinator._push_retry_at > time.monotonic()

    @staticmethod
    def _unregistered(coordinator, *, register_error=None):
        listener = MagicMock(is_started=False, is_stopped=False)
        listener.register = AsyncMock(return_value="fcm_tok", side_effect=register_error)
        listener.ensure_running = AsyncMock()

        async def start():
            listener.is_started = True

        listener.start = AsyncMock(side_effect=start)
        coordinator.notification_listener = listener
        coordinator.async_update_listeners = MagicMock()
        return listener

    async def test_watchdog_retries_the_registration_when_due(self, full_coordinator, mock_api):
        listener = self._unregistered(full_coordinator)
        full_coordinator._push_retry_at = time.monotonic() - 1

        await full_coordinator.ensure_notifications_running()

        mock_api.register_app_token.assert_awaited_once_with("fcm_tok", active=True)
        listener.start.assert_awaited_once()
        assert full_coordinator._push_retry_at is None
        full_coordinator.async_update_listeners.assert_called_once()

    async def test_watchdog_waits_for_the_retry_time(self, full_coordinator):
        listener = self._unregistered(full_coordinator)
        full_coordinator._push_retry_at = time.monotonic() + 60

        await full_coordinator.ensure_notifications_running()

        listener.register.assert_not_awaited()
        listener.ensure_running.assert_not_awaited()

    async def test_watchdog_leaves_a_stopped_listener_alone(self, full_coordinator):
        listener = self._unregistered(full_coordinator)
        listener.is_stopped = True
        full_coordinator._push_retry_at = time.monotonic() - 1

        await full_coordinator.ensure_notifications_running()

        listener.register.assert_not_awaited()

    async def test_stopped_while_registering_stays_stopped(self, full_coordinator):
        """Unloaded during a retry: the listener must not come back afterwards."""
        listener = self._unregistered(full_coordinator)
        full_coordinator._push_retry_at = 0.0

        async def _register():
            listener.is_stopped = True
            return "fcm_tok"

        listener.register = AsyncMock(side_effect=_register)
        await full_coordinator.ensure_notifications_running()

        listener.start.assert_not_awaited()

    async def test_stopped_while_registering_keeps_the_retry_of_a_refused_token(
        self, full_coordinator, mock_api
    ):
        """Switched off during a retry Fermax refused: switching on offers it again."""
        listener = self._unregistered(full_coordinator)
        full_coordinator._push_retry_at = 0.0
        mock_api.register_app_token.return_value = False

        async def _register():
            listener.is_stopped = True
            return "fcm_tok"

        listener.register = AsyncMock(side_effect=_register)
        await full_coordinator.ensure_notifications_running()

        listener.start.assert_not_awaited()
        assert full_coordinator._push_retry_at > time.monotonic()

    async def test_failed_retry_is_rescheduled(self, full_coordinator, mock_api):
        self._unregistered(full_coordinator, register_error=RuntimeError("boom"))
        full_coordinator._push_retry_at = time.monotonic() - 1

        await full_coordinator.ensure_notifications_running()

        mock_api.register_app_token.assert_not_called()
        assert full_coordinator._push_retry_at > time.monotonic()

    async def test_start_notifications_registers_now_when_pending(self, full_coordinator):
        listener = self._unregistered(full_coordinator)
        full_coordinator._push_retry_at = time.monotonic() + 600

        assert await full_coordinator.start_notifications() is True
        listener.register.assert_awaited_once()
        listener.start.assert_awaited_once()

    async def test_token_refused_by_fermax_is_retried(self, full_coordinator, mock_api):
        """Listening goes on, and a retry must not reopen the replay grace period."""
        listener = self._unregistered(full_coordinator)
        mock_api.register_app_token.return_value = False
        full_coordinator._push_retry_at = 0.0

        await full_coordinator.ensure_notifications_running()

        listener.start.assert_awaited_once()
        assert full_coordinator._push_retry_at > time.monotonic()

        started_at = full_coordinator._notification_start_time
        mock_api.register_app_token.return_value = True
        full_coordinator._push_retry_at = 0.0
        await full_coordinator.ensure_notifications_running()

        assert full_coordinator._push_retry_at is None
        assert full_coordinator._notification_start_time == started_at

    async def test_switch_turns_on_while_fermax_keeps_refusing_the_token(
        self, full_coordinator, mock_api
    ):
        """The listener runs, so the switch is on; only the retry stays pending."""
        from custom_components.fermax_blue.switch import FermaxNotificationSwitch

        listener = self._unregistered(full_coordinator)
        listener.wait_started = AsyncMock()
        mock_api.register_app_token.return_value = False
        full_coordinator._push_retry_at = time.monotonic() + 600
        switch = FermaxNotificationSwitch(full_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_on()

        listener.start.assert_awaited_once()
        assert switch.is_on is True
        switch.async_write_ha_state.assert_called_once()
        assert full_coordinator._push_retry_at > time.monotonic()

    async def test_refused_token_warns_once_until_it_is_accepted(
        self, full_coordinator, mock_api, caplog
    ):
        self._unregistered(full_coordinator)

        async def _retry(accepted):
            caplog.clear()
            mock_api.register_app_token.return_value = accepted
            full_coordinator._push_retry_at = 0.0
            await full_coordinator.ensure_notifications_running()
            return [r.levelname for r in caplog.records if "did not accept" in r.message]

        with caplog.at_level(logging.DEBUG):
            assert await _retry(False) == ["WARNING"]
            assert await _retry(False) == ["DEBUG"]
            assert await _retry(True) == []
            assert await _retry(False) == ["WARNING"]

    async def test_start_notifications_reports_a_failed_registration(self, full_coordinator):
        self._unregistered(full_coordinator, register_error=RuntimeError("boom"))
        full_coordinator._push_retry_at = time.monotonic() + 600

        assert await full_coordinator.start_notifications() is False

    async def test_start_notifications_starts_a_registered_listener(self, full_coordinator):
        listener = self._unregistered(full_coordinator)

        assert await full_coordinator.start_notifications() is True
        listener.register.assert_not_awaited()
        listener.start.assert_awaited_once()

    async def test_stop_keeps_the_push_token_active(self, full_coordinator, mock_api):
        """A reload must not switch the token off and on again (#207)."""
        listener = MagicMock()
        listener.fcm_token = "fcm_tok"
        listener.stop = AsyncMock()
        full_coordinator.notification_listener = listener

        await full_coordinator.stop_notifications()

        mock_api.register_app_token.assert_not_called()
        listener.stop.assert_awaited_once()

    async def test_stop_without_listener_is_noop(self, full_coordinator, mock_api):
        await full_coordinator.stop_notifications()
        mock_api.register_app_token.assert_not_called()


class TestHandleNotification:
    """FCM push handling: dedup, grace period, ACK, ring state, stream kick-off."""

    @staticmethod
    def _call_data(**overrides):
        data = {
            "FermaxNotificationType": "Call",
            "RoomId": "room1",
            "SocketUrl": "https://signaling-pro-duoxme.fermax.io",
            "FermaxToken": "ftok",
            "PreviewTimeout": "29",
            "ConversationTimeout": "90",
        }
        data.update(overrides)
        return data

    def _fire(self, coordinator, data, persistent_id="n1"):
        with (
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch,
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ) as call_later,
        ):
            coordinator._handle_notification({"data": data}, persistent_id)
        return dispatch, call_later

    def test_grace_period_swallows_redelivered_ring(self, full_coordinator, mock_api):
        _close_coro_tasks(full_coordinator)
        full_coordinator._notification_start_time = time.monotonic()

        self._fire(full_coordinator, self._call_data())

        assert full_coordinator.doorbell_ringing is False
        mock_api.ack_notification.assert_not_called()
        assert len(full_coordinator._processed_notifications) == 0

    def test_duplicate_persistent_id_processed_once(self, full_coordinator, mock_api):
        _close_coro_tasks(full_coordinator)

        self._fire(full_coordinator, self._call_data(), persistent_id="dup")
        self._fire(full_coordinator, self._call_data(), persistent_id="dup")

        assert mock_api.ack_notification.call_count == 1
        assert list(full_coordinator._processed_notifications).count("dup") == 1

    def test_ring_marks_state_and_dispatches_device_signal(self, full_coordinator, mock_api):
        _close_coro_tasks(full_coordinator)

        dispatch, _ = self._fire(
            full_coordinator,
            self._call_data(AccessDoorKey="ZERO", RoomId="room1"),
            persistent_id="ring1",
        )

        assert full_coordinator.doorbell_ringing is True
        assert full_coordinator._photo_pending_since is not None
        dispatch.assert_called_once_with(
            full_coordinator.hass, SIGNAL_DOORBELL_RING.format("dev1"), "ZERO", "room1"
        )
        # ACK falls back to the persistent id and flags the message as a call
        mock_api.ack_notification.assert_called_once_with("ring1", is_call=True)

    def test_ring_says_the_photo_is_not_in_before_automations_hear_it(self, full_coordinator):
        _close_coro_tasks(full_coordinator)
        full_coordinator._last_call = CallLogEntry(
            "c1", "dev1", datetime(2026, 8, 9, tzinfo=UTC), photo_id="p1"
        )
        full_coordinator._last_photo_id = "p1"
        assert full_coordinator.last_call_photo_loaded is True
        order = []
        full_coordinator.async_update_listeners = MagicMock(
            side_effect=lambda: order.append(full_coordinator.last_call_photo_loaded)
        )

        with (
            patch(
                "custom_components.fermax_blue.coordinator.async_dispatcher_send",
                side_effect=lambda *_: order.append("ring"),
            ),
            patch("custom_components.fermax_blue.coordinator.async_call_later"),
        ):
            full_coordinator._handle_notification(self._call_data(), "ring-order")

        assert order == [False, "ring"]

    def test_call_taken_elsewhere_fires_and_ends_that_ring(self, full_coordinator, mock_api):
        # Answered on the monitor or the app: automations hear it now (#197)
        _close_coro_tasks(full_coordinator)
        full_coordinator.async_set_updated_data = MagicMock()
        self._fire(full_coordinator, self._call_data(), persistent_id="ring")
        timer = MagicMock()
        full_coordinator._doorbell_reset_unsub = timer

        attend = {"FermaxNotificationType": "CallAttend", "RoomId": "room1"}
        dispatch, _ = self._fire(full_coordinator, attend, persistent_id="attend")

        dispatch.assert_any_call(
            full_coordinator.hass, SIGNAL_CALL_STATUS.format("dev1"), "call_attended", "room1", None
        )
        assert full_coordinator.doorbell_ringing is False
        timer.assert_called_once()
        assert full_coordinator._doorbell_reset_unsub is None
        mock_api.ack_notification.assert_called_with("attend", is_call=True)

    def test_call_end_of_another_call_leaves_the_ring(self, full_coordinator):
        _close_coro_tasks(full_coordinator)
        self._fire(full_coordinator, self._call_data(), persistent_id="ring")

        end = {"FermaxNotificationType": "CallEnd", "RoomId": "older"}
        dispatch, _ = self._fire(full_coordinator, end, persistent_id="end")

        dispatch.assert_called_once_with(
            full_coordinator.hass, SIGNAL_CALL_STATUS.format("dev1"), "call_ended", "older", None
        )
        assert full_coordinator.doorbell_ringing is True

    @pytest.mark.parametrize(
        ("title_key", "reason"),
        [
            ("notification_call_answered_by_device_title", "answered_on_monitor"),
            ("notification_call_missed_title", "missed"),
            ("something_new", None),
        ],
    )
    def test_call_end_says_why(self, full_coordinator, title_key, reason):
        # Monitor pick-up and nobody answering both send CallEnd (#197)
        _close_coro_tasks(full_coordinator)
        end = {
            "FermaxNotificationType": "CallEnd",
            "RoomId": "room1",
            "NotificationTitleLocKey": title_key,
        }
        dispatch, _ = self._fire(full_coordinator, end, persistent_id="end")

        dispatch.assert_called_once_with(
            full_coordinator.hass, SIGNAL_CALL_STATUS.format("dev1"), "call_ended", "room1", reason
        )

    def test_ring_reset_callback_clears_state(self, full_coordinator):
        _close_coro_tasks(full_coordinator)
        full_coordinator.async_set_updated_data = MagicMock()
        full_coordinator.data = {}
        stale_timer = MagicMock()
        full_coordinator._doorbell_reset_unsub = stale_timer

        with (
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch,
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ) as call_later,
        ):
            full_coordinator._handle_notification({"data": self._call_data()}, "r1")
            assert full_coordinator.doorbell_ringing is True
            stale_timer.assert_called_once()  # pending reset timer cancelled
            reset_cb = call_later.call_args.args[2]
            reset_cb(None)

        assert full_coordinator.doorbell_ringing is False
        assert full_coordinator._doorbell_reset_unsub is None
        full_coordinator.async_set_updated_data.assert_called_once_with({})
        dispatch.assert_any_call(full_coordinator.hass, SIGNAL_CALL_ENDED.format("dev1"))

    def test_untrusted_socket_url_replaced_with_default(self, full_coordinator):
        _close_coro_tasks(full_coordinator)
        full_coordinator.ring_preview = True
        full_coordinator._start_stream = MagicMock()

        self._fire(full_coordinator, self._call_data(SocketUrl="https://evil.com"))

        assert full_coordinator._start_stream.call_args.args[1] == DEFAULT_SIGNALING_URL

    def test_autoon_starts_stream_without_ring(self, full_coordinator, mock_api):
        _close_coro_tasks(full_coordinator)
        full_coordinator._start_stream = MagicMock()

        dispatch, _ = self._fire(
            full_coordinator,
            {
                "FermaxNotificationType": "Autoon",
                "RoomId": "room9",
                "SocketUrl": "https://signaling-pro-duoxme.fermax.io",
                "FermaxToken": "ftok",
            },
            persistent_id="auto1",
        )

        assert full_coordinator._start_stream.call_args.args[0] == "room9"
        assert full_coordinator._start_stream.call_args.kwargs["receive_only"] is False
        assert full_coordinator.doorbell_ringing is False
        assert full_coordinator._photo_pending_since is None
        dispatch.assert_not_called()  # no doorbell ring signal for auto-on
        mock_api.ack_notification.assert_called_once_with("auto1", is_call=False)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("ids", "expected"),
        [
            ({"DeviceId": "panel1", "CallAs": "dev1"}, ("panel1", "dev1")),
            ({}, ("dev1", "dev1")),
        ],
    )
    async def test_incall_actions_go_to_whoever_the_session_named(
        self, full_coordinator, mock_api, ids, expected
    ):
        """A session opened through the street panel is addressed to the panel (#185)."""
        _close_coro_tasks(full_coordinator)
        full_coordinator._start_stream = MagicMock()
        self._fire(
            full_coordinator,
            {"FermaxNotificationType": "Autoon", "RoomId": "room9", **ids},
            persistent_id="auto2",
        )
        session = MagicMock()
        session.is_active = True
        session._room_id = "room9"
        full_coordinator._stream_session = session
        # what _start_stream sets next to the session
        full_coordinator._session_target = full_coordinator._start_stream.call_args.kwargs[
            "session_target"
        ]
        mock_api.change_video_source_incall = AsyncMock(return_value=MagicMock())
        mock_api.press_f1_incall = AsyncMock(return_value=True)
        mock_api.open_door_incall = AsyncMock(return_value=True)

        await full_coordinator.change_video_source()
        await full_coordinator.press_f1()
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            await full_coordinator.open_door()

        for call in (
            mock_api.change_video_source_incall,
            mock_api.press_f1_incall,
            mock_api.open_door_incall,
        ):
            sent = call.await_args.kwargs
            assert (sent["device_id"], sent["call_as"], sent["room_id"]) == (*expected, "room9")

    def test_change_video_source_push_follows_the_new_room(self, full_coordinator, mock_api):
        """Switching camera hands us a new room; the stream has to follow it."""
        _close_coro_tasks(full_coordinator)
        full_coordinator._start_stream = MagicMock()

        dispatch, _ = self._fire(
            full_coordinator,
            {
                "FermaxNotificationType": "ChangeVideoSource",
                "RoomId": "room_switched",
                "SocketUrl": "https://signaling-pro-duoxme.fermax.io",
                "FermaxToken": "ftok",
            },
            persistent_id="cvs1",
        )

        assert full_coordinator._start_stream.call_args.args[0] == "room_switched"
        assert full_coordinator._start_stream.call_args.kwargs["receive_only"] is False
        assert full_coordinator.doorbell_ringing is False
        dispatch.assert_not_called()  # switching camera is not a doorbell ring
        mock_api.ack_notification.assert_called_once_with("cvs1", is_call=False)

    def test_auto_respond_mode_schedules_response(self, full_coordinator):
        _close_coro_tasks(full_coordinator)
        full_coordinator.call_mode = CALL_MODE_AUTO_RESPOND
        full_coordinator._auto_response_file = "/config/answer.mp3"
        full_coordinator._start_stream = MagicMock()
        full_coordinator._auto_respond = MagicMock()

        self._fire(full_coordinator, self._call_data())

        assert full_coordinator._start_stream.call_args.kwargs["receive_only"] is False
        full_coordinator._auto_respond.assert_called_once_with(None)

    def test_auto_respond_skipped_without_audio_file(self, full_coordinator):
        _close_coro_tasks(full_coordinator)
        full_coordinator.call_mode = CALL_MODE_AUTO_RESPOND
        full_coordinator._auto_response_file = ""
        full_coordinator._start_stream = MagicMock()
        full_coordinator._auto_respond = MagicMock()

        self._fire(full_coordinator, self._call_data())

        full_coordinator._start_stream.assert_called_once()
        full_coordinator._auto_respond.assert_not_called()


class TestOpenDoorSelection:
    """Door lookup: named door, first-available fallback, and the empty case."""

    async def test_unknown_door_falls_back_to_first_available(self, full_coordinator, mock_api):
        mock_api.open_door = AsyncMock(return_value=True)

        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch:
            assert await full_coordinator.open_door("SIDE") is True

        mock_api.open_door.assert_awaited_once_with(
            "dev1", {"block": 100, "subblock": -1, "number": 0}, None
        )
        dispatch.assert_called_once_with(full_coordinator.hass, SIGNAL_DOOR_OPENED.format("dev1"))

    async def test_panel_door_is_opened_on_its_panel(self, full_coordinator, mock_api):
        door = AccessDoor(
            name="p",
            title="Portal",
            access_id={"block": 0, "subblock": -1, "number": 0},
            visible=True,
            panel_id="panel_1",
        )
        full_coordinator.pairing = Pairing(
            device_id="dev1", tag="Home", installation_id="inst_1", access_doors={"p": door}
        )
        mock_api.open_door = AsyncMock(return_value=True)

        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await full_coordinator.open_door("p") is True

        mock_api.open_door.assert_awaited_once_with("dev1", door.access_id, "panel_1")

    async def test_no_doors_configured_returns_false(self, full_coordinator, mock_api):
        full_coordinator.pairing = Pairing(
            device_id="dev1", tag="Home", installation_id="inst_1", access_doors={}
        )

        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch:
            assert await full_coordinator.open_door() is False

        mock_api.open_door.assert_not_called()
        dispatch.assert_not_called()

    async def test_failed_open_does_not_signal(self, full_coordinator, mock_api):
        mock_api.open_door = AsyncMock(return_value=False)

        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch:
            assert await full_coordinator.open_door() is False

        dispatch.assert_not_called()


class TestCameraPreviewLifecycle:
    """Auto-on preview: activation, timeout-driven deactivation, failures."""

    async def test_no_fcm_token_aborts(self, full_coordinator, mock_api):
        assert await full_coordinator.start_camera_preview() is None
        mock_api.auto_on.assert_not_called()

    async def test_successful_preview_activates_camera_with_timeout(
        self, full_coordinator, mock_api
    ):
        listener = MagicMock()
        listener.fcm_token = "tok"
        full_coordinator.notification_listener = listener
        divert = DivertResponse(
            reason="call_starting",
            divert_service="blueStream",
            code=1.0,
            description="Auto on is starting",
            directed_to="tok",
        )
        mock_api.auto_on = AsyncMock(return_value=divert)
        full_coordinator.async_set_updated_data = MagicMock()
        full_coordinator.data = {}
        stale_timer = MagicMock()
        full_coordinator._camera_timeout_unsub = stale_timer

        with (
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ) as call_later,
        ):
            result = await full_coordinator.start_camera_preview()
            assert result is divert
            assert full_coordinator.camera_active is True
            stale_timer.assert_called_once()  # previous timeout cancelled
            mock_api.auto_on.assert_awaited_once_with("dev1", "tok", None)
            assert call_later.call_args.args[1] == CAMERA_TIMEOUT_SECONDS
            deactivate = call_later.call_args.args[2]
            deactivate(None)

        assert full_coordinator.camera_active is False
        assert full_coordinator._camera_timeout_unsub is None
        assert full_coordinator.async_set_updated_data.call_count == 2

    async def test_nowifi_preview_wakes_the_panel_for_the_unit(self, full_coordinator, mock_api):
        """#165: a NOWIFI unit can't be woken itself; the visible panel is, on its behalf."""
        listener = MagicMock()
        listener.fcm_token = "tok"
        full_coordinator.notification_listener = listener

        def door(name, panel, visible):
            return AccessDoor(
                name=name,
                title=name,
                access_id={"block": 0, "subblock": -1, "number": 0},
                visible=visible,
                panel_id=panel,
            )

        full_coordinator.pairing = Pairing(
            device_id="dev1",
            tag="Home",
            installation_id="inst_1",
            access_doors={
                "hidden": door("hidden", "panel_hidden", False),
                "shown": door("shown", "panel_1", True),
            },
        )
        mock_api.auto_on = AsyncMock(return_value=None)

        await full_coordinator.start_camera_preview()

        mock_api.auto_on.assert_awaited_once_with("panel_1", "tok", "dev1")

    @pytest.mark.parametrize(
        ("subtype", "expected"),
        [
            # #221: a WiFi monitor answers itself; the panel it lists refuses (402).
            ("WIFI", ("dev1", "tok", None)),
            ("NOWIFI", ("panel_1", "tok", "dev1")),
        ],
    )
    async def test_preview_target_depends_on_the_unit_having_wifi(
        self, full_coordinator, mock_api, subtype, expected
    ):
        full_coordinator.notification_listener = MagicMock(fcm_token="tok")
        full_coordinator.device_info = replace(
            await mock_api.get_device_info("dev1"), subtype=subtype
        )
        full_coordinator.pairing.access_doors["street"] = AccessDoor(
            "street", "street", {}, True, panel_id="panel_1"
        )
        mock_api.auto_on = AsyncMock(return_value=None)

        await full_coordinator.start_camera_preview()

        mock_api.auto_on.assert_awaited_once_with(*expected)

    async def test_failed_auto_on_leaves_camera_off(self, full_coordinator, mock_api):
        listener = MagicMock()
        listener.fcm_token = "tok"
        full_coordinator.notification_listener = listener
        mock_api.auto_on = AsyncMock(return_value=None)

        assert await full_coordinator.start_camera_preview() is None

        assert full_coordinator.camera_active is False


class TestChangeVideoSource:
    """Video source change requires an FCM token and returns the API result."""

    async def test_no_listener_returns_none(self, full_coordinator, mock_api):
        assert await full_coordinator.change_video_source() is None
        mock_api.change_video_source.assert_not_called()

    async def test_delegates_with_token(self, full_coordinator, mock_api):
        listener = MagicMock()
        listener.fcm_token = "tok"
        full_coordinator.notification_listener = listener
        divert = DivertResponse(
            reason="call_starting",
            divert_service="blueStream",
            code=1.0,
            description="Change video source",
            directed_to="tok",
        )
        mock_api.change_video_source = AsyncMock(return_value=divert)

        assert await full_coordinator.change_video_source() is divert
        mock_api.change_video_source.assert_awaited_once_with("dev1", "tok")


class TestStreamLifecycle:
    """Stream session bring-up, auto-stop timer, and end-of-stream cleanup."""

    async def _start(
        self,
        coordinator,
        *,
        fermax_token="ftok",
        receive_only=False,
        preview_timeout=None,
        start_ok=True,
    ):
        listener = MagicMock()
        listener.fcm_token = "fcm_tok"
        coordinator.notification_listener = listener
        session = MagicMock()
        session.start = AsyncMock(return_value=start_ok)
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                return_value=session,
            ) as session_cls,
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch,
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ) as call_later,
        ):
            await coordinator._start_stream(
                "room1",
                "https://signaling-pro-duoxme.fermax.io",
                fermax_token,
                receive_only=receive_only,
                preview_timeout=preview_timeout,
            )
        return session, session_cls, dispatch, call_later

    async def test_superseded_start_keeps_the_new_session(self, full_coordinator):
        """A push that replaces a session mid-start must not be undone by its failure (#98)."""
        listener = MagicMock()
        listener.fcm_token = "fcm_tok"
        full_coordinator.notification_listener = listener
        release = asyncio.Event()
        first, second = MagicMock(), MagicMock()

        async def _first_start():
            await release.wait()
            return False  # stopped by the second push while answering

        first.start = AsyncMock(side_effect=_first_start)
        first.stop = AsyncMock(side_effect=release.set)
        first.latest_frame = None
        second.start = AsyncMock(return_value=True)
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                side_effect=[first, second],
            ),
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ),
        ):
            url = "https://signaling-pro-duoxme.fermax.io"
            starting = asyncio.create_task(full_coordinator._start_stream("room1", url))
            await asyncio.sleep(0)
            await full_coordinator._start_stream("room2", url)
            await starting

        assert full_coordinator.stream_session is second
        assert full_coordinator._camera_active is True

    async def test_rooms_announced_together_leave_only_the_last_one(self, full_coordinator):
        full_coordinator.notification_listener = MagicMock(fcm_token="fcm_tok")
        stopping = []

        def _session(**kwargs):
            session = MagicMock(latest_frame=None, room=kwargs["room_id"])

            async def _stop():
                if session not in stopping:  # like the real one, only the first call waits
                    stopping.append(session)
                    await asyncio.sleep(0.01)

            session.stop = _stop
            session.start = AsyncMock(return_value=True)
            return session

        full_coordinator._stream_session = _session(room_id="old")
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                side_effect=_session,
            ),
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch("custom_components.fermax_blue.coordinator.async_call_later"),
        ):
            url = "https://signaling-pro-duoxme.fermax.io"
            await asyncio.gather(
                full_coordinator._start_stream("room1", url, "ftok"),
                full_coordinator._start_stream("room2", url, "ftok"),
            )

        assert full_coordinator.stream_session.room == "room2"
        assert [s.room for s in stopping] == ["old", "room1"]

    async def test_old_stop_cannot_clear_a_replacement_call(self, full_coordinator):
        stopping = asyncio.Event()
        finish_stop = asyncio.Event()

        async def stop():
            stopping.set()
            await finish_stop.wait()

        old = MagicMock(latest_frame=None, stop=AsyncMock(side_effect=stop))
        call = MagicMock(is_active=True)
        full_coordinator._stream_session = old
        task = asyncio.create_task(full_coordinator.stop_stream())
        await stopping.wait()
        full_coordinator._stream_session = call
        full_coordinator._watched_session = call
        full_coordinator._session_is_doorbell_call = True
        full_coordinator._camera_active = True
        finish_stop.set()
        await task

        assert full_coordinator.stream_session is call
        assert full_coordinator._watched_session is call
        assert full_coordinator._session_is_doorbell_call
        assert full_coordinator.camera_active

    async def test_no_listener_never_builds_session(self, full_coordinator):
        with (
            patch("custom_components.fermax_blue.coordinator.FermaxStreamSession") as session_cls,
        ):
            await full_coordinator._start_stream("room1", "https://signaling-pro-duoxme.fermax.io")

        session_cls.assert_not_called()
        assert full_coordinator.stream_session is None

    async def test_no_fcm_token_never_builds_session(self, full_coordinator, mock_api):
        listener = MagicMock()
        listener.fcm_token = None
        full_coordinator.notification_listener = listener

        with (
            patch("custom_components.fermax_blue.coordinator.FermaxStreamSession") as session_cls,
        ):
            await full_coordinator._start_stream("room1", "https://signaling-pro-duoxme.fermax.io")

        session_cls.assert_not_called()
        mock_api.get_access_token.assert_not_called()

    async def test_oauth_token_fetched_when_no_push_token(self, full_coordinator, mock_api):
        mock_api.get_access_token = AsyncMock(return_value="oauth-tok")

        _, session_cls, dispatch, _ = await self._start(full_coordinator, fermax_token="")

        assert session_cls.call_args.kwargs["oauth_token"] == "oauth-tok"
        assert session_cls.call_args.kwargs["fcm_token"] == "fcm_tok"
        assert full_coordinator.camera_active is True
        dispatch.assert_called_once_with(full_coordinator.hass, SIGNAL_CAMERA_ON.format("dev1"))

    async def test_push_token_used_directly(self, full_coordinator, mock_api):
        _, session_cls, _, _ = await self._start(full_coordinator, fermax_token="ftok")

        assert session_cls.call_args.kwargs["oauth_token"] == "ftok"
        mock_api.get_access_token.assert_not_called()

    async def test_start_publishes_streaming_state(self, full_coordinator):
        """Entities must see the live session at once, not on the next poll (#115)."""
        await self._start(full_coordinator, fermax_token="ftok")

        full_coordinator.async_set_updated_data.assert_called_once_with({})

    async def test_start_failure_clears_session(self, full_coordinator):
        full_coordinator._camera_active = True  # set by the preview request that woke it
        _, _, dispatch, call_later = await self._start(full_coordinator, start_ok=False)

        assert full_coordinator.stream_session is None
        assert full_coordinator.camera_active is False
        dispatch.assert_not_called()
        call_later.assert_not_called()

    async def test_zero_preview_timeout_falls_back_to_default(self, full_coordinator):
        full_coordinator.stream_duration = 120

        _, _, _, call_later = await self._start(
            full_coordinator, receive_only=True, preview_timeout="0"
        )

        assert call_later.call_args.args[1] == DEFAULT_PREVIEW_TIMEOUT

    async def test_auto_stop_timer_stops_stream(self, full_coordinator):
        _, _, _, call_later = await self._start(full_coordinator)
        auto_stop = call_later.call_args.args[2]
        _close_coro_tasks(full_coordinator)
        full_coordinator.stop_stream = MagicMock()

        auto_stop(None)

        assert full_coordinator._stream_stop_unsub is None
        full_coordinator.stop_stream.assert_called_once()

    async def test_stream_end_saves_preview_and_resets_state(self, full_coordinator):
        session, session_cls, _, call_later = await self._start(full_coordinator)
        session.latest_frame = b"display-frame"
        session.latest_frame_raw = b"raw-frame"
        stop_timer = call_later.return_value
        full_coordinator.async_set_updated_data = MagicMock()
        full_coordinator.data = {}
        full_coordinator._save_last_photo = MagicMock(return_value=None)
        full_coordinator.hass.async_create_task = MagicMock()
        full_coordinator.async_update_listeners = MagicMock()
        on_end = session_cls.call_args.kwargs["on_end"]

        on_end()

        stop_timer.assert_called_once()  # pending auto-stop timer cancelled
        assert full_coordinator._stream_stop_unsub is None
        assert full_coordinator.stream_session is None
        assert full_coordinator.camera_active is False
        full_coordinator.async_set_updated_data.assert_called_once_with({})
        # The badge is drawn by an entry task, off the callback
        await full_coordinator.hass.async_create_task.call_args.args[0]
        # Overlay is a no-op on non-JPEG bytes, and the raw frame is persisted
        assert full_coordinator.last_photo == b"raw-frame"
        full_coordinator._save_last_photo.assert_called_once_with(b"raw-frame")
        full_coordinator.async_update_listeners.assert_called_once()


class TestAutoRespond:
    """The auto-response audio is sent only once the stream is up."""

    async def test_sends_audio_once_stream_is_active(self, full_coordinator):
        session = MagicMock()
        session.is_active = True
        session.send_audio = AsyncMock()
        full_coordinator._stream_session = session
        full_coordinator._auto_response_file = "/config/answer.mp3"

        with patch("custom_components.fermax_blue.coordinator.asyncio.sleep", new=AsyncMock()):
            await full_coordinator._auto_respond()

        session.send_audio.assert_awaited_once_with("/config/answer.mp3")

    async def test_waits_for_the_calls_own_session(self, full_coordinator):
        """A preview was live when the call came in: the answer is not for it."""
        preview = MagicMock(is_active=True, send_audio=AsyncMock())
        call = MagicMock(is_active=True, send_audio=AsyncMock(return_value=True))
        full_coordinator._stream_session = preview
        full_coordinator._auto_response_file = "/config/answer.mp3"

        async def _call_starts(_seconds):
            full_coordinator._stream_session = call

        with patch(
            "custom_components.fermax_blue.coordinator.asyncio.sleep", side_effect=_call_starts
        ) as sleep:
            await full_coordinator._auto_respond(preview)

        preview.send_audio.assert_not_awaited()
        call.send_audio.assert_awaited_once_with("/config/answer.mp3")
        assert sleep.await_count == 2  # one poll, then the audio transport delay

    async def test_gives_up_when_stream_never_starts(self, full_coordinator, caplog):
        full_coordinator._stream_session = None
        full_coordinator._auto_response_file = "/config/answer.mp3"

        with patch(
            "custom_components.fermax_blue.coordinator.asyncio.sleep", new=AsyncMock()
        ) as sleep:
            await full_coordinator._auto_respond()

        assert sleep.await_count == 20  # polled the whole window, then bailed
        assert "Auto-response not sent" in caplog.text

    async def test_audio_that_did_not_play_is_reported(self, full_coordinator, caplog):
        session = MagicMock(is_active=True, send_audio=AsyncMock(return_value=False))
        full_coordinator._stream_session = session
        full_coordinator._auto_response_file = "/config/answer.mp3"

        with patch("custom_components.fermax_blue.coordinator.asyncio.sleep", new=AsyncMock()):
            await full_coordinator._auto_respond()

        assert "Auto-response not sent" in caplog.text


class TestPositiveInt:
    """Push payload timeouts are strings; anything unusable falls back."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("29", 29), (45, 45), ("0", 5), ("-3", 5), (None, 5), ("garbage", 5)],
    )
    def test_parse(self, value, expected):
        assert _positive_int(value, 5) == expected


class TestPickup:
    """Answering a call from a WebRTC viewer re-arms the stop timer to the call length."""

    def _live(self, coordinator, picked_up=False, pickup_ok=True):
        session = MagicMock()
        session.is_active = True
        session.picked_up = picked_up
        session.pickup = AsyncMock(return_value=pickup_ok)
        coordinator._stream_session = session
        coordinator._stream_stop_unsub = None
        coordinator._stream_duration = 30
        coordinator._conversation_timeout = 90
        return session

    async def test_no_session(self, coordinator):
        coordinator._stream_session = None
        assert await coordinator.pickup() is False

    async def test_inactive_session(self, coordinator):
        session = self._live(coordinator)
        session.is_active = False
        assert await coordinator.pickup() is False
        session.pickup.assert_not_awaited()

    async def test_already_answered_still_extends_the_timer(self, coordinator):
        session = self._live(coordinator, picked_up=True)
        with patch(
            "custom_components.fermax_blue.coordinator.async_call_later",
            return_value=MagicMock(),
        ) as call_later:
            assert await coordinator.pickup() is True
        session.pickup.assert_not_awaited()
        assert call_later.call_args.args[1] == 90

    async def test_session_refuses(self, coordinator):
        self._live(coordinator, pickup_ok=False)
        with patch("custom_components.fermax_blue.coordinator.async_call_later") as call_later:
            assert await coordinator.pickup() is False
        call_later.assert_not_called()

    async def test_answer_extends_stop_timer_to_conversation_timeout(self, coordinator):
        self._live(coordinator)
        previous = MagicMock()
        coordinator._stream_stop_unsub = previous
        with patch(
            "custom_components.fermax_blue.coordinator.async_call_later",
            return_value=MagicMock(),
        ) as call_later:
            assert await coordinator.pickup() is True
        previous.assert_called_once()
        assert call_later.call_args.args[1] == 90

    async def test_longer_stream_duration_wins(self, coordinator):
        self._live(coordinator)
        coordinator._stream_duration = 120
        with patch(
            "custom_components.fermax_blue.coordinator.async_call_later",
            return_value=MagicMock(),
        ) as call_later:
            await coordinator.pickup()
        assert call_later.call_args.args[1] == 120


class TestEnsureStream:
    """A viewer opening the camera wakes the intercom when nothing is live."""

    async def test_returns_live_session(self, coordinator):
        session = MagicMock(is_active=True)
        coordinator._stream_session = session
        coordinator.start_camera_preview = AsyncMock()

        assert await coordinator.ensure_stream() is session
        coordinator.start_camera_preview.assert_not_awaited()

    async def test_preview_failure_returns_none(self, coordinator):
        coordinator.start_camera_preview = AsyncMock(return_value=None)
        assert await coordinator.ensure_stream() is None

    async def test_waits_for_session_after_preview(self, coordinator):
        session = MagicMock(is_active=True)

        async def _arrive(*_args):
            coordinator._stream_session = session

        coordinator.start_camera_preview = AsyncMock(return_value=MagicMock())
        with patch("custom_components.fermax_blue.coordinator.asyncio.sleep", side_effect=_arrive):
            assert await coordinator.ensure_stream() is session

    async def test_pending_preview_is_not_requested_twice(self, coordinator):
        coordinator._camera_active = True
        coordinator.start_camera_preview = AsyncMock()
        with patch("custom_components.fermax_blue.coordinator.WEBRTC_START_TIMEOUT", 0):
            assert await coordinator.ensure_stream() is None
        coordinator.start_camera_preview.assert_not_awaited()

    async def test_timeout_returns_none(self, coordinator):
        coordinator.start_camera_preview = AsyncMock(return_value=MagicMock())
        with patch("custom_components.fermax_blue.coordinator.WEBRTC_START_TIMEOUT", 0):
            assert await coordinator.ensure_stream() is None

    async def test_next_viewer_after_a_timeout_wakes_it_again(self, coordinator):
        async def _preview():
            coordinator._camera_active = True
            return MagicMock()

        coordinator.start_camera_preview = AsyncMock(side_effect=_preview)
        with patch("custom_components.fermax_blue.coordinator.WEBRTC_START_TIMEOUT", 0):
            await coordinator.ensure_stream()
            await coordinator.ensure_stream()
        assert coordinator.start_camera_preview.await_count == 2

    async def test_timeout_does_not_wake_over_a_room_being_joined(self, coordinator):
        coordinator._camera_active = True
        coordinator._stream_session = MagicMock(is_active=False)
        coordinator.start_camera_preview = AsyncMock()
        with patch("custom_components.fermax_blue.coordinator.WEBRTC_START_TIMEOUT", 0):
            await coordinator.ensure_stream()
            await coordinator.ensure_stream()
        coordinator.start_camera_preview.assert_not_awaited()

    async def test_concurrent_viewers_wake_the_intercom_once(self, coordinator):
        """A second auto-on while the first is pending answers 409 (#98)."""
        session = MagicMock(is_active=True)
        release = asyncio.Event()

        async def _preview():
            await release.wait()
            coordinator._camera_active = True
            coordinator._stream_session = session
            return MagicMock()

        coordinator.start_camera_preview = AsyncMock(side_effect=_preview)
        viewers = [asyncio.create_task(coordinator.ensure_stream()) for _ in range(2)]
        await asyncio.sleep(0)
        release.set()

        assert await asyncio.gather(*viewers) == [session, session]
        coordinator.start_camera_preview.assert_awaited_once()


class TestConversationTimeoutFromPush:
    """The call push's ConversationTimeout is remembered for the answered-call timer."""

    async def test_stored_before_any_other_work(self, coordinator):
        coordinator._stream_session = None
        await coordinator._start_stream("r", DEFAULT_SIGNALING_URL, conversation_timeout="45")
        assert coordinator._conversation_timeout == 45

    async def test_unusable_value_falls_back(self, coordinator):
        coordinator._stream_session = None
        await coordinator._start_stream("r", DEFAULT_SIGNALING_URL, conversation_timeout="x")
        assert coordinator._conversation_timeout == DEFAULT_CONVERSATION_TIMEOUT


class TestWakeProgress:
    """Progress of an intercom wake-up, drawn on the waiting image."""

    def _at(self, seconds):
        return patch(
            "custom_components.fermax_blue.coordinator.time.monotonic", return_value=seconds
        )

    def test_idle_has_no_progress(self, coordinator):
        assert coordinator.wake_progress() is None

    def test_stage_creeps_towards_the_next_without_reaching_it(self, coordinator):
        with self._at(100):
            coordinator._set_wake("request")
            assert coordinator.wake_progress() == 2
        with self._at(130):
            assert 29 < coordinator.wake_progress() < 30
        with self._at(130):
            coordinator._set_wake("accepted")
            assert coordinator.wake_progress() == 30

    def test_live_or_stale_wake_shows_nothing(self, coordinator):
        with self._at(100):
            coordinator._set_wake("joining")
        coordinator._stream_session = MagicMock(is_active=True)
        with self._at(101):
            assert coordinator.wake_progress() is None
        coordinator._stream_session = None
        with self._at(100 + WEBRTC_START_TIMEOUT + 1):
            assert coordinator.wake_progress() is None

    def test_failure_shows_briefly(self, coordinator):
        with self._at(100):
            coordinator._set_wake("failed")
        with self._at(105):
            assert coordinator.wake_progress() == -1
        with self._at(111):
            assert coordinator.wake_progress() is None

    async def _preview(self, coordinator, mock_api, result, push_meanwhile=False):
        listener = MagicMock()
        listener.fcm_token = "tok"
        coordinator.notification_listener = listener
        coordinator.async_set_updated_data = MagicMock()
        coordinator.data = {}

        async def _auto_on(*_args):
            if push_meanwhile:
                coordinator._set_wake("joining")
            return result

        mock_api.auto_on = AsyncMock(side_effect=_auto_on)
        with (
            patch("custom_components.fermax_blue.coordinator.async_call_later"),
        ):
            await coordinator.start_camera_preview()
        return coordinator._wake[0]

    async def test_preview_stages(self, full_coordinator, mock_api):
        assert await self._preview(full_coordinator, mock_api, MagicMock()) == "accepted"
        assert await self._preview(full_coordinator, mock_api, None) == "failed"
        assert (
            await self._preview(full_coordinator, mock_api, None, push_meanwhile=True) == "joining"
        )

    async def test_stream_start_ends_or_fails_the_wake(self, coordinator):
        coordinator._stream_session = None
        coordinator._stream_stop_unsub = None
        coordinator._stream_duration = 30
        listener = MagicMock()
        listener.fcm_token = "tok"
        coordinator.notification_listener = listener
        for ok, expected in ((True, None), (False, "failed")):
            session = MagicMock()
            session.start = AsyncMock(return_value=ok)
            with (
                patch(
                    "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                    return_value=session,
                ),
                patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
                patch("custom_components.fermax_blue.coordinator.async_call_later"),
            ):
                await coordinator._start_stream("room1", "https://x", "ftok")
            assert (coordinator._wake and coordinator._wake[0]) == expected
            coordinator._stream_session = None

    async def test_viewer_timeout_marks_failure(self, coordinator):
        coordinator.start_camera_preview = AsyncMock(return_value=MagicMock())
        with patch("custom_components.fermax_blue.coordinator.WEBRTC_START_TIMEOUT", 0):
            await coordinator.ensure_stream()
        assert coordinator._wake[0] == "failed"


class TestWhatTheCoordinatorSends:
    """The arguments each action hands to the API, the stream session and the listener."""

    IN_CALL = {"device_id": "dev1", "room_id": "room1", "fcm_token": "tok", "call_as": "dev1"}

    @staticmethod
    def _in_a_call(coordinator, *, token="tok"):
        session = MagicMock()
        session.is_active = True
        session._room_id = "room1"
        coordinator._stream_session = session
        if token is None:
            coordinator.notification_listener = None
        else:
            coordinator.notification_listener = MagicMock(fcm_token=token)

    @staticmethod
    def _two_doors(coordinator):
        side = AccessDoor(
            name="SIDE",
            title="Side",
            access_id={"block": 7, "subblock": 1, "number": 2},
            visible=True,
        )
        coordinator.pairing = Pairing(
            device_id="dev1",
            tag="Home",
            installation_id="inst_1",
            access_doors={**coordinator.pairing.access_doors, "SIDE": side},
        )
        return side

    async def test_poll_asks_for_this_intercom(self, full_coordinator, mock_api):
        await full_coordinator._async_update_data()
        mock_api.get_device_info.assert_awaited_once_with("dev1")

    async def test_in_call_door_open_names_the_session(self, full_coordinator, mock_api):
        self._in_a_call(full_coordinator)
        mock_api.open_door_incall = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch:
            assert await full_coordinator.open_door() is True
        mock_api.open_door_incall.assert_awaited_once_with(**self.IN_CALL)
        dispatch.assert_called_once_with(full_coordinator.hass, SIGNAL_DOOR_OPENED.format("dev1"))

    async def test_in_call_door_open_without_push_sends_no_token(self, full_coordinator, mock_api):
        self._in_a_call(full_coordinator, token=None)
        mock_api.open_door_incall = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await full_coordinator.open_door() is True
        mock_api.open_door_incall.assert_awaited_once_with(**{**self.IN_CALL, "fcm_token": None})

    async def test_the_named_door_is_the_one_opened(self, full_coordinator, mock_api):
        side = self._two_doors(full_coordinator)
        mock_api.open_door = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await full_coordinator.open_door("SIDE") is True
        mock_api.open_door.assert_awaited_once_with("dev1", side.access_id, None)

    async def test_the_default_door_is_general_even_when_listed_last(
        self, full_coordinator, mock_api
    ):
        general = full_coordinator.pairing.access_doors["GENERAL"]
        side = self._two_doors(full_coordinator)
        full_coordinator.pairing = Pairing(
            device_id="dev1",
            tag="Home",
            installation_id="inst_1",
            access_doors={"SIDE": side, "GENERAL": general},
        )
        mock_api.open_door = AsyncMock(return_value=True)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"):
            assert await full_coordinator.open_door() is True
        mock_api.open_door.assert_awaited_once_with("dev1", general.access_id, None)

    async def test_a_refused_door_open_is_not_announced(self, full_coordinator, mock_api):
        mock_api.open_door = AsyncMock(return_value=False)
        with patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch:
            assert await full_coordinator.open_door() is False
        dispatch.assert_not_called()
        mock_api.open_door.assert_awaited_once_with(
            "dev1", full_coordinator.pairing.access_doors["GENERAL"].access_id, None
        )

    async def test_in_call_f1_and_camera_switch_name_the_session(self, full_coordinator, mock_api):
        self._in_a_call(full_coordinator)
        mock_api.press_f1_incall = AsyncMock(return_value=True)
        divert = DivertResponse("r", "blue", 1.0, "d", "t")
        mock_api.change_video_source_incall = AsyncMock(return_value=divert)

        await full_coordinator.press_f1()
        assert await full_coordinator.change_video_source() is divert

        mock_api.press_f1_incall.assert_awaited_once_with(**self.IN_CALL)
        mock_api.change_video_source_incall.assert_awaited_once_with(**self.IN_CALL)
        mock_api.change_video_source.assert_not_called()

    async def test_camera_switch_outside_a_call_uses_the_push_token(
        self, full_coordinator, mock_api
    ):
        full_coordinator.notification_listener = MagicMock(fcm_token="tok")
        divert = DivertResponse("r", "blue", 1.0, "d", "t")
        mock_api.change_video_source = AsyncMock(return_value=divert)
        assert await full_coordinator.change_video_source() is divert
        mock_api.change_video_source.assert_awaited_once_with("dev1", "tok")

    async def _start(self, coordinator, mock_api, *, started=True, **kwargs):
        coordinator.notification_listener = MagicMock(fcm_token="tok")
        coordinator.hass.config.media_dirs = {"local": "/my/media"}
        mock_api.get_access_token = AsyncMock(return_value="oauth-from-api")
        session = MagicMock()
        session.start = AsyncMock(return_value=started)
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                return_value=session,
            ) as session_cls,
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send") as dispatch,
            patch(
                "custom_components.fermax_blue.coordinator.async_call_later",
                return_value=MagicMock(),
            ),
        ):
            await coordinator._start_stream("room1", "https://signaling.example", **kwargs)
        return session, session_cls.call_args.kwargs, dispatch

    async def test_stream_session_is_built_for_that_room(self, full_coordinator, mock_api):
        session, built, dispatch = await self._start(
            full_coordinator, mock_api, fermax_token="push-token", receive_only=True
        )
        full_decode = built.pop("full_decode")
        assert callable(built.pop("on_end"))
        assert built == {
            "signaling_url": "https://signaling.example",
            "oauth_token": "push-token",
            "fcm_token": "tok",
            "room_id": "room1",
            "media_root": "/my/media",
            "receive_only": True,
            "record": True,
        }
        # Full decoding only while someone watches the MJPEG.
        assert full_decode() is False
        full_coordinator.mjpeg_clients = 1
        assert full_decode() is True
        mock_api.get_access_token.assert_not_called()
        assert full_coordinator.stream_session is session
        assert full_coordinator.camera_active is True
        dispatch.assert_called_once_with(full_coordinator.hass, SIGNAL_CAMERA_ON.format("dev1"))
        full_coordinator.async_set_updated_data.assert_called_with(full_coordinator.data)

    async def test_stream_without_a_push_token_uses_the_account_token(
        self, full_coordinator, mock_api
    ):
        _, built, _ = await self._start(full_coordinator, mock_api)
        assert built["oauth_token"] == "oauth-from-api"
        # A stream is attended unless the caller says otherwise.
        assert built["receive_only"] is False

    async def test_a_stream_that_fails_to_start_leaves_no_session(self, full_coordinator, mock_api):
        _, _, dispatch = await self._start(full_coordinator, mock_api, started=False)
        assert full_coordinator.stream_session is None
        assert full_coordinator.camera_active is False
        assert full_coordinator.wake_progress() == -1.0
        dispatch.assert_not_called()
        full_coordinator.async_set_updated_data.assert_called_with(full_coordinator.data)

    async def test_stopping_the_stream_clears_the_session(self, full_coordinator):
        session = MagicMock()
        session.latest_frame = None
        session.stop = AsyncMock()
        full_coordinator._stream_session = session
        full_coordinator._camera_active = True
        await full_coordinator.stop_stream()
        session.stop.assert_awaited_once()
        assert full_coordinator.stream_session is None
        assert full_coordinator.camera_active is False

    async def test_push_listener_gets_the_firebase_settings(
        self, full_coordinator, mock_api, tmp_path
    ):
        full_coordinator._firebase_config = {
            "firebase_api_key": "key",
            "firebase_sender_id": 123,
            "firebase_app_id": "app",
            "firebase_project_id": "project",
            "firebase_package_name": "pkg",
        }
        listener = MagicMock()
        listener.register = AsyncMock(return_value=None)
        with patch(
            "custom_components.fermax_blue.coordinator.FermaxNotificationListener",
            return_value=listener,
        ) as listener_cls:
            await full_coordinator.setup_notifications(tmp_path)
        assert listener_cls.call_args.kwargs == {
            "hass": full_coordinator.hass,
            "notification_callback": full_coordinator._handle_notification,
            **full_coordinator._firebase_config,
        }

    async def test_push_listener_defaults_for_missing_firebase_settings(
        self, full_coordinator, mock_api, tmp_path
    ):
        full_coordinator._firebase_config = {"firebase_api_key": "AIza-key"}
        listener = MagicMock()
        listener.register = AsyncMock(return_value=None)
        with patch(
            "custom_components.fermax_blue.coordinator.FermaxNotificationListener",
            return_value=listener,
        ) as listener_cls:
            await full_coordinator.setup_notifications(tmp_path)
        built = listener_cls.call_args.kwargs
        assert {name: built[name] for name in built if name.startswith("firebase_")} == {
            "firebase_api_key": "AIza-key",
            "firebase_sender_id": 0,
            "firebase_app_id": "",
            "firebase_project_id": "",
            "firebase_package_name": "",
        }


class TestPanelSwitchByRestart:
    """#185: use the existing button to restart on a distinct visible panel."""

    @pytest.fixture
    def switching(self, full_coordinator, mock_api):
        coord = full_coordinator
        coord.notification_listener = MagicMock(fcm_token="tok")
        coord.pairing.access_doors.clear()
        coord.pairing.access_doors.update(
            {
                name: AccessDoor(name, name, {}, visible, panel_id=panel)
                for name, panel, visible in (
                    ("hidden", "hidden_panel", False),
                    ("interior", "panel_1", True),
                    ("duplicate", "panel_1", True),
                    ("exterior", "panel_2", True),
                )
            }
        )
        coord._stream_session = MagicMock(is_active=True)
        coord._session_target = ("panel_1", "dev1")
        coord._camera_timeout_unsub = MagicMock()
        coord._stream_stop_unsub = MagicMock()

        async def stop():
            coord._stream_session = None
            coord._camera_active = False

        coord.stop_stream = AsyncMock(side_effect=stop)
        mock_api.auto_on.return_value = DivertResponse("starting", "blueStream", 1, "ok", "tok")
        with (
            patch(
                "custom_components.fermax_blue.coordinator.asyncio.sleep", new_callable=AsyncMock
            ),
            patch("custom_components.fermax_blue.coordinator.async_call_later"),
        ):
            yield coord

    @staticmethod
    def conflict(status=409):
        return httpx.HTTPStatusError(
            "rejected",
            request=httpx.Request("POST", "https://example.com/autoon"),
            response=httpx.Response(status),
        )

    @pytest.mark.parametrize(
        ("current", "target"), [("panel_1", "panel_2"), ("panel_2", "panel_1")]
    )
    async def test_switches_both_directions_and_cancels_old_timers(
        self, switching, mock_api, current, target
    ):
        switching._session_target = (current, "dev1")
        camera_timer = switching._camera_timeout_unsub
        stream_timer = switching._stream_stop_unsub
        assert await switching.change_video_source() is mock_api.auto_on.return_value
        switching.stop_stream.assert_awaited_once()
        camera_timer.assert_called_once()
        stream_timer.assert_called_once()
        mock_api.auto_on.assert_awaited_once_with(target, "tok", "dev1", raise_on_conflict=True)
        assert switching._selected_preview_panel_id == target
        assert switching.camera_active
        mock_api.change_video_source_incall.assert_not_called()
        mock_api.change_video_source.assert_not_called()

    async def test_selected_panel_used_when_push_does_not_name_panel(self, switching, mock_api):
        switching._session_target = ("dev1", "dev1")
        switching._selected_preview_panel_id = "panel_2"
        await switching.change_video_source()
        assert mock_api.auto_on.call_args.args[0] == "panel_1"

    async def test_default_panel_used_without_session_target(self, switching, mock_api):
        switching._session_target = None
        await switching.change_video_source()
        assert mock_api.auto_on.call_args.args[0] == "panel_2"

    async def test_retries_only_conflicts_with_bounded_delays(self, switching, mock_api):
        result = mock_api.auto_on.return_value
        mock_api.auto_on.side_effect = [self.conflict(), self.conflict(), self.conflict(), result]
        with patch("custom_components.fermax_blue.coordinator.asyncio.sleep") as sleep:
            assert await switching.change_video_source() is result
        assert [call.args[0] for call in sleep.await_args_list] == [2, 4, 8, 18]
        assert mock_api.auto_on.await_count == 4
        assert {call.args[0] for call in mock_api.auto_on.await_args_list} == {"panel_2"}

    async def test_exhausted_conflicts_leave_camera_off(self, switching, mock_api):
        mock_api.auto_on.side_effect = self.conflict()
        assert await switching.change_video_source() is None
        assert mock_api.auto_on.await_count == 4
        assert not switching.camera_active
        assert switching._camera_timeout_unsub is None
        assert switching._stream_stop_unsub is None
        assert switching.wake_progress() == -1.0
        assert not switching._wake_lock.locked()

    async def test_non_conflict_failure_is_not_retried(self, switching, mock_api):
        mock_api.auto_on.return_value = None
        assert await switching.change_video_source() is None
        assert mock_api.auto_on.await_count == 1

    async def test_wifi_monitor_switches_source_inside_its_session(self, switching, mock_api):
        """#221: its panels are never woken, so there is no other panel to restart on."""
        switching.device_info = replace(await mock_api.get_device_info("dev1"), subtype="WIFI")
        mock_api.change_video_source_incall = AsyncMock(return_value="switched")

        assert await switching.change_video_source() == "switched"

        mock_api.auto_on.assert_not_awaited()
        switching.stop_stream.assert_not_awaited()

    @pytest.mark.parametrize("status", [403, 500])
    async def test_unexpected_http_error_is_not_retried(self, switching, mock_api, status):
        mock_api.auto_on.side_effect = self.conflict(status)
        with pytest.raises(httpx.HTTPStatusError):
            await switching.change_video_source()
        assert mock_api.auto_on.await_count == 1
        assert not switching._wake_lock.locked()

    @pytest.mark.parametrize("blocked", ["ringing", "idle", "no_token"])
    async def test_does_not_stop_when_switch_is_unavailable(self, switching, mock_api, blocked):
        if blocked == "ringing":
            switching._doorbell_ringing = True
        elif blocked == "idle":
            switching._stream_session = None
        else:
            switching.notification_listener = None
        assert await switching.change_video_source() is None
        switching.stop_stream.assert_not_called()
        mock_api.auto_on.assert_not_called()

    @pytest.mark.parametrize("arrival", ["ringing", "session"])
    async def test_does_not_replace_call_arriving_during_teardown(
        self, switching, mock_api, arrival
    ):
        async def incoming(_delay):
            if arrival == "ringing":
                switching._doorbell_ringing = True
            else:
                switching._stream_session = MagicMock(is_active=True)

        with patch("custom_components.fermax_blue.coordinator.asyncio.sleep", side_effect=incoming):
            assert await switching.change_video_source() is None
        mock_api.auto_on.assert_not_called()

    async def test_wake_lock_covers_stop_and_restart(self, switching):
        async def stop():
            assert switching._wake_lock.locked()
            switching._stream_session = None

        switching.stop_stream.side_effect = stop
        await switching.change_video_source()
        assert not switching._wake_lock.locked()

    async def test_answered_doorbell_call_survives_ring_reset(self, switching, mock_api):
        switching.hass.async_create_task.side_effect = asyncio.create_task
        switching._ring_preview = True
        session = MagicMock(
            is_active=True,
            picked_up=False,
            pickup=AsyncMock(return_value=True),
            start=AsyncMock(return_value=True),
        )
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                return_value=session,
            ),
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch("custom_components.fermax_blue.coordinator.async_call_later") as call_later,
            patch.object(switching, "async_request_refresh", new_callable=AsyncMock),
        ):
            switching._handle_notification(
                {
                    "data": {
                        "FermaxNotificationType": "Call",
                        "RoomId": "ring",
                        "FermaxToken": "ftok",
                    }
                },
                "ring-push",
            )
            reset_ringing = call_later.call_args.args[2]
            await asyncio.gather(*switching._stream_start_tasks)
            assert await switching.pickup()
            reset_ringing(None)
            assert not switching._doorbell_ringing

            switching.stop_stream.reset_mock()
            assert await switching.change_video_source() is None

        assert switching.stream_session is session
        switching.stop_stream.assert_not_called()
        mock_api.auto_on.assert_not_called()

    @pytest.mark.parametrize("call_queued", [False, True])
    async def test_replacement_inherits_doorbell_origin_before_session_install(
        self, switching, mock_api, call_queued
    ):
        switching.hass.async_create_task.side_effect = asyncio.create_task
        switching._ring_preview = True
        call_fetching_token = asyncio.Event()
        call_token = asyncio.Future()
        replacement_token = asyncio.Future()
        tokens = iter((call_token, replacement_token))

        async def get_token():
            token = next(tokens)
            if token is call_token:
                call_fetching_token.set()
            return await token

        mock_api.get_access_token.side_effect = get_token
        call, replacement = (
            MagicMock(
                is_active=True,
                start=AsyncMock(return_value=True),
                picked_up=False,
                pickup=AsyncMock(return_value=True),
            )
            for _ in range(2)
        )
        with (
            patch(
                "custom_components.fermax_blue.coordinator.FermaxStreamSession",
                side_effect=[call, replacement],
            ),
            patch("custom_components.fermax_blue.coordinator.async_dispatcher_send"),
            patch("custom_components.fermax_blue.coordinator.async_call_later") as call_later,
            patch.object(switching, "async_request_refresh", new_callable=AsyncMock),
        ):
            switching._handle_notification(
                {"data": {"FermaxNotificationType": "Call", "RoomId": "call"}},
                "call-push",
            )
            reset_ringing = call_later.call_args.args[2]
            (call_task,) = switching._stream_start_tasks
            if not call_queued:
                await call_fetching_token.wait()
            assert not switching._session_is_doorbell_call

            switching._handle_notification(
                {"data": {"FermaxNotificationType": "ChangeVideoSource", "RoomId": "replacement"}},
                "source-change-push",
            )
            (replacement_task,) = (
                task for task in switching._stream_start_tasks if task is not call_task
            )
            call_token.set_result("call-token")
            await call_task
            replacement_token.set_result("replacement-token")
            await replacement_task
            assert await switching.pickup()
            replacement.pickup.assert_awaited_once()
            reset_ringing(None)
            switching.stop_stream.reset_mock()

            assert not switching._doorbell_ringing
            assert not switching._stream_start_tasks
            assert switching.stream_session is replacement
            assert await switching.change_video_source() is None

        switching.stop_stream.assert_not_called()
        mock_api.auto_on.assert_not_called()

    @pytest.mark.parametrize("push_type", ["Autoon", "ChangeVideoSource"])
    async def test_push_waiting_for_token_blocks_retry(self, switching, mock_api, push_type):
        switching.hass.async_create_task.side_effect = asyncio.create_task
        fetching_token = asyncio.Event()
        release_token = asyncio.Event()

        async def get_token():
            fetching_token.set()
            await release_token.wait()
            raise FermaxAuthError("expired")

        mock_api.get_access_token.side_effect = get_token
        mock_api.auto_on.side_effect = self.conflict()
        push_tasks = []

        async def wait_for_retry(delay):
            if delay == 4:
                switching._handle_notification(
                    {"data": {"FermaxNotificationType": push_type, "RoomId": "new"}},
                    "room-push",
                )
                push_tasks.extend(switching._stream_start_tasks)
                await fetching_token.wait()
                assert switching.stream_session is None

        with patch(
            "custom_components.fermax_blue.coordinator.asyncio.sleep",
            side_effect=wait_for_retry,
        ):
            assert await switching.change_video_source() is None
            assert mock_api.auto_on.await_count == 1

        release_token.set()
        with pytest.raises(FermaxAuthError):
            await asyncio.gather(*push_tasks)
        assert not switching._stream_start_tasks

    async def test_push_queued_before_switch_blocks_teardown_and_clears_on_cancel(
        self, switching, mock_api
    ):
        switching.hass.async_create_task.side_effect = asyncio.create_task
        switching._handle_notification(
            {"data": {"FermaxNotificationType": "Autoon", "RoomId": "new"}},
            "room-push",
        )
        (task,) = switching._stream_start_tasks
        assert await switching.change_video_source() is None
        switching.stop_stream.assert_not_called()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not switching._stream_start_tasks
        assert await switching.change_video_source() is mock_api.auto_on.return_value
