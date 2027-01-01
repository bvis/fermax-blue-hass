"""Tests for entity platforms."""

import asyncio
import importlib
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.fermax_blue.api import (
    AccessDoor,
    DeviceInfo,
    FermaxApiError,
    FermaxAuthError,
    Pairing,
)
from custom_components.fermax_blue.coordinator import FermaxBlueCoordinator


@pytest.fixture
def mock_coordinator():
    """Return a mock coordinator."""
    coordinator = MagicMock(spec=FermaxBlueCoordinator)
    coordinator.mjpeg_clients = 0
    coordinator.webrtc_token = "tok123"
    coordinator.last_update_success = True
    coordinator.wake_progress.return_value = None
    coordinator.pairing = Pairing(
        device_id="test_dev",
        tag="Test Home",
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
    coordinator.device_info = DeviceInfo(
        device_id="test_dev",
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
    coordinator.data = {
        "connection_state": "Connected",
        "status": "ACTIVATED",
        "wireless_signal": 4,
    }
    coordinator.notification_listener = MagicMock()
    coordinator.notification_listener.fcm_token = "test_fcm"
    coordinator.notification_listener.is_started = True
    coordinator.dnd_enabled = False
    coordinator.last_opening = None
    coordinator.last_call = None
    coordinator.call_log = []
    return coordinator


class TestEntityAvailability:
    """Test entity availability based on device connection."""

    def test_available_when_connected(self, mock_coordinator):
        from custom_components.fermax_blue.entity import FermaxBlueEntity

        entity = FermaxBlueEntity(mock_coordinator)
        assert entity.available is True

    @pytest.mark.parametrize(
        ("subtype", "status", "connection_state", "expected"),
        [
            ("NOWIFI", "ACTIVATED", "DISCONNECTED", True),
            ("NOWIFI", "ACTIVATED", "Connected", True),
            ("WIFI", "ACTIVATED", "Connected", True),
            ("WIFI", "ACTIVATED", "DISCONNECTED", False),
            ("WIFI", "ACTIVATED", "Disconnected", False),
            (None, "ACTIVATED", "DISCONNECTED", False),
            ("", "ACTIVATED", "DISCONNECTED", False),
            ("NOWIFI", "DEACTIVATED", "DISCONNECTED", False),
            ("NOWIFI", "Unknown", "DISCONNECTED", False),
            ("NOWIFI", None, "DISCONNECTED", False),
            ("NOWIFI", "", "DISCONNECTED", False),
            ("NOWIFI", "ACTIVATED", "Unknown", False),
            ("NOWIFI", "ACTIVATED", None, False),
            ("NOWIFI", "ACTIVATED", "", False),
        ],
    )
    def test_nowifi_exception_requires_the_reported_states(
        self, mock_coordinator, subtype, status, connection_state, expected
    ):
        from custom_components.fermax_blue.entity import FermaxBlueEntity

        mock_coordinator.data = {
            key: value
            for key, value in {
                "subtype": subtype,
                "status": status,
                "connection_state": connection_state,
            }.items()
            if value is not None
        }
        assert FermaxBlueEntity(mock_coordinator).available is expected

    @pytest.mark.parametrize("cloud_available", [True, False])
    def test_nowifi_controls_follow_cloud_availability(self, mock_coordinator, cloud_available):
        """The workaround reaches controls, but cannot hide a failed poll."""
        from custom_components.fermax_blue.binary_sensor import FermaxConnectionSensor
        from custom_components.fermax_blue.button import FermaxCameraPreviewButton
        from custom_components.fermax_blue.camera import FermaxCamera
        from custom_components.fermax_blue.lock import FermaxDoorLock
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        mock_coordinator.data = {
            "subtype": "NOWIFI",
            "status": "ACTIVATED",
            "connection_state": "DISCONNECTED",
        }
        mock_coordinator.last_update_success = cloud_available
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = None
        controls = [
            FermaxDoorLock(mock_coordinator, "GENERAL", "Exterior"),
            FermaxDoorLock(mock_coordinator, "ZERO", "Interior"),
            FermaxCamera(mock_coordinator),
            FermaxCameraPreviewButton(mock_coordinator),
            FermaxDndSwitch(mock_coordinator),
        ]
        for entity in controls:
            assert entity.available is cloud_available

        connection = FermaxConnectionSensor(mock_coordinator)
        assert connection.available is cloud_available
        assert connection.is_on is False

    def test_unavailable_when_disconnected(self, mock_coordinator):
        from custom_components.fermax_blue.entity import FermaxBlueEntity

        mock_coordinator.data = {"connection_state": "Disconnected"}
        entity = FermaxBlueEntity(mock_coordinator)
        assert entity.available is False

    @pytest.mark.parametrize("data", [None, {}])
    def test_unavailable_when_no_data(self, mock_coordinator, data):
        from custom_components.fermax_blue.entity import FermaxBlueEntity

        mock_coordinator.data = data
        entity = FermaxBlueEntity(mock_coordinator)
        assert entity.available is False

    def test_unavailable_when_the_cloud_stops_answering(self, mock_coordinator):
        """A failed poll keeps the last data; the entity must not show it as current."""
        from custom_components.fermax_blue.entity import FermaxBlueEntity

        mock_coordinator.last_update_success = False
        assert FermaxBlueEntity(mock_coordinator).available is False


class TestDndSwitch:
    """Test Do Not Disturb switch."""

    def test_dnd_switch_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        switch = FermaxDndSwitch(mock_coordinator)
        assert switch.unique_id == "test_dev_dnd"

    @pytest.mark.asyncio
    async def test_dnd_turn_on(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        mock_coordinator.set_dnd = AsyncMock()
        switch = FermaxDndSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_on()
        mock_coordinator.set_dnd.assert_called_once_with(True)

    @pytest.mark.asyncio
    async def test_dnd_turn_off(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        mock_coordinator.set_dnd = AsyncMock()
        switch = FermaxDndSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_off()
        mock_coordinator.set_dnd.assert_called_once_with(False)


class TestPhotoCallerSwitch:
    """Test Photo Caller switch."""

    def test_photo_caller_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxPhotoCallerSwitch

        switch = FermaxPhotoCallerSwitch(mock_coordinator)
        assert switch.unique_id == "test_dev_photo_caller"

    @pytest.mark.asyncio
    async def test_photo_caller_turn_on(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxPhotoCallerSwitch

        mock_coordinator.set_photo_caller = AsyncMock()
        switch = FermaxPhotoCallerSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_on()
        mock_coordinator.set_photo_caller.assert_called_once_with(True)

    @pytest.mark.asyncio
    async def test_photo_caller_turn_off(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxPhotoCallerSwitch

        mock_coordinator.set_photo_caller = AsyncMock()
        switch = FermaxPhotoCallerSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_off()
        mock_coordinator.set_photo_caller.assert_called_once_with(False)


class TestRingPhotoSwitch:
    """The photo on ring switch drives its own coordinator setting."""

    @pytest.mark.asyncio
    async def test_ring_photo_turn_on_off(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxRingPhotoSwitch

        mock_coordinator.ring_preview = False
        switch = FermaxRingPhotoSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()
        assert switch.unique_id == "test_dev_ring_photo"

        await switch.async_turn_on()
        assert (mock_coordinator.ring_photo, mock_coordinator.ring_preview) == (True, False)
        assert switch.is_on is True
        await switch.async_turn_off()
        assert mock_coordinator.ring_photo is False


class TestRingPreviewSwitch:
    """Test the ring preview switch and its restore behavior."""

    def test_ring_preview_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxRingPreviewSwitch

        switch = FermaxRingPreviewSwitch(mock_coordinator)
        assert switch.unique_id == "test_dev_ring_preview"

    @pytest.mark.asyncio
    async def test_ring_preview_turn_on_off(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxRingPreviewSwitch

        switch = FermaxRingPreviewSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_on()
        assert mock_coordinator.ring_preview is True
        await switch.async_turn_off()
        assert mock_coordinator.ring_preview is False

    @pytest.mark.asyncio
    async def test_ring_preview_restores_last_state(self, mock_coordinator):
        from homeassistant.core import State

        from custom_components.fermax_blue.switch import FermaxRingPreviewSwitch

        switch = FermaxRingPreviewSwitch(mock_coordinator)
        switch.async_get_last_state = AsyncMock(return_value=State("switch.t", "on"))

        with patch(
            "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
            AsyncMock(),
        ):
            await switch.async_added_to_hass()

        assert mock_coordinator.ring_preview is True


class TestRestoredControls:
    """Stream duration and call mode keep their prior state across restarts."""

    @pytest.mark.asyncio
    async def test_stream_duration_restored(self, mock_coordinator):
        from custom_components.fermax_blue.number import FermaxStreamDurationNumber

        number = FermaxStreamDurationNumber(mock_coordinator)
        number.async_get_last_number_data = AsyncMock(return_value=MagicMock(native_value=60.0))

        with patch(
            "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
            AsyncMock(),
        ):
            await number.async_added_to_hass()

        assert mock_coordinator.stream_duration == 60

    @pytest.mark.asyncio
    async def test_call_mode_restored(self, mock_coordinator):
        from homeassistant.core import State

        from custom_components.fermax_blue.select import FermaxCallModeSelect

        select = FermaxCallModeSelect(mock_coordinator)
        select.async_get_last_state = AsyncMock(return_value=State("select.t", "record"))

        with patch(
            "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
            AsyncMock(),
        ):
            await select.async_added_to_hass()

        assert mock_coordinator.call_mode == "record"

    @pytest.mark.asyncio
    async def test_call_mode_ignores_invalid_state(self, mock_coordinator):
        from homeassistant.core import State

        from custom_components.fermax_blue.select import FermaxCallModeSelect

        mock_coordinator.call_mode = "notify_only"
        select = FermaxCallModeSelect(mock_coordinator)
        select.async_get_last_state = AsyncMock(return_value=State("select.t", "unavailable"))

        with patch(
            "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
            AsyncMock(),
        ):
            await select.async_added_to_hass()

        assert mock_coordinator.call_mode == "notify_only"


class TestF1Button:
    """Test F1 auxiliary button."""

    def test_f1_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxF1Button

        button = FermaxF1Button(mock_coordinator)
        assert button.unique_id == "test_dev_f1"

    @pytest.mark.asyncio
    async def test_f1_press(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxF1Button

        mock_coordinator.press_f1 = AsyncMock()
        button = FermaxF1Button(mock_coordinator)

        await button.async_press()
        mock_coordinator.press_f1.assert_called_once()


class TestActionFailuresSurfaceToTheUser:
    """Every failed action raises instead of leaving an error only in the log."""

    @pytest.mark.asyncio
    async def test_open_door_button_raises_on_failure(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxOpenDoorButton

        mock_coordinator.open_door = AsyncMock(return_value=False)
        button = FermaxOpenDoorButton(mock_coordinator, "GENERAL", "Portal")

        with pytest.raises(HomeAssistantError):
            await button.async_press()

    @pytest.mark.asyncio
    async def test_camera_preview_button_raises_on_failure(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxCameraPreviewButton

        mock_coordinator.start_camera_preview = AsyncMock(return_value=None)
        button = FermaxCameraPreviewButton(mock_coordinator)

        with pytest.raises(HomeAssistantError):
            await button.async_press()

    @pytest.mark.asyncio
    async def test_f1_button_turns_an_api_error_into_a_user_message(self, mock_coordinator):
        import httpx

        from custom_components.fermax_blue.button import FermaxF1Button

        mock_coordinator.press_f1 = AsyncMock(
            side_effect=httpx.HTTPStatusError("boom", request=MagicMock(), response=MagicMock())
        )
        button = FermaxF1Button(mock_coordinator)

        with pytest.raises(HomeAssistantError):
            await button.async_press()

    @pytest.mark.asyncio
    async def test_call_guard_button_turns_an_api_error_into_a_user_message(self, mock_coordinator):
        import httpx

        from custom_components.fermax_blue.button import FermaxCallGuardButton

        mock_coordinator.call_guard = AsyncMock(side_effect=httpx.ConnectTimeout("timeout"))
        button = FermaxCallGuardButton(mock_coordinator)

        with pytest.raises(HomeAssistantError):
            await button.async_press()

    @pytest.mark.asyncio
    async def test_lock_raises_when_the_door_does_not_open(self, mock_coordinator):
        from custom_components.fermax_blue.lock import FermaxDoorLock

        mock_coordinator.open_door = AsyncMock(return_value=False)
        lock = FermaxDoorLock(mock_coordinator, "GENERAL", "Portal")
        lock.hass = MagicMock()
        lock.async_write_ha_state = MagicMock()

        with pytest.raises(HomeAssistantError):
            await lock.async_unlock()

        assert lock.is_locked is True


class TestVideoSourceButton:
    """Test the video source switch button."""

    def test_video_source_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxVideoSourceButton

        button = FermaxVideoSourceButton(mock_coordinator)
        assert button.unique_id == "test_dev_video_source"

    @pytest.mark.asyncio
    async def test_video_source_press(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxVideoSourceButton

        mock_coordinator.has_active_stream = True
        mock_coordinator.change_video_source = AsyncMock(return_value=MagicMock(description="ok"))
        button = FermaxVideoSourceButton(mock_coordinator)

        await button.async_press()
        mock_coordinator.change_video_source.assert_called_once()

    @pytest.mark.asyncio
    async def test_video_source_press_failure_raises(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxVideoSourceButton

        mock_coordinator.has_active_stream = True
        mock_coordinator.change_video_source = AsyncMock(return_value=None)
        button = FermaxVideoSourceButton(mock_coordinator)

        with pytest.raises(HomeAssistantError):
            await button.async_press()
        mock_coordinator.change_video_source.assert_called_once()

    @pytest.mark.asyncio
    async def test_video_source_without_stream_is_a_validation_error(self, mock_coordinator):
        """Pressing with no session up is user error, not a device failure."""
        from custom_components.fermax_blue.button import FermaxVideoSourceButton

        mock_coordinator.has_active_stream = False
        mock_coordinator.change_video_source = AsyncMock()
        button = FermaxVideoSourceButton(mock_coordinator)

        with pytest.raises(ServiceValidationError):
            await button.async_press()
        mock_coordinator.change_video_source.assert_not_called()


class TestCallGuardButton:
    """Test Call Guard button."""

    def test_call_guard_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxCallGuardButton

        button = FermaxCallGuardButton(mock_coordinator)
        assert button.unique_id == "test_dev_call_guard"

    @pytest.mark.asyncio
    async def test_call_guard_press(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxCallGuardButton

        mock_coordinator.call_guard = AsyncMock()
        button = FermaxCallGuardButton(mock_coordinator)

        await button.async_press()
        mock_coordinator.call_guard.assert_called_once()


class TestDoorbellEvent:
    """Test doorbell event entity."""

    def test_doorbell_event_types(self, mock_coordinator):
        from custom_components.fermax_blue.event import FermaxDoorbellEvent

        event = FermaxDoorbellEvent(mock_coordinator)
        assert "ring" in event.event_types
        assert event.unique_id == "test_dev_doorbell_event"


class TestEventAvailabilityDecoupledFromConnection:
    """Event entities must not flap to unavailable on transient disconnects.

    When a coordinator-bound entity goes unavailable and then recovers, an
    EventEntity restores its last event (e.g. ``ring``); HA fires state
    triggers on that recovery, producing a phantom doorbell ring on HA restart
    or a brief intercom disconnect (no FCM involved). Decoupling event
    availability from ``connection_state`` prevents the flap.
    """

    def test_doorbell_event_available_when_disconnected(self, mock_coordinator):
        from custom_components.fermax_blue.event import FermaxDoorbellEvent

        mock_coordinator.data = {"connection_state": "Disconnected"}
        assert FermaxDoorbellEvent(mock_coordinator).available is True

    def test_door_opened_event_available_when_disconnected(self, mock_coordinator):
        from custom_components.fermax_blue.event import FermaxDoorOpenedEvent

        mock_coordinator.data = {"connection_state": "Disconnected"}
        assert FermaxDoorOpenedEvent(mock_coordinator).available is True

    def test_camera_on_event_available_when_disconnected(self, mock_coordinator):
        from custom_components.fermax_blue.event import FermaxCameraOnEvent

        mock_coordinator.data = {"connection_state": "Disconnected"}
        assert FermaxCameraOnEvent(mock_coordinator).available is True

    def test_doorbell_event_available_with_no_data(self, mock_coordinator):
        from custom_components.fermax_blue.event import FermaxDoorbellEvent

        mock_coordinator.data = None
        assert FermaxDoorbellEvent(mock_coordinator).available is True

    def test_non_event_entity_still_tracks_connection(self, mock_coordinator):
        """Regression guard: only event entities are decoupled, not the base."""
        from custom_components.fermax_blue.entity import FermaxBlueEntity

        mock_coordinator.data = {"connection_state": "Disconnected"}
        assert FermaxBlueEntity(mock_coordinator).available is False


class TestLastOpeningSensor:
    """Test last door opening sensor."""

    def test_last_opening_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import FermaxLastOpeningSensor

        sensor = FermaxLastOpeningSensor(mock_coordinator)
        assert sensor.unique_id == "test_dev_last_opening"

    def test_last_opening_none(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import FermaxLastOpeningSensor

        mock_coordinator.last_opening = None
        sensor = FermaxLastOpeningSensor(mock_coordinator)
        assert sensor.native_value is None

    def test_last_opening_value(self, mock_coordinator):
        from custom_components.fermax_blue.api import OpeningRecord
        from custom_components.fermax_blue.sensor import FermaxLastOpeningSensor

        mock_coordinator.last_opening = OpeningRecord(
            timestamp="2026-04-05T10:30:00Z",
            user="John",
            door="Portal",
        )
        sensor = FermaxLastOpeningSensor(mock_coordinator)
        # a timestamp sensor: HA shows it in the user's time zone (#106)
        assert sensor.native_value == datetime(2026, 4, 5, 10, 30, tzinfo=UTC)
        assert sensor.device_class == SensorDeviceClass.TIMESTAMP

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2026-04-05T12:30:00+02:00", datetime(2026, 4, 5, 10, 30, tzinfo=UTC)),
            ("2026-04-05T10:30:00", datetime(2026, 4, 5, 10, 30, tzinfo=UTC)),  # no offset: UTC
            ("", None),
            ("not a date", None),
        ],
    )
    def test_last_opening_parsing(self, mock_coordinator, raw, expected):
        from custom_components.fermax_blue.api import OpeningRecord
        from custom_components.fermax_blue.sensor import FermaxLastOpeningSensor

        mock_coordinator.last_opening = OpeningRecord(timestamp=raw, user="John", door="Portal")
        assert FermaxLastOpeningSensor(mock_coordinator).native_value == expected

    def test_last_opening_extra_attrs_redacts_emails(self, mock_coordinator):
        from custom_components.fermax_blue.api import OpeningRecord
        from custom_components.fermax_blue.sensor import FermaxLastOpeningSensor

        mock_coordinator.last_opening = OpeningRecord(
            timestamp="2026-04-05T10:30:00Z",
            user="john.doe@example.com",
            door="Portal",
            guest_email="guest@test.com",
        )
        sensor = FermaxLastOpeningSensor(mock_coordinator)
        attrs = sensor.extra_state_attributes
        assert attrs["user"] == "j***e@e***.com"
        assert attrs["door"] == "Portal"
        assert attrs["guest_email"] == "g***t@t***.com"

    def test_last_opening_extra_attrs_non_email_user(self, mock_coordinator):
        from custom_components.fermax_blue.api import OpeningRecord
        from custom_components.fermax_blue.sensor import FermaxLastOpeningSensor

        mock_coordinator.last_opening = OpeningRecord(
            timestamp="2026-04-05T10:30:00Z",
            user="John",
            door="Portal",
        )
        sensor = FermaxLastOpeningSensor(mock_coordinator)
        attrs = sensor.extra_state_attributes
        assert attrs["user"] == "John"
        assert attrs["guest_email"] is None


class TestLastCallSensor:
    """Test last call sensor."""

    def test_last_call_unique_id(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import FermaxLastCallSensor

        mock_coordinator.last_call = None
        mock_coordinator.call_log = []
        sensor = FermaxLastCallSensor(mock_coordinator)
        assert sensor.unique_id == "test_dev_last_call"

    def test_last_call_none(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import FermaxLastCallSensor

        mock_coordinator.last_call = None
        mock_coordinator.call_log = []
        sensor = FermaxLastCallSensor(mock_coordinator)
        assert sensor.native_value is None

    def test_last_call_value(self, mock_coordinator):
        from datetime import datetime

        from custom_components.fermax_blue.api import CallLogEntry
        from custom_components.fermax_blue.sensor import FermaxLastCallSensor

        call = CallLogEntry(
            call_id="abc123",
            device_id="test_dev",
            call_date=datetime(2026, 4, 5, 10, 30, tzinfo=UTC),
            answered=False,
        )
        mock_coordinator.last_call = call
        mock_coordinator.last_call_photo_loaded = True
        mock_coordinator.call_log = [call]
        sensor = FermaxLastCallSensor(mock_coordinator)
        assert sensor.native_value == datetime(2026, 4, 5, 10, 30, tzinfo=UTC)
        assert sensor.device_class == SensorDeviceClass.TIMESTAMP
        attrs = sensor.extra_state_attributes
        assert attrs["call_id"] == "abc123"
        assert attrs["answered"] is False
        assert attrs["recent_calls"] == 1
        assert attrs["photo_loaded"] is True


class TestSensorDescriptors:
    """Test descriptor-based sensor configuration."""

    def test_all_sensors_created(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import SENSOR_TYPES

        assert "wifi_signal" in SENSOR_TYPES
        assert "device_status" in SENSOR_TYPES
        assert "last_opening" in SENSOR_TYPES
        assert "last_call" in SENSOR_TYPES

    def test_wifi_signal_descriptor(self):
        from custom_components.fermax_blue.sensor import SENSOR_TYPES

        desc = SENSOR_TYPES["wifi_signal"]
        assert desc.icon is None  # Icon provided by icons.json
        assert desc.state_class is not None

    def test_binary_sensor_descriptors(self, mock_coordinator):
        from custom_components.fermax_blue.binary_sensor import BINARY_SENSOR_TYPES

        assert "connection" in BINARY_SENSOR_TYPES
        desc = BINARY_SENSOR_TYPES["connection"]
        assert desc.device_class is not None


class TestOptimisticSwitches:
    """Test optimistic state updates for DnD and PhotoCaller switches."""

    @pytest.mark.asyncio
    async def test_dnd_switch_optimistic_on(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        mock_coordinator.set_dnd = AsyncMock()
        switch = FermaxDndSwitch(mock_coordinator)
        mock_coordinator.dnd_enabled = False
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_on()
        mock_coordinator.set_dnd.assert_awaited_once_with(True)
        # After the call completes optimistic state is reset; coordinator value used
        assert switch.is_on is False

    @pytest.mark.asyncio
    async def test_dnd_switch_optimistic_off(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        mock_coordinator.set_dnd = AsyncMock()
        switch = FermaxDndSwitch(mock_coordinator)
        mock_coordinator.dnd_enabled = True
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_off()
        mock_coordinator.set_dnd.assert_awaited_once_with(False)
        assert switch.is_on is True

    @pytest.mark.asyncio
    async def test_photo_caller_switch_optimistic(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxPhotoCallerSwitch

        mock_coordinator.set_photo_caller = AsyncMock()
        switch = FermaxPhotoCallerSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()

        await switch.async_turn_on()
        mock_coordinator.set_photo_caller.assert_awaited_once_with(True)
        # After completion, optimistic state is cleared; falls back to coordinator
        assert switch.is_on is True  # device_info.photocaller = True in fixture


class TestCameraTurnOn:
    """Camera turn_on surfaces a failed auto-on."""

    def _make_camera(self, mock_coordinator):
        from custom_components.fermax_blue.camera import FermaxCamera

        return FermaxCamera(mock_coordinator)

    @pytest.mark.asyncio
    async def test_turn_on_raises_when_the_preview_does_not_start(self, mock_coordinator):
        camera = self._make_camera(mock_coordinator)
        mock_coordinator.start_camera_preview = AsyncMock(return_value=None)

        with (
            pytest.raises(HomeAssistantError),
        ):
            await camera.async_turn_on()

        mock_coordinator.start_camera_preview.assert_awaited_once()


class TestDoorLock:
    """The lock platform is what actually opens doors."""

    def _make_lock(self, mock_coordinator):
        from custom_components.fermax_blue.lock import FermaxDoorLock

        return FermaxDoorLock(mock_coordinator, "GENERAL", "Portal")

    def test_unique_id_and_name(self, mock_coordinator):
        lock = self._make_lock(mock_coordinator)

        assert lock.unique_id == "test_dev_GENERAL_lock"
        assert lock.name == "Portal"

    def test_falls_back_to_door_name_without_title(self, mock_coordinator):
        from custom_components.fermax_blue.lock import FermaxDoorLock

        lock = FermaxDoorLock(mock_coordinator, "GENERAL", "")
        assert lock.name == "GENERAL"

    def test_starts_locked(self, mock_coordinator):
        assert self._make_lock(mock_coordinator).is_locked is True

    @pytest.mark.asyncio
    async def test_unlock_opens_the_door_and_reports_unlocked(self, mock_coordinator):
        mock_coordinator.open_door = AsyncMock(return_value=True)
        lock = self._make_lock(mock_coordinator)
        lock.hass = MagicMock()
        lock.async_write_ha_state = MagicMock()

        with patch("custom_components.fermax_blue.lock.async_call_later"):
            await lock.async_unlock()

        mock_coordinator.open_door.assert_awaited_once_with("GENERAL")
        assert lock.is_locked is False

    @pytest.mark.asyncio
    async def test_stays_locked_when_the_api_call_fails(self, mock_coordinator):
        """A failed open must not tell the user the door is open."""
        mock_coordinator.open_door = AsyncMock(return_value=False)
        lock = self._make_lock(mock_coordinator)
        lock.hass = MagicMock()
        lock.async_write_ha_state = MagicMock()

        with (
            patch("custom_components.fermax_blue.lock.async_call_later") as call_later,
            pytest.raises(HomeAssistantError),
        ):
            await lock.async_unlock()

        assert lock.is_locked is True
        call_later.assert_not_called()

    @pytest.mark.asyncio
    async def test_auto_relocks_after_the_timer_fires(self, mock_coordinator):
        from custom_components.fermax_blue.lock import AUTO_LOCK_SECONDS

        mock_coordinator.open_door = AsyncMock(return_value=True)
        lock = self._make_lock(mock_coordinator)
        lock.hass = MagicMock()
        lock.async_write_ha_state = MagicMock()

        with patch("custom_components.fermax_blue.lock.async_call_later") as call_later:
            await lock.async_unlock()
            assert call_later.call_args[0][1] == AUTO_LOCK_SECONDS
            auto_lock = call_later.call_args[0][2]

        auto_lock(None)

        assert lock.is_locked is True

    @pytest.mark.asyncio
    async def test_second_unlock_cancels_the_pending_relock(self, mock_coordinator):
        """Otherwise the first timer relocks the door mid-way through the second opening."""
        mock_coordinator.open_door = AsyncMock(return_value=True)
        lock = self._make_lock(mock_coordinator)
        lock.hass = MagicMock()
        lock.async_write_ha_state = MagicMock()
        first_unsub = MagicMock()

        with patch(
            "custom_components.fermax_blue.lock.async_call_later",
            side_effect=[first_unsub, MagicMock()],
        ):
            await lock.async_unlock()
            await lock.async_unlock()

        first_unsub.assert_called_once()
        assert lock.is_locked is False

    @pytest.mark.asyncio
    async def test_lock_is_a_local_no_op(self, mock_coordinator):
        """Doors auto-lock physically; locking must not call the API."""
        mock_coordinator.open_door = AsyncMock(return_value=True)
        lock = self._make_lock(mock_coordinator)
        lock.hass = MagicMock()
        lock.async_write_ha_state = MagicMock()

        with patch("custom_components.fermax_blue.lock.async_call_later"):
            await lock.async_unlock()
        await lock.async_lock()

        assert lock.is_locked is True
        mock_coordinator.open_door.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_setup_entry_creates_one_lock_per_door(self, mock_coordinator):
        from custom_components.fermax_blue.api import AccessDoor
        from custom_components.fermax_blue.lock import async_setup_entry

        mock_coordinator.pairing.access_doors["ZAGUAN"] = AccessDoor(
            name="ZAGUAN",
            title="Zaguan",
            access_id={"block": 100, "subblock": -1, "number": 1},
            visible=False,
        )
        entry = MagicMock()
        entry.entry_id = "entry_1"
        hass = MagicMock()
        entry.runtime_data = [mock_coordinator]
        added = []

        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        # Doors are created regardless of the unreliable `visible` flag
        assert sorted(lock.unique_id for lock in added) == [
            "test_dev_GENERAL_lock",
            "test_dev_ZAGUAN_lock",
        ]


class TestConnectionBinarySensor:
    """Connectivity sensor must report unknown, not offline, when data is missing."""

    def _make_sensor(self, mock_coordinator):
        from custom_components.fermax_blue.binary_sensor import FermaxConnectionSensor

        return FermaxConnectionSensor(mock_coordinator)

    def test_unique_id_and_device_class(self, mock_coordinator):
        from homeassistant.components.binary_sensor import BinarySensorDeviceClass

        sensor = self._make_sensor(mock_coordinator)

        assert sensor.unique_id == "test_dev_connection"
        assert sensor.device_class == BinarySensorDeviceClass.CONNECTIVITY

    def test_on_when_connected(self, mock_coordinator):
        assert self._make_sensor(mock_coordinator).is_on is True

    def test_off_when_disconnected(self, mock_coordinator):
        mock_coordinator.data = {"connection_state": "Disconnected"}
        assert self._make_sensor(mock_coordinator).is_on is False

    def test_unknown_without_data(self, mock_coordinator):
        """None (unknown) is honest; False would claim the intercom is offline."""
        mock_coordinator.data = None
        assert self._make_sensor(mock_coordinator).is_on is None

    def test_disconnected_intercom_reads_off_not_unavailable(self, mock_coordinator):
        mock_coordinator.data = {"connection_state": "Disconnected"}
        sensor = self._make_sensor(mock_coordinator)
        assert sensor.available is True
        assert sensor.is_on is False

    def test_unavailable_when_the_cloud_stops_answering(self, mock_coordinator):
        mock_coordinator.last_update_success = False
        assert self._make_sensor(mock_coordinator).available is False

    def test_is_a_diagnostic_entity(self, mock_coordinator):
        from homeassistant.const import EntityCategory

        assert self._make_sensor(mock_coordinator).entity_category == EntityCategory.DIAGNOSTIC

    @pytest.mark.asyncio
    async def test_setup_entry_creates_the_descriptor_sensors(self, mock_coordinator):
        from custom_components.fermax_blue.binary_sensor import (
            BINARY_SENSOR_TYPES,
            async_setup_entry,
        )

        entry = MagicMock()
        entry.entry_id = "entry_1"
        hass = MagicMock()
        entry.runtime_data = [mock_coordinator]
        added = []

        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        assert len(added) == len(BINARY_SENSOR_TYPES)


class TestSwitchesWithoutPush:
    """Set up without Firebase credentials (#203): no switch that needs the push token."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("listener", "expected"), [(None, False), (MagicMock(), True)])
    async def test_push_switches_follow_the_listener(self, mock_coordinator, listener, expected):
        from custom_components.fermax_blue.switch import (
            FermaxDndSwitch,
            FermaxNotificationSwitch,
            async_setup_entry,
        )

        mock_coordinator.notification_listener = listener
        entry = MagicMock()
        entry.runtime_data = [mock_coordinator]
        added = []

        await async_setup_entry(MagicMock(), entry, lambda entities: added.extend(entities))

        kinds = {type(entity) for entity in added}
        assert (FermaxDndSwitch in kinds) is expected
        assert (FermaxNotificationSwitch in kinds) is expected
        assert len(added) == (5 if expected else 3)


class TestOpenDoorButton:
    """Per-door open button — the other path that opens a door."""

    def _make_button(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxOpenDoorButton

        return FermaxOpenDoorButton(mock_coordinator, "GENERAL", "Portal")

    def test_unique_id_and_translated_name(self, mock_coordinator):
        button = self._make_button(mock_coordinator)

        assert button.unique_id == "test_dev_GENERAL_open"
        # The name comes from the translations ("Open {door}"), never hard-coded English
        assert button.translation_key == "open_door"
        assert button.translation_placeholders == {"door": "Portal"}

    def test_falls_back_to_door_name_without_title(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxOpenDoorButton

        button = FermaxOpenDoorButton(mock_coordinator, "GENERAL", "")
        assert button.translation_placeholders == {"door": "GENERAL"}

    def test_every_language_names_the_door(self):
        import json
        from pathlib import Path

        folder = Path(__file__).parent.parent / "custom_components/fermax_blue/translations"
        for path in folder.glob("*.json"):
            name = json.loads(path.read_text())["entity"]["button"]["open_door"]["name"]
            assert "{door}" in name, path.name

    @pytest.mark.asyncio
    async def test_press_opens_the_door(self, mock_coordinator):
        mock_coordinator.open_door = AsyncMock(return_value=True)
        button = self._make_button(mock_coordinator)

        await button.async_press()

        mock_coordinator.open_door.assert_awaited_once_with("GENERAL")

    @pytest.mark.asyncio
    async def test_failed_press_reaches_the_user(self, mock_coordinator):
        """A failed open must surface in the UI, not only in the log."""
        mock_coordinator.open_door = AsyncMock(return_value=False)
        button = self._make_button(mock_coordinator)

        with pytest.raises(HomeAssistantError):
            await button.async_press()

        mock_coordinator.open_door.assert_awaited_once()


class TestCameraPreviewButton:
    """Camera preview button."""

    def _make_button(self, mock_coordinator):
        from custom_components.fermax_blue.button import FermaxCameraPreviewButton

        return FermaxCameraPreviewButton(mock_coordinator)

    def test_unique_id(self, mock_coordinator):
        assert self._make_button(mock_coordinator).unique_id == "test_dev_camera_preview"

    @pytest.mark.asyncio
    async def test_press_starts_preview(self, mock_coordinator):
        result = MagicMock()
        result.description = "Auto on is starting"
        mock_coordinator.start_camera_preview = AsyncMock(return_value=result)
        button = self._make_button(mock_coordinator)

        await button.async_press()

        mock_coordinator.start_camera_preview.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_press_reports_a_refused_preview(self, mock_coordinator):
        mock_coordinator.start_camera_preview = AsyncMock(return_value=None)
        button = self._make_button(mock_coordinator)

        with pytest.raises(HomeAssistantError):
            await button.async_press()

        mock_coordinator.start_camera_preview.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_setup_entry_creates_a_button_per_door_plus_the_fixed_four(
        self, mock_coordinator
    ):
        from custom_components.fermax_blue.button import async_setup_entry

        entry = MagicMock()
        entry.entry_id = "entry_1"
        hass = MagicMock()
        entry.runtime_data = [mock_coordinator]
        added = []

        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        ids = sorted(button.unique_id for button in added)
        assert ids == [
            "test_dev_GENERAL_open",
            "test_dev_call_guard",
            "test_dev_camera_preview",
            "test_dev_f1",
            "test_dev_video_source",
        ]


class TestCameraImageSelection:
    """Which frame the camera serves, and when it reports itself available."""

    def _make_camera(self, mock_coordinator):
        from custom_components.fermax_blue.camera import FermaxCamera

        return FermaxCamera(mock_coordinator)

    def test_unique_id(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = None
        assert self._make_camera(mock_coordinator).unique_id == "test_dev_camera"

    @pytest.mark.asyncio
    async def test_live_frame_wins_over_last_photo(self, mock_coordinator):
        mock_coordinator.last_photo = b"old-photo"
        mock_coordinator.stream_session = MagicMock(latest_frame=b"live-frame")

        assert await self._make_camera(mock_coordinator).async_camera_image() == b"live-frame"

    @pytest.mark.asyncio
    async def test_falls_back_to_last_photo_without_a_stream(self, mock_coordinator):
        mock_coordinator.last_photo = b"old-photo"
        mock_coordinator.stream_session = None

        assert await self._make_camera(mock_coordinator).async_camera_image() == b"old-photo"

    @pytest.mark.asyncio
    async def test_returns_none_with_nothing_to_serve(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = None

        assert await self._make_camera(mock_coordinator).async_camera_image() is None

    def test_available_with_only_a_persisted_photo(self, mock_coordinator):
        """Survives a restart: the persisted frame alone keeps the entity usable."""
        mock_coordinator.last_photo = b"photo"
        mock_coordinator.stream_session = None

        assert self._make_camera(mock_coordinator).available is True

    def test_available_with_only_a_live_frame(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = MagicMock(latest_frame=b"frame")

        assert self._make_camera(mock_coordinator).available is True

    def test_is_on_true_whenever_a_photo_exists(self, mock_coordinator):
        """HA answers 503 on camera_proxy when is_on is False."""
        mock_coordinator.last_photo = b"photo"
        mock_coordinator.stream_session = None
        camera = self._make_camera(mock_coordinator)

        assert camera.is_streaming is False
        assert camera.is_on is True

    def test_is_on_false_when_there_is_nothing(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = None

        assert self._make_camera(mock_coordinator).is_on is False

    def test_is_streaming_tracks_the_session(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = MagicMock(is_active=True)

        camera = self._make_camera(mock_coordinator)
        assert camera.is_streaming is True
        assert camera.is_on is True

    @pytest.mark.asyncio
    async def test_turn_off_stops_the_stream(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = None
        mock_coordinator.stop_stream = AsyncMock()

        await self._make_camera(mock_coordinator).async_turn_off()

        mock_coordinator.stop_stream.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_setup_entry_creates_one_camera(self, mock_coordinator):
        from custom_components.fermax_blue.camera import async_setup_entry

        entry = MagicMock()
        entry.entry_id = "entry_1"
        hass = MagicMock()
        entry.runtime_data = [mock_coordinator]
        added = []

        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        assert [camera.unique_id for camera in added] == ["test_dev_camera"]


class TestEventEntities:
    """Doorbell, door-opened and camera-on event entities."""

    def _make(self, cls, mock_coordinator):
        entity = cls(mock_coordinator)
        entity.hass = MagicMock()
        entity.async_write_ha_state = MagicMock()
        entity._trigger_event = MagicMock()
        return entity

    def test_unique_ids_and_types(self, mock_coordinator):
        from custom_components.fermax_blue.event import (
            FermaxCameraOnEvent,
            FermaxDoorOpenedEvent,
        )

        opened = FermaxDoorOpenedEvent(mock_coordinator)
        camera_on = FermaxCameraOnEvent(mock_coordinator)

        assert opened.unique_id == "test_dev_door_opened_event"
        assert opened.event_types == ["door_opened"]
        assert camera_on.unique_id == "test_dev_camera_on_event"
        assert camera_on.event_types == ["camera_on"]

    def test_each_entity_fires_its_own_event_type(self, mock_coordinator):
        from custom_components.fermax_blue.event import (
            FermaxCameraOnEvent,
            FermaxDoorbellEvent,
            FermaxDoorOpenedEvent,
        )

        for cls, event_type in (
            (FermaxDoorbellEvent, "ring"),
            (FermaxDoorOpenedEvent, "door_opened"),
            (FermaxCameraOnEvent, "camera_on"),
        ):
            entity = self._make(cls, mock_coordinator)
            entity._handle_event()
            entity._trigger_event.assert_called_once_with(event_type)

    def test_ring_carries_the_calling_door(self, mock_coordinator):
        # Raw AccessDoorKey, UNSUPPORTED included: tells apart panels on one monitor (#115)
        from custom_components.fermax_blue.event import FermaxDoorbellEvent

        entity = self._make(FermaxDoorbellEvent, mock_coordinator)
        entity._handle_event("UNSUPPORTED")
        entity._trigger_event.assert_called_once_with("ring", {"door": "UNSUPPORTED"})

    def test_ring_carries_the_call_room(self, mock_coordinator):
        # Two panels both UNSUPPORTED: the call's room still tells them apart (#215)
        from custom_components.fermax_blue.event import FermaxDoorbellEvent

        entity = self._make(FermaxDoorbellEvent, mock_coordinator)
        entity._handle_event("UNSUPPORTED", "room1")
        entity._trigger_event.assert_called_once_with(
            "ring", {"door": "UNSUPPORTED", "room_id": "room1"}
        )
        entity._handle_event(None, "room2")
        entity._trigger_event.assert_called_with("ring", {"room_id": "room2"})

    def test_call_event_fires_calls_taken_or_ended_elsewhere(self, mock_coordinator):
        # Its own entity: the doorbell event stays ring-only for existing automations (#197)
        from custom_components.fermax_blue.event import FermaxCallStatusEvent, FermaxDoorbellEvent

        assert self._make(FermaxDoorbellEvent, mock_coordinator).event_types == ["ring"]
        entity = self._make(FermaxCallStatusEvent, mock_coordinator)
        assert entity.unique_id == "test_dev_call_event"
        assert entity.event_types == ["call_attended", "call_ended"]
        entity._handle_event("call_attended", "room1", None)
        entity._trigger_event.assert_called_once_with("call_attended", {"room_id": "room1"})
        entity._handle_event("call_ended", None, None)
        entity._trigger_event.assert_called_with("call_ended", None)
        entity._handle_event("call_ended", "room1", "missed")
        entity._trigger_event.assert_called_with(
            "call_ended", {"room_id": "room1", "reason": "missed"}
        )
        assert entity.async_write_ha_state.call_count == 3

    @pytest.mark.asyncio
    async def test_doorbell_listens_to_the_device_whatever_its_doors(self, mock_coordinator):
        # Panel doors (#97) are named after the panel, not after the push's AccessDoorKey
        from custom_components.fermax_blue import event as event_module

        mock_coordinator.pairing = MagicMock(
            device_id="test_dev", access_doors={"panel_1_0_1": MagicMock()}
        )
        entity = event_module.FermaxDoorbellEvent(mock_coordinator)
        entity.hass = MagicMock()
        entity.async_on_remove = MagicMock()

        with (
            patch(
                "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
                new_callable=AsyncMock,
            ),
            patch.object(event_module, "async_dispatcher_connect") as connect,
        ):
            await entity.async_added_to_hass()

        connect.assert_called_once_with(
            entity.hass, "fermax_blue_doorbell_ring_test_dev", entity._handle_event
        )

    @pytest.mark.asyncio
    async def test_call_event_listens_to_its_device(self, mock_coordinator):
        from custom_components.fermax_blue import event as event_module

        entity = event_module.FermaxCallStatusEvent(mock_coordinator)
        entity.hass = MagicMock()
        entity.async_on_remove = MagicMock()

        with (
            patch(
                "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
                new_callable=AsyncMock,
            ),
            patch.object(event_module, "async_dispatcher_connect") as connect,
        ):
            await entity.async_added_to_hass()

        connect.assert_called_once_with(
            entity.hass, "fermax_blue_call_status_test_dev", entity._handle_event
        )

    @pytest.mark.asyncio
    async def test_setup_entry_creates_the_four_event_entities(self, mock_coordinator):
        from custom_components.fermax_blue.event import async_setup_entry

        entry = MagicMock()
        entry.entry_id = "entry_1"
        hass = MagicMock()
        entry.runtime_data = [mock_coordinator]
        added = []

        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        assert sorted(entity.unique_id for entity in added) == [
            "test_dev_call_event",
            "test_dev_camera_on_event",
            "test_dev_door_opened_event",
            "test_dev_doorbell_event",
        ]


def _setup_hass(mock_coordinator):
    """Return (hass, entry) wired so a platform's async_setup_entry finds the coordinator."""

    entry = MagicMock()
    entry.entry_id = "entry_1"
    hass = MagicMock()
    entry.runtime_data = [mock_coordinator]
    return hass, entry


class TestNotificationSwitch:
    """The notifications switch mirrors and drives the FCM listener."""

    def _make(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxNotificationSwitch

        switch = FermaxNotificationSwitch(mock_coordinator)
        switch.async_write_ha_state = MagicMock()
        return switch

    def test_unique_id(self, mock_coordinator):
        assert self._make(mock_coordinator).unique_id == "test_dev_notifications"

    def test_is_on_reflects_listener_started(self, mock_coordinator):
        mock_coordinator.notification_listener.is_started = True
        assert self._make(mock_coordinator).is_on is True
        mock_coordinator.notification_listener.is_started = False
        assert self._make(mock_coordinator).is_on is False

    def test_is_on_falls_back_to_local_flag_without_listener(self, mock_coordinator):
        mock_coordinator.notification_listener = None
        assert self._make(mock_coordinator).is_on is True

    @pytest.mark.asyncio
    async def test_turn_on_writes_state_once_connected(self, mock_coordinator):
        """The switch must not read the listener while it is still connecting."""
        calls = []
        listener = mock_coordinator.notification_listener
        mock_coordinator.start_notifications = AsyncMock(
            side_effect=lambda: calls.append("start") or True
        )
        listener.wait_started = AsyncMock(side_effect=lambda: calls.append("connected"))
        switch = self._make(mock_coordinator)
        switch.async_write_ha_state.side_effect = lambda: calls.append("write")

        await switch.async_turn_on()

        assert calls == ["start", "connected", "write"]

    @pytest.mark.asyncio
    async def test_turn_on_raises_when_registration_fails(self, mock_coordinator):
        from homeassistant.exceptions import HomeAssistantError

        mock_coordinator.start_notifications = AsyncMock(return_value=False)
        switch = self._make(mock_coordinator)

        with pytest.raises(HomeAssistantError) as err:
            await switch.async_turn_on()

        assert err.value.translation_key == "push_registration_failed"
        switch.async_write_ha_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_turn_on_starts_the_listener(self, mock_coordinator):
        mock_coordinator.start_notifications = AsyncMock(return_value=True)
        mock_coordinator.notification_listener.wait_started = AsyncMock()
        switch = self._make(mock_coordinator)

        await switch.async_turn_on()

        mock_coordinator.start_notifications.assert_awaited_once()
        assert switch._is_on is True

    @pytest.mark.asyncio
    async def test_turn_on_gives_up_waiting_for_a_slow_connection(self, mock_coordinator):
        async def never():
            await asyncio.sleep(3600)

        mock_coordinator.notification_listener.start = AsyncMock()
        mock_coordinator.notification_listener.wait_started = never
        switch = self._make(mock_coordinator)

        with patch("custom_components.fermax_blue.switch.NOTIFICATION_START_TIMEOUT", 0.01):
            await switch.async_turn_on()

        switch.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_turn_off_stops_the_listener(self, mock_coordinator):
        mock_coordinator.notification_listener.stop = AsyncMock()
        switch = self._make(mock_coordinator)

        await switch.async_turn_off()

        mock_coordinator.notification_listener.stop.assert_awaited_once()
        assert switch._is_on is False

    @pytest.mark.asyncio
    async def test_turn_on_is_a_no_op_without_listener(self, mock_coordinator):
        mock_coordinator.notification_listener = None
        switch = self._make(mock_coordinator)

        await switch.async_turn_on()  # must not raise

        switch.async_write_ha_state.assert_not_called()


class TestSwitchStateReads:
    """Optimistic and local-setting reads on the remaining switches."""

    def test_dnd_returns_optimistic_state_while_pending(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxDndSwitch

        mock_coordinator.dnd_enabled = False
        switch = FermaxDndSwitch(mock_coordinator)
        switch._optimistic_state = True
        assert switch.is_on is True

    def test_photo_caller_optimistic_and_missing_device_info(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxPhotoCallerSwitch

        switch = FermaxPhotoCallerSwitch(mock_coordinator)
        switch._optimistic_state = True
        assert switch.is_on is True

        switch._optimistic_state = None
        mock_coordinator.device_info = None
        assert switch.is_on is None

    def test_ring_preview_reads_coordinator_and_is_always_available(self, mock_coordinator):
        from custom_components.fermax_blue.switch import FermaxRingPreviewSwitch

        mock_coordinator.ring_preview = True
        switch = FermaxRingPreviewSwitch(mock_coordinator)
        assert switch.is_on is True
        assert switch.available is True

    @pytest.mark.asyncio
    async def test_setup_creates_all_four_switches_with_listener(self, mock_coordinator):
        from custom_components.fermax_blue.switch import async_setup_entry

        hass, entry = _setup_hass(mock_coordinator)
        added = []
        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        assert sorted(entity.unique_id for entity in added) == [
            "test_dev_dnd",
            "test_dev_notifications",
            "test_dev_photo_caller",
            "test_dev_ring_photo",
            "test_dev_ring_preview",
        ]

    @pytest.mark.asyncio
    async def test_setup_skips_notifications_without_listener(self, mock_coordinator):
        from custom_components.fermax_blue.switch import async_setup_entry

        mock_coordinator.notification_listener = None
        hass, entry = _setup_hass(mock_coordinator)
        added = []
        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        unique_ids = {entity.unique_id for entity in added}
        assert "test_dev_notifications" not in unique_ids
        assert len(added) == 3


class TestGenericSensorValues:
    """FermaxSensor.native_value and extra_state_attributes across keys."""

    def _make(self, mock_coordinator, key):
        from custom_components.fermax_blue.sensor import FermaxSensor

        return FermaxSensor(mock_coordinator, key)

    def test_wifi_signal_value_and_missing_data(self, mock_coordinator):
        mock_coordinator.data = {"wireless_signal": 3}
        assert self._make(mock_coordinator, "wifi_signal").native_value == 3
        mock_coordinator.data = None
        assert self._make(mock_coordinator, "wifi_signal").native_value is None

    def test_device_status_value_and_missing_data(self, mock_coordinator):
        mock_coordinator.data = {"status": "ACTIVATED"}
        assert self._make(mock_coordinator, "device_status").native_value == "ACTIVATED"
        mock_coordinator.data = None
        assert self._make(mock_coordinator, "device_status").native_value is None

    def test_last_opening_and_last_call_are_none_without_records(self, mock_coordinator):
        mock_coordinator.last_opening = None
        mock_coordinator.last_call = None
        assert self._make(mock_coordinator, "last_opening").native_value is None
        assert self._make(mock_coordinator, "last_call").native_value is None

    def test_non_attribute_sensor_has_no_extra_attributes(self, mock_coordinator):
        assert self._make(mock_coordinator, "wifi_signal").extra_state_attributes is None

    def test_extra_attributes_none_when_records_absent(self, mock_coordinator):
        mock_coordinator.last_opening = None
        mock_coordinator.last_call = None
        assert self._make(mock_coordinator, "last_opening").extra_state_attributes is None
        assert self._make(mock_coordinator, "last_call").extra_state_attributes is None

    @pytest.mark.asyncio
    async def test_setup_creates_the_four_sensors(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import async_setup_entry

        hass, entry = _setup_hass(mock_coordinator)
        added = []
        registry = MagicMock()
        registry.async_get_entity_id.return_value = "sensor.old_status"
        with patch("custom_components.fermax_blue.sensor.er.async_get", return_value=registry):
            await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        # the superseded `<device>_status` sensor of old installs is dropped
        registry.async_get_entity_id.assert_called_once_with(
            "sensor", "fermax_blue", "test_dev_status"
        )
        registry.async_remove.assert_called_once_with("sensor.old_status")
        assert sorted(entity.unique_id for entity in added) == [
            "test_dev_device_status",
            "test_dev_last_call",
            "test_dev_last_opening",
            "test_dev_wifi_signal",
        ]


class TestCallModeSelect:
    """The call-mode select is a purely local, always-available control."""

    def _make(self, mock_coordinator):
        from custom_components.fermax_blue.select import FermaxCallModeSelect

        select = FermaxCallModeSelect(mock_coordinator)
        select.async_write_ha_state = MagicMock()
        return select

    def test_current_option_and_availability(self, mock_coordinator):
        mock_coordinator.call_mode = "notify_only"
        select = self._make(mock_coordinator)
        assert select.current_option == "notify_only"
        assert select.available is True

    @pytest.mark.asyncio
    async def test_select_option_updates_the_coordinator(self, mock_coordinator):
        select = self._make(mock_coordinator)

        await select.async_select_option("record")

        assert mock_coordinator.call_mode == "record"
        select.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_creates_one_select_per_coordinator(self, mock_coordinator):
        from custom_components.fermax_blue.select import async_setup_entry

        hass, entry = _setup_hass(mock_coordinator)
        added = []
        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        assert [entity.unique_id for entity in added] == ["test_dev_call_mode"]


class TestStreamDurationNumber:
    """The stream-duration number is a purely local, always-available control."""

    def _make(self, mock_coordinator):
        from custom_components.fermax_blue.number import FermaxStreamDurationNumber

        number = FermaxStreamDurationNumber(mock_coordinator)
        number.async_write_ha_state = MagicMock()
        return number

    def test_native_value_and_availability(self, mock_coordinator):
        mock_coordinator.stream_duration = 30
        number = self._make(mock_coordinator)
        assert number.native_value == 30
        assert number.available is True

    @pytest.mark.asyncio
    async def test_set_native_value_coerces_to_int(self, mock_coordinator):
        number = self._make(mock_coordinator)

        await number.async_set_native_value(45.0)

        assert mock_coordinator.stream_duration == 45
        number.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_creates_one_number_per_coordinator(self, mock_coordinator):
        from custom_components.fermax_blue.number import async_setup_entry

        hass, entry = _setup_hass(mock_coordinator)
        added = []
        await async_setup_entry(hass, entry, lambda entities: added.extend(entities))

        assert [entity.unique_id for entity in added] == ["test_dev_stream_duration"]


class TestCameraBehavior:
    """Image serving, availability and the MJPEG stream loop."""

    def _make(self, mock_coordinator):
        from custom_components.fermax_blue.camera import FermaxCamera

        return FermaxCamera(mock_coordinator)

    def test_available_when_last_photo_exists(self, mock_coordinator):
        mock_coordinator.last_photo = b"JPEG"
        mock_coordinator.stream_session = None
        assert self._make(mock_coordinator).available is True

    def test_available_when_live_frame_exists(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = MagicMock(latest_frame=b"FRAME")
        assert self._make(mock_coordinator).available is True

    def test_availability_falls_back_to_connection_state(self, mock_coordinator):
        mock_coordinator.last_photo = None
        mock_coordinator.stream_session = None
        mock_coordinator.data = {"connection_state": "Connected"}
        assert self._make(mock_coordinator).available is True
        mock_coordinator.data = {"connection_state": "Disconnected"}
        assert self._make(mock_coordinator).available is False

    @pytest.mark.asyncio
    async def test_camera_image_prefers_live_frame(self, mock_coordinator):
        mock_coordinator.last_photo = b"PHOTO"
        mock_coordinator.stream_session = MagicMock(latest_frame=b"LIVE")
        assert await self._make(mock_coordinator).async_camera_image() == b"LIVE"

    @pytest.mark.asyncio
    async def test_camera_image_falls_back_to_last_photo(self, mock_coordinator):
        mock_coordinator.last_photo = b"PHOTO"
        mock_coordinator.stream_session = None
        assert await self._make(mock_coordinator).async_camera_image() == b"PHOTO"

    def test_is_streaming_and_is_on(self, mock_coordinator):
        mock_coordinator.stream_session = MagicMock(is_active=True)
        camera = self._make(mock_coordinator)
        assert camera.is_streaming is True
        assert camera.is_on is True

        mock_coordinator.stream_session = None
        mock_coordinator.last_photo = b"PHOTO"
        assert camera.is_streaming is False
        assert camera.is_on is True

        mock_coordinator.last_photo = None
        assert camera.is_on is False

    def test_doorbell_ring_writes_state(self, mock_coordinator):
        camera = self._make(mock_coordinator)
        camera.async_write_ha_state = MagicMock()

        camera._on_doorbell_ring("GENERAL")

        camera.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_turn_off_stops_the_stream(self, mock_coordinator):
        mock_coordinator.stop_stream = AsyncMock()
        await self._make(mock_coordinator).async_turn_off()
        mock_coordinator.stop_stream.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_turn_on_logs_the_started_session(self, mock_coordinator):
        result = MagicMock(description="Auto on is starting")
        mock_coordinator.start_camera_preview = AsyncMock(return_value=result)
        camera = self._make(mock_coordinator)

        await camera.async_turn_on()

        mock_coordinator.start_camera_preview.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_mjpeg_stream_writes_live_frame_then_stops(self, mock_coordinator):
        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.stream_session = MagicMock(latest_frame=b"LIVEJPEG", is_active=True)
        mock_coordinator.last_photo = None
        camera = self._make(mock_coordinator)

        response = MagicMock()
        response.prepare = AsyncMock()
        response.write = AsyncMock()

        async def _stop(_delay):
            raise ConnectionResetError

        with (
            patch.object(camera_module.web, "StreamResponse", return_value=response),
            patch.object(camera_module.asyncio, "sleep", side_effect=_stop),
        ):
            await camera.handle_async_mjpeg_stream(MagicMock())

        response.prepare.assert_awaited_once()
        written = b"".join(call.args[0] for call in response.write.await_args_list)
        assert b"LIVEJPEG" in written

    @pytest.mark.asyncio
    async def test_mjpeg_stream_serves_last_photo_without_live_stream(self, mock_coordinator):
        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.stream_session = None
        mock_coordinator.last_photo = b"PHOTOJPEG"
        camera = self._make(mock_coordinator)

        response = MagicMock()
        response.prepare = AsyncMock()
        response.write = AsyncMock()

        async def _stop(_delay):
            raise ConnectionResetError

        with (
            patch.object(camera_module.web, "StreamResponse", return_value=response),
            patch.object(camera_module.asyncio, "sleep", side_effect=_stop),
        ):
            await camera.handle_async_mjpeg_stream(MagicMock())

        written = b"".join(call.args[0] for call in response.write.await_args_list)
        assert b"PHOTOJPEG" in written

    @pytest.mark.asyncio
    async def test_mjpeg_stream_draws_the_wake_up_bar(self, mock_coordinator):
        import io

        from PIL import Image

        from custom_components.fermax_blue import camera as camera_module

        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (0, 0, 0)).save(buf, format="JPEG")
        mock_coordinator.stream_session = None
        mock_coordinator.last_photo = buf.getvalue()
        mock_coordinator.wake_progress.return_value = 50.0
        camera = self._make(mock_coordinator)

        response = MagicMock()
        response.prepare = AsyncMock()
        response.write = AsyncMock()
        delays = []

        async def _stop(delay):
            delays.append(delay)
            raise ConnectionResetError

        with (
            patch.object(camera_module.web, "StreamResponse", return_value=response),
            patch.object(camera_module.asyncio, "sleep", side_effect=_stop),
        ):
            await camera.handle_async_mjpeg_stream(MagicMock())

        written = response.write.await_args_list[0].args[0]
        jpeg = written[written.index(b"\r\n\r\n") + 4 : -2]
        img = Image.open(io.BytesIO(jpeg))
        assert img.size == (320, 240)
        # Bar filled up to the middle: blue on the left half, grey on the right
        bar_y = 240 - 24 + 3
        assert img.getpixel((100, bar_y))[2] > 150
        assert img.getpixel((220, bar_y))[2] < 150
        assert delays == [0.5]

    @pytest.mark.asyncio
    async def test_mjpeg_wake_frame_is_drawn_off_the_loop_once_per_level(self, mock_coordinator):
        import threading

        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.stream_session = None
        mock_coordinator.last_photo = b"PHOTO"
        levels = iter([10.2, 10.7, 11.0, None])
        mock_coordinator.wake_progress.side_effect = lambda: next(levels)
        camera = self._make(mock_coordinator)
        response = MagicMock()
        response.prepare = AsyncMock()
        response.write = AsyncMock()
        threads = []

        def draw(jpeg, progress):
            threads.append(threading.get_ident())
            return f"bar{int(progress)}".encode()

        sleeps = 0

        async def _sleep(_delay):
            nonlocal sleeps
            sleeps += 1
            if sleeps == 4:
                raise ConnectionResetError

        with (
            patch.object(camera_module.web, "StreamResponse", return_value=response),
            patch.object(camera_module.asyncio, "sleep", side_effect=_sleep),
            patch.object(camera_module, "_with_wake_progress", side_effect=draw),
        ):
            await camera.handle_async_mjpeg_stream(MagicMock())

        # 10.2 and 10.7 share a level: two draws (10, 11), both in a worker thread
        assert len(threads) == 2
        assert threading.get_ident() not in threads
        written = [call.args[0] for call in response.write.await_args_list]
        assert [b"bar10" in w for w in written[:2]] == [True, True]
        assert b"bar11" in written[2]

    @pytest.mark.asyncio
    async def test_mjpeg_cancellation_propagates(self, mock_coordinator):
        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.stream_session = None
        mock_coordinator.last_photo = b"PHOTO"
        camera = self._make(mock_coordinator)
        response = MagicMock()
        response.prepare = AsyncMock()
        response.write = AsyncMock()

        async def _cancel(_delay):
            raise asyncio.CancelledError

        with (
            patch.object(camera_module.web, "StreamResponse", return_value=response),
            patch.object(camera_module.asyncio, "sleep", side_effect=_cancel),
            pytest.raises(asyncio.CancelledError),
        ):
            await camera.handle_async_mjpeg_stream(MagicMock())

        assert mock_coordinator.mjpeg_clients == 0  # the viewer is still released

    def test_wake_up_bar_on_a_missing_photo(self):
        from custom_components.fermax_blue.camera import _with_wake_progress

        assert _with_wake_progress(None, -1.0).startswith(b"\xff\xd8")
        assert _with_wake_progress(b"broken", 10.0).startswith(b"\xff\xd8")

    @pytest.mark.asyncio
    async def test_added_to_hass_subscribes_to_each_door_ring(self, mock_coordinator):
        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.last_photo = b"PHOTO"
        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.async_on_remove = MagicMock()
        camera.async_write_ha_state = MagicMock()

        with (
            patch(
                "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
                new_callable=AsyncMock,
            ),
            patch.object(
                camera_module, "async_dispatcher_connect", return_value="unsub"
            ) as connect,
        ):
            await camera.async_added_to_hass()

        # One ring subscription for the device, and state written because a photo exists.
        connect.assert_called_once_with(
            camera.hass, "fermax_blue_doorbell_ring_test_dev", camera._on_doorbell_ring
        )
        camera.async_on_remove.assert_any_call("unsub")
        camera.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_camera_registers_go2rtc_immediately_when_running(self, mock_coordinator):
        from homeassistant.core import CoreState

        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.last_photo = None
        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.state = CoreState.running
        camera.hass.data = {}
        tasks: list[asyncio.Task] = []

        def _create_task(coro, **_kwargs):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        camera.hass.async_create_task = MagicMock(side_effect=_create_task)
        camera.hass.async_run_hass_job = MagicMock(side_effect=lambda job, *args: job.target(*args))
        camera.async_on_remove = MagicMock()

        with (
            patch(
                "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
                new_callable=AsyncMock,
            ),
            patch.object(camera_module, "async_dispatcher_connect", return_value="unsub"),
            patch.object(
                camera_module, "async_register_go2rtc_stream", new_callable=AsyncMock
            ) as register,
        ):
            await camera.async_added_to_hass()
            assert len(tasks) == 1
            await tasks[0]

        register.assert_awaited_once_with(camera.hass, camera)

    @pytest.mark.asyncio
    async def test_camera_registers_go2rtc_on_ha_started_when_starting(self, mock_coordinator):
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
        from homeassistant.core import CoreState

        from custom_components.fermax_blue import camera as camera_module

        mock_coordinator.last_photo = None
        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.state = CoreState.starting
        camera.hass.data = {}
        tasks: list[asyncio.Task] = []

        def _create_task(coro, **_kwargs):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        camera.hass.async_create_task = MagicMock(side_effect=_create_task)
        camera.hass.async_run_hass_job = MagicMock(side_effect=lambda job, *args: job.target(*args))
        camera.async_on_remove = MagicMock()

        with (
            patch(
                "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
                new_callable=AsyncMock,
            ),
            patch.object(camera_module, "async_dispatcher_connect", return_value="unsub"),
            patch.object(
                camera_module, "async_register_go2rtc_stream", new_callable=AsyncMock
            ) as register,
        ):
            await camera.async_added_to_hass()
            camera.hass.bus.async_listen_once.assert_called_once()
            event_name, cb = camera.hass.bus.async_listen_once.call_args.args
            assert event_name == EVENT_HOMEASSISTANT_STARTED
            assert tasks == []  # deferred until CoreState.running / EVENT_HOMEASSISTANT_STARTED
            cb(MagicMock())
            assert len(tasks) == 1
            await tasks[0]

        register.assert_awaited_once_with(camera.hass, camera)

    @pytest.mark.asyncio
    async def test_camera_removal_cancels_go2rtc_registration_and_blocks_stale_token(
        self, mock_coordinator
    ):
        from homeassistant.core import CoreState

        from custom_components.fermax_blue import camera as camera_module
        from custom_components.fermax_blue.const import DOMAIN, WEBRTC_TOKENS

        mock_coordinator.last_photo = None
        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.state = CoreState.running
        camera.hass.data = {DOMAIN: {WEBRTC_TOKENS: {"other_tok": MagicMock()}}}
        callbacks: list = []
        camera.async_on_remove = MagicMock(side_effect=callbacks.append)
        camera.hass.async_run_hass_job = MagicMock(side_effect=lambda job, *args: job.target(*args))
        started = asyncio.Event()
        release = asyncio.Event()

        async def _slow_register(_hass, _cam):
            started.set()
            await release.wait()
            return True

        tasks: list[asyncio.Task] = []
        camera.hass.async_create_task = MagicMock(
            side_effect=lambda coro, **_kw: tasks.append(t := asyncio.create_task(coro)) or t
        )

        # Stale token (not in WEBRTC_TOKENS) is never registered
        with patch.object(
            camera_module, "async_register_go2rtc_stream", new_callable=AsyncMock
        ) as register:
            assert await camera._async_register_in_go2rtc(mock_coordinator.webrtc_token) is False
            register.assert_not_awaited()

        # Pending registration task is cancelled when the entity is removed
        camera.hass.data = {
            DOMAIN: {WEBRTC_TOKENS: {mock_coordinator.webrtc_token: mock_coordinator}}
        }
        with (
            patch(
                "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
                new_callable=AsyncMock,
            ),
            patch.object(camera_module, "async_dispatcher_connect", return_value=MagicMock()),
            patch.object(camera_module, "async_register_go2rtc_stream", side_effect=_slow_register),
        ):
            await camera.async_added_to_hass()
            await started.wait()
            for cb in callbacks:
                cb()
            with pytest.raises(asyncio.CancelledError):
                await tasks[0]

        assert camera._removed is True

    @pytest.mark.asyncio
    async def test_camera_re_registers_when_go2rtc_provider_reloads(self, mock_coordinator):
        from custom_components.fermax_blue import camera as camera_module

        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.data = {}
        tasks: list[asyncio.Task] = []
        camera.hass.async_create_task = MagicMock(
            side_effect=lambda coro, **_kw: tasks.append(t := asyncio.create_task(coro)) or t
        )
        new_provider = MagicMock(domain="go2rtc")

        async def _fake_refresh(_self, *, write_state: bool = True):
            camera._webrtc_provider = new_provider

        with (
            patch(
                "homeassistant.components.camera.Camera.async_refresh_providers",
                autospec=True,
                side_effect=_fake_refresh,
            ),
            patch.object(
                camera_module, "async_register_go2rtc_stream", new_callable=AsyncMock
            ) as register,
        ):
            await camera.async_refresh_providers()
            assert len(tasks) == 1
            await tasks[0]

        register.assert_awaited_once_with(camera.hass, camera)

    @pytest.mark.asyncio
    async def test_camera_retries_same_go2rtc_provider_after_transient_failure(
        self, mock_coordinator
    ):
        """A transient registration failure must retry on the next refresh of the same provider."""
        from custom_components.fermax_blue import camera as camera_module

        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.data = {}
        tasks: list[asyncio.Task] = []
        camera.hass.async_create_task = MagicMock(
            side_effect=lambda coro, **_kw: tasks.append(t := asyncio.create_task(coro)) or t
        )
        provider = MagicMock(domain="go2rtc")
        camera._webrtc_provider = provider
        attempts = 0

        async def _flaky_register(_hass, _cam):
            nonlocal attempts
            attempts += 1
            return attempts >= 2

        with (
            patch(
                "homeassistant.components.camera.Camera.async_refresh_providers",
                new_callable=AsyncMock,
            ),
            patch.object(
                camera_module, "async_register_go2rtc_stream", side_effect=_flaky_register
            ),
        ):
            await camera.async_refresh_providers()
            assert len(tasks) == 1
            assert await tasks[0] is False
            assert camera._go2rtc_registered_target is None
            await asyncio.sleep(0)

            # Same provider refreshes again after recovering -> retries and succeeds
            await camera.async_refresh_providers()
            assert len(tasks) == 2
            assert await tasks[1] is True
            assert camera._go2rtc_registered_target == (provider, mock_coordinator.webrtc_token)
            await asyncio.sleep(0)

            # Now that it succeeded, another refresh for the same provider is a no-op
            await camera.async_refresh_providers()
            assert len(tasks) == 2

        assert attempts == 2

    @pytest.mark.asyncio
    async def test_camera_provider_reload_cancels_inflight_and_registers_new_provider(
        self, mock_coordinator
    ):
        from custom_components.fermax_blue import camera as camera_module

        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.data = {}
        tasks: list[asyncio.Task] = []
        camera.hass.async_create_task = MagicMock(
            side_effect=lambda coro, **_kw: tasks.append(t := asyncio.create_task(coro)) or t
        )

        provider_a = MagicMock(domain="go2rtc")
        provider_b = MagicMock(domain="go2rtc")
        a_started = asyncio.Event()
        release_a = asyncio.Event()
        registered_providers: list[object] = []

        async def _fake_register(_hass, cam):
            prov = cam._webrtc_provider
            if prov is provider_a:
                a_started.set()
                await release_a.wait()
            registered_providers.append(prov)
            return True

        providers = iter([provider_a, provider_b])

        async def _fake_refresh(_self, *, write_state: bool = True):
            camera._webrtc_provider = next(providers)

        with (
            patch(
                "homeassistant.components.camera.Camera.async_refresh_providers",
                autospec=True,
                side_effect=_fake_refresh,
            ),
            patch.object(camera_module, "async_register_go2rtc_stream", side_effect=_fake_register),
        ):
            await camera.async_refresh_providers()
            await a_started.wait()
            # Provider B arrives while provider A's registration is still in-flight
            await camera.async_refresh_providers()
            assert len(tasks) == 2
            with pytest.raises(asyncio.CancelledError):
                await tasks[0]
            assert await tasks[1] is True
            await asyncio.sleep(0)

            # Identical (provider_b, token) must not double-register
            camera._schedule_go2rtc_registration(provider=provider_b)
            assert len(tasks) == 2

        assert registered_providers == [provider_b]
        assert camera._go2rtc_reg_task is None

    @pytest.mark.asyncio
    async def test_camera_overlapping_refresh_providers_removal_and_add_keeps_new_provider(
        self, mock_coordinator
    ):
        """Finding 2: slow A -> None overlapping with A -> B must not lose B."""
        from custom_components.fermax_blue import camera as camera_module

        camera = self._make(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.data = {}
        tasks: list[asyncio.Task] = []
        camera.hass.async_create_task = MagicMock(
            side_effect=lambda coro, **_kw: tasks.append(t := asyncio.create_task(coro)) or t
        )

        provider_a = MagicMock(domain="go2rtc")
        provider_b = MagicMock(domain="go2rtc")
        camera._webrtc_provider = provider_a
        camera._go2rtc_registered_target = (provider_a, mock_coordinator.webrtc_token)

        removal_started = asyncio.Event()
        release_removal = asyncio.Event()
        call_num = 0
        registered_providers: list[object] = []

        async def _fake_refresh(_self, *, write_state: bool = True):
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                removal_started.set()
                await release_removal.wait()
                camera._webrtc_provider = None
            else:
                camera._webrtc_provider = provider_b

        async def _fake_register(_hass, cam):
            registered_providers.append(cam._webrtc_provider)
            return True

        with (
            patch(
                "homeassistant.components.camera.Camera.async_refresh_providers",
                autospec=True,
                side_effect=_fake_refresh,
            ),
            patch.object(camera_module, "async_register_go2rtc_stream", side_effect=_fake_register),
        ):
            refresh_remove = asyncio.create_task(camera.async_refresh_providers())
            await removal_started.wait()
            # Overlapping refresh for new provider B starts while A -> None is still slow
            refresh_add = asyncio.create_task(camera.async_refresh_providers())
            await asyncio.sleep(0)
            release_removal.set()
            await asyncio.gather(refresh_remove, refresh_add)
            assert len(tasks) == 1
            assert await tasks[0] is True

        assert camera._webrtc_provider is provider_b
        assert registered_providers == [provider_b]
        assert camera._go2rtc_registered_target == (provider_b, mock_coordinator.webrtc_token)


class TestSensorAliases:
    """Backward-compatible sensor alias classes still construct the right key."""

    def test_aliases_map_to_expected_unique_ids(self, mock_coordinator):
        from custom_components.fermax_blue.sensor import (
            FermaxDeviceStatusSensor,
            FermaxWifiSignalSensor,
        )

        assert FermaxWifiSignalSensor(mock_coordinator).unique_id == "test_dev_wifi_signal"
        assert FermaxDeviceStatusSensor(mock_coordinator).unique_id == "test_dev_device_status"


class TestCameraWebRtc:
    """The camera advertises a go2rtc stream so HA can play it over WebRTC."""

    def _make_camera(self, mock_coordinator):
        from types import SimpleNamespace

        from custom_components.fermax_blue.camera import FermaxCamera

        mock_coordinator.webrtc_token = "tok123"
        camera = FermaxCamera(mock_coordinator)
        camera.hass = MagicMock()
        camera.hass.config.api = SimpleNamespace(use_ssl=False, port=8123)
        return camera

    def test_stream_feature_advertised(self, mock_coordinator):
        from homeassistant.components.camera import CameraEntityFeature

        camera = self._make_camera(mock_coordinator)
        assert camera.supported_features & CameraEntityFeature.STREAM

    @pytest.mark.asyncio
    async def test_stream_source_points_at_bridge(self, mock_coordinator):
        camera = self._make_camera(mock_coordinator)
        assert (
            await camera.stream_source()
            == "webrtc:ws://127.0.0.1:8123/api/fermax_blue/webrtc/tok123"
        )

    @pytest.mark.asyncio
    async def test_no_hls_stream_is_created(self, mock_coordinator):
        # ffmpeg cannot open the webrtc: source; HLS would retry it for ever (#100)
        camera = self._make_camera(mock_coordinator)
        assert await camera.async_create_stream() is None
        assert camera.stream is None


class TestPlatformConventions:
    """Quality-scale conventions every platform keeps."""

    @pytest.mark.parametrize(
        ("module", "expected"),
        [
            ("binary_sensor", 0),
            ("sensor", 0),
            ("event", 0),
            ("select", 0),
            ("number", 0),
            ("camera", 1),
            ("button", 0),
            ("lock", 1),
            ("switch", 1),
        ],
    )
    def test_parallel_updates(self, module, expected):
        import importlib

        platform = importlib.import_module(f"custom_components.fermax_blue.{module}")
        assert expected == platform.PARALLEL_UPDATES

    def test_settings_and_diagnostics_are_categorised(self, mock_coordinator):
        from homeassistant.const import EntityCategory

        from custom_components.fermax_blue.number import FermaxStreamDurationNumber
        from custom_components.fermax_blue.select import FermaxCallModeSelect
        from custom_components.fermax_blue.sensor import FermaxSensor
        from custom_components.fermax_blue.switch import (
            FermaxDndSwitch,
            FermaxNotificationSwitch,
            FermaxPhotoCallerSwitch,
            FermaxRingPreviewSwitch,
        )

        config = [
            FermaxNotificationSwitch(mock_coordinator),
            FermaxRingPreviewSwitch(mock_coordinator),
            FermaxPhotoCallerSwitch(mock_coordinator),
            FermaxStreamDurationNumber(mock_coordinator),
            FermaxCallModeSelect(mock_coordinator),
        ]
        assert {e.entity_category for e in config} == {EntityCategory.CONFIG}
        assert FermaxDndSwitch(mock_coordinator).entity_category is None
        assert FermaxSensor(mock_coordinator, "wifi_signal").entity_category == (
            EntityCategory.DIAGNOSTIC
        )
        assert FermaxSensor(mock_coordinator, "device_status").entity_category == (
            EntityCategory.DIAGNOSTIC
        )
        assert FermaxSensor(mock_coordinator, "last_call").entity_category is None


_CLOUD_ERRORS = [
    httpx.ConnectError("down"),
    httpx.ReadTimeout("slow"),
    FermaxApiError("html"),
    FermaxAuthError("refused"),
]


class TestFailedActionsReachTheUser:
    """A cloud call that fails says so in the user's language, on every entity."""

    @pytest.mark.parametrize("error", _CLOUD_ERRORS, ids=lambda e: type(e).__name__)
    @pytest.mark.parametrize(
        ("module", "entity_class", "args", "action", "call", "key"),
        [
            ("lock", "FermaxDoorLock", ("G", "Gate"), "async_unlock", "open_door", "open_door"),
            ("button", "FermaxOpenDoorButton", ("G", "Gate"), None, "open_door", "open_door"),
            (
                "button",
                "FermaxCameraPreviewButton",
                (),
                None,
                "start_camera_preview",
                "camera_preview",
            ),
            ("button", "FermaxF1Button", (), None, "press_f1", "f1"),
            ("button", "FermaxVideoSourceButton", (), None, "change_video_source", "video_source"),
            ("button", "FermaxCallGuardButton", (), None, "call_guard", "call_guard"),
            (
                "camera",
                "FermaxCamera",
                (),
                "async_turn_on",
                "start_camera_preview",
                "camera_preview",
            ),
        ],
    )
    async def test_action(
        self, mock_coordinator, module, entity_class, args, action, call, key, error
    ):
        platform = importlib.import_module(f"custom_components.fermax_blue.{module}")
        entity = getattr(platform, entity_class)(mock_coordinator, *args)
        mock_coordinator.has_active_stream = True
        setattr(mock_coordinator, call, AsyncMock(side_effect=error))

        with pytest.raises(HomeAssistantError) as raised:
            await getattr(entity, action or "async_press")()

        assert raised.value.translation_key == f"{key}_failed"

    @pytest.mark.parametrize("error", _CLOUD_ERRORS, ids=lambda e: type(e).__name__)
    @pytest.mark.parametrize(
        ("entity_class", "call", "key"),
        [
            ("FermaxDndSwitch", "set_dnd", "dnd_failed"),
            ("FermaxPhotoCallerSwitch", "set_photo_caller", "photo_caller_failed"),
        ],
    )
    async def test_switch_goes_back(self, mock_coordinator, entity_class, call, key, error):
        platform = importlib.import_module("custom_components.fermax_blue.switch")
        switch = getattr(platform, entity_class)(mock_coordinator)
        mock_coordinator.dnd_enabled = True
        shown = []
        switch.async_write_ha_state = lambda: shown.append(switch.is_on)
        setattr(mock_coordinator, call, AsyncMock(side_effect=error))

        with pytest.raises(HomeAssistantError) as raised:
            await switch.async_turn_off()

        assert raised.value.translation_key == key
        assert shown == [False, True]
