"""Camera platform for Fermax Blue."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging

from aiohttp import web
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.start import async_at_started

from .const import DOMAIN, SIGNAL_DOORBELL_RING, WEBRTC_TOKENS
from .coordinator import FermaxBlueConfigEntry, FermaxBlueCoordinator
from .entity import FermaxBlueEntity, action_errors
from .streaming import draw_wake_progress
from .webrtc_bridge import async_register_go2rtc_stream, webrtc_stream_source

try:
    from homeassistant.components.camera import (  # type: ignore[attr-defined,unused-ignore]
        CameraEntityCapabilities,
    )
except ImportError:  # Home Assistant before 2026.11
    CameraEntityCapabilities = None  # type: ignore[assignment,misc,unused-ignore]

_LOGGER = logging.getLogger(__name__)

# Actions go to the Fermax cloud one at a time
PARALLEL_UPDATES = 1


def _with_wake_progress(jpeg: bytes | None, progress: float) -> bytes:
    """The still preview (or black) as a JPEG carrying the intercom wake-up bar."""
    from PIL import Image

    img = Image.new("RGB", (640, 480))
    if jpeg:
        with contextlib.suppress(Exception):
            img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    draw_wake_progress(img, progress)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FermaxBlueConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Fermax Blue cameras."""
    coordinators = entry.runtime_data
    entities: list[Camera] = []

    for coordinator in coordinators:
        entities.append(FermaxCamera(coordinator))

    async_add_entities(entities)


