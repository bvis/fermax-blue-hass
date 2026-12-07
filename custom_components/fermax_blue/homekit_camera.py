"""On-demand RTSP camera adapter for HomeKit's FFmpeg streaming client."""

from __future__ import annotations

import hashlib

from go2rtc_client import Go2RtcRestClient
from go2rtc_client.exceptions import Go2RtcClientError
from homeassistant.components.camera import Camera
from homeassistant.components.stream import Stream
from homeassistant.exceptions import HomeAssistantError

from .camera import FermaxCamera


def _bundled_go2rtc_client(hass):
    """Resolve HA's managed client without extracting its authentication details.

    Args: hass is the current Home Assistant instance.
    Returns: REST client using HA's existing authenticated Unix socket session.
    Raises: HomeAssistantError when the verified private interface changes, is
    unavailable, or points to an external server. No network request is made.

    Compatibility is isolated here because HA 2026.9.1 has no public registration
    helper. The loopback RTSP endpoint applies only to its bundled server.
    """
    try:
        from homeassistant.components.go2rtc import _DATA_GO2RTC
        from homeassistant.components.go2rtc.const import HA_MANAGED_URL

        config = hass.data[_DATA_GO2RTC]
        if config.url != HA_MANAGED_URL:
            raise HomeAssistantError("Fermax HomeKit camera requires bundled go2rtc")
        return Go2RtcRestClient(config.session, config.url)
    except (ImportError, KeyError, AttributeError):
        raise HomeAssistantError("Bundled go2rtc interface is unavailable") from None


class FermaxHomeKitCamera(FermaxCamera):
    """Additional camera entity exposing a lazy RTSP alias for Apple Home.

    The original Fermax camera retains its WebRTC behavior. Alias registration
    does not connect to the intercom; go2rtc opens the producer when HomeKit's
    FFmpeg client actually consumes the RTSP stream. No preloading is enabled.
    """

    _attr_translation_key = None
    _attr_name = "HomeKit Visitor"

    def __init__(self, coordinator):
        """Create the adapter for a coordinator without starting any stream.

        The coordinator identifies the intercom and supplies cached snapshots.
        Returns None; sets a distinct entity ID and deterministic private alias.
        No external writes or connections occur.
        """
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_homekit_camera"
        suffix = hashlib.sha256(self._device_id.encode()).hexdigest()[:16]
        self._rtsp_alias = f"fermax_homekit_{suffix}"

    async def stream_source(self) -> str | None:
        """Register the current WebRTC source and return its loopback RTSP alias.

        No parameters. Returns None if upstream video dependencies are missing.
        Raises HomeAssistantError for unavailable managed go2rtc or registration
        failure. Writes only the alias configuration, without enabling preload or
        calling preview/auto-on. Consumption starts the physical camera on demand.
        """
        source = await super().stream_source()
        if source is None:
            return None
        client = _bundled_go2rtc_client(self.hass)
        try:
            await client.streams.add(self._rtsp_alias, [source])
        except Go2RtcClientError:
            raise HomeAssistantError("Fermax HomeKit stream registration failed") from None
        return f"rtsp://127.0.0.1:18554/{self._rtsp_alias}"

    async def async_camera_image(self, width=None, height=None) -> bytes | None:
        """Return the cached photo without opening video for HomeKit snapshots.

        Width/height are accepted for the Camera API but do not trigger resizing.
        Returns the coordinator's last photo or None. No network calls, physical
        camera activation, or registration writes occur.
        """
        return self.coordinator.last_photo

    async def async_create_stream(self) -> Stream | None:
        """Create HA's on-demand stream from this adapter's valid RTSP source.

        No parameters. Returns HA's Stream or None if no source. Delegates to Camera,
        which resolves stream_source and creates the playback stream; upstream
        errors propagate. It does not enable preload or start playback itself.
        The original Fermax camera keeps its WebRTC-only stream override.
        """
        return await Camera.async_create_stream(self)

    @property
    def is_on(self) -> bool:
        """Allow viewing an available camera before its first cached snapshot.

        Returns availability, without initiating an intercom session or writes.
        """
        return self.available