class FermaxCamera(FermaxBlueEntity, Camera):
    """Camera entity with live video streaming and visitor photo capture.

    Supports three modes:
    - Still image: shows the last captured visitor photo (from doorbell ring)
    - Live stream: connects to the intercom camera via mediasoup and serves
      MJPEG frames in real-time (triggered by turn_on / camera preview button)
    - WebRTC: the same session published through go2rtc, with the panel audio
      and a return channel for the viewer microphone (see webrtc_bridge)
    """

    _attr_translation_key = "visitor"
    _attr_supported_features = CameraEntityFeature.STREAM
    if CameraEntityCapabilities is not None:
        # The talk button of Home Assistant's own cards. They ask for the microphone
        # only when it is pressed, so watching never answers the call.
        _attr_camera_entity_capabilities = CameraEntityCapabilities(two_way_audio=True)

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        FermaxBlueEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._attr_unique_id = f"{self._device_id}_camera"
        self._go2rtc_reg_task: asyncio.Task[bool] | None = None
        self._go2rtc_reg_target: tuple[object | None, str] | None = None
        self._go2rtc_registered_target: tuple[object | None, str] | None = None
        self._provider_refresh_lock = asyncio.Lock()
        self._removed = False

    async def async_added_to_hass(self) -> None:
        """Register for doorbell ring events."""
        await super().async_added_to_hass()
        self._removed = False

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_DOORBELL_RING.format(self._device_id), self._on_doorbell_ring
            )
        )

        # Force state update so HA knows we have an image immediately
        if self.coordinator.last_photo:
            self.async_write_ha_state()

        @callback
        def _cleanup_go2rtc_registration() -> None:
            self._removed = True
            if self._go2rtc_reg_task is not None and not self._go2rtc_reg_task.done():
                self._go2rtc_reg_task.cancel()
            self._go2rtc_reg_task = None
            self._go2rtc_reg_target = None
            self._go2rtc_registered_target = None

        self.async_on_remove(_cleanup_go2rtc_registration)
        # Register the stream lazily in HA's bundled go2rtc once HA has started
        # so RTSP consumers (such as HomeKit) can pull the camera without
        # waiting for a WebRTC dashboard viewer first.
        self.async_on_remove(async_at_started(self.hass, self._schedule_go2rtc_registration))

    def _current_go2rtc_provider(self) -> object | None:
        """Return the active go2rtc WebRTC provider for this camera, if any."""
        if getattr(self._webrtc_provider, "domain", None) == "go2rtc":
            return self._webrtc_provider
        if self.hass is None or not isinstance(self.hass.data, dict):
            return None
        try:
            from homeassistant.components.camera.webrtc import DATA_WEBRTC_PROVIDERS
        except ImportError:
            return None
        providers = self.hass.data.get(DATA_WEBRTC_PROVIDERS)
        if not isinstance(providers, (set, list, tuple)):
            return None
        for provider in providers:
            if getattr(provider, "domain", None) == "go2rtc":
                matched: object = provider
                return matched
        return None

    @callback
    def _schedule_go2rtc_registration(
        self, _hass: HomeAssistant | None = None, *, provider: object | None = None
    ) -> None:
        """Register this camera in go2rtc without overlapping or stale tasks."""
        if self._removed or self.hass is None:
            return
        target_provider = provider if provider is not None else self._current_go2rtc_provider()
        token = self.coordinator.webrtc_token
        target = (target_provider, token)
        if self._go2rtc_registered_target == target:
            return
        if self._go2rtc_reg_task is not None and not self._go2rtc_reg_task.done():
            if self._go2rtc_reg_target == target:
                return
            self._go2rtc_reg_task.cancel()
        task = self.hass.async_create_task(
            self._async_register_in_go2rtc(token, target_provider),
            name=f"{DOMAIN} go2rtc register {self._device_id}",
        )
        self._go2rtc_reg_task = task
        self._go2rtc_reg_target = target

        def _clear_task(done_task: asyncio.Task[bool]) -> None:
            if self._go2rtc_reg_task is done_task:
                self._go2rtc_reg_task = None
                self._go2rtc_reg_target = None

        task.add_done_callback(_clear_task)

    async def _async_register_in_go2rtc(
        self, expected_token: str, expected_provider: object | None = None
    ) -> bool:
        """Register this entity in HA's bundled go2rtc if still active and current."""
        if self._removed or self.hass is None or self.coordinator.webrtc_token != expected_token:
            return False
        if (
            expected_provider is not None
            and self._current_go2rtc_provider() is not expected_provider
        ):
            return False
        domain_data = self.hass.data.get(DOMAIN)
        if isinstance(domain_data, dict) and WEBRTC_TOKENS in domain_data:
            tokens = domain_data[WEBRTC_TOKENS]
            if isinstance(tokens, dict) and tokens.get(expected_token) is not self.coordinator:
                return False
        registered = await async_register_go2rtc_stream(self.hass, self)
        if (
            registered
            and not self._removed
            and self.coordinator.webrtc_token == expected_token
            and (expected_provider is None or self._current_go2rtc_provider() is expected_provider)
        ):
            self._go2rtc_registered_target = (expected_provider, expected_token)
        return registered

    async def async_refresh_providers(self, *, write_state: bool = True) -> None:
        """Refresh WebRTC providers and re-register in go2rtc when needed."""
        async with self._provider_refresh_lock:
            previous = self._webrtc_provider
            await super().async_refresh_providers(write_state=write_state)
            current = self._webrtc_provider
            if self._removed:
                return
            if getattr(current, "domain", None) == "go2rtc":
                # Re-schedules automatically if a prior attempt failed or the token changed;
                # completed/in-flight registrations for the same (provider, token) are skipped.
                self._schedule_go2rtc_registration(provider=current)
            elif current is not previous:
                if self._go2rtc_reg_task is not None and not self._go2rtc_reg_task.done():
                    self._go2rtc_reg_task.cancel()
                self._go2rtc_reg_task = None
                self._go2rtc_reg_target = None
                self._go2rtc_registered_target = None

    @callback
    def _on_doorbell_ring(self, _door: str | None, _room_id: str | None = None) -> None:
        """Handle doorbell ring - trigger image refresh."""
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Camera is available if we have any image to serve."""
        if self.coordinator.last_photo:
            return True
        stream = self.coordinator.stream_session
        if stream and stream.latest_frame:
            return True
        return super().available

    async def stream_source(self) -> str | None:
        """Return the go2rtc source for this intercom's WebRTC bridge."""
        return webrtc_stream_source(self.hass, self.coordinator.webrtc_token)

    async def async_create_stream(self) -> None:
        """No HLS stream: ffmpeg cannot open the webrtc: source and would retry it for ever.

        go2rtc reads stream_source() directly, so WebRTC is unaffected (#100).
        """

    async def async_camera_image(
        self,
        width: int | None = None,  # noqa: V107
        height: int | None = None,  # noqa: V107
    ) -> bytes | None:
        """Return the latest frame: live stream if active, else last captured frame."""
        stream = self.coordinator.stream_session
        if stream and stream.latest_frame:
            return stream.latest_frame
        return self.coordinator.last_photo

    async def handle_async_mjpeg_stream(self, request: web.Request) -> web.StreamResponse | None:
        """Serve MJPEG stream: live frames when streaming, last photo otherwise.

        The stream serves continuously — when a live stream starts or stops,
        the MJPEG output switches seamlessly between live frames and the
        static preview without dropping the connection.
        """
        response = web.StreamResponse(
            status=200,
            reason="OK",
            headers={
                "Content-Type": "multipart/x-mixed-replace;boundary=frameboundary",
            },
        )
        await response.prepare(request)

        # While someone watches the MJPEG, the session decodes every frame
        self.coordinator.mjpeg_clients += 1
        # The wake-up frame is redrawn (in a worker thread) only when the bar moves
        wake_frame: tuple[int, bytes | None, bytes] | None = None
        try:
            while True:
                stream = self.coordinator.stream_session
                frame = None

                progress = self.coordinator.wake_progress()
                # Prefer live stream frame
                if stream and stream.latest_frame:
                    frame = stream.latest_frame
                elif progress is not None:
                    still = self.coordinator.last_photo
                    if wake_frame is None or wake_frame[:2] != (int(progress), still):
                        drawn = await asyncio.to_thread(_with_wake_progress, still, progress)
                        wake_frame = (int(progress), still, drawn)
                    frame = wake_frame[2]
                elif self.coordinator.last_photo:
                    frame = self.coordinator.last_photo

                if frame:
                    await response.write(
                        b"--frameboundary\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: "
                        + str(len(frame)).encode()
                        + b"\r\n\r\n"
                        + frame
                        + b"\r\n"
                    )

                # Fast poll during stream, slow poll for static preview
                if stream and stream.is_active:
                    await asyncio.sleep(0.04)  # ~25fps
                elif progress is not None:
                    await asyncio.sleep(0.5)  # Keep the wake-up bar moving
                else:
                    await asyncio.sleep(2)  # Refresh preview every 2s
        except ConnectionError:
            pass  # the viewer went away
        finally:
            self.coordinator.mjpeg_clients -= 1

        return response

    async def async_turn_on(self) -> None:
        """Start live camera stream via auto-on + mediasoup."""
        with action_errors("camera_preview_failed"):
            result = await self.coordinator.start_camera_preview()
        if not result:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_preview_failed"
            )
        _LOGGER.info("Camera auto-on started: %s", result.description)

    async def async_turn_off(self) -> None:
        """Stop live camera stream."""
        await self.coordinator.stop_stream()

    @property
    def is_streaming(self) -> bool:
        """Return True if live video stream is active."""
        stream = self.coordinator.stream_session
        return bool(stream and stream.is_active)

    @property
    def is_on(self) -> bool:
        """Return True if the camera can serve an image."""
        if self.is_streaming:
            return True
        return self.coordinator.last_photo is not None
