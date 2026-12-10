"""Event platform for Fermax Blue."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    SIGNAL_CALL_STATUS,
    SIGNAL_CAMERA_ON,
    SIGNAL_DOOR_OPENED,
    SIGNAL_DOORBELL_RING,
)
from .coordinator import FermaxBlueConfigEntry, FermaxBlueCoordinator
from .entity import FermaxBlueEntity

# Coordinator-driven or local: no per-entity update calls
PARALLEL_UPDATES = 0


class FermaxBlueEventEntity(FermaxBlueEntity, EventEntity):
    """Base for Fermax event entities, decoupled from device connectivity.

    Unlike command/state entities, events are momentary historical markers. If
    availability tracked ``connection_state`` (as the base entity does), a
    transient intercom disconnect — or the brief window during an HA restart —
    would flap the entity to ``unavailable`` and back. On recovery the
    EventEntity restores its last event (e.g. ``ring``) and HA fires state
    triggers, producing a phantom doorbell ring with no FCM message involved.
    Staying available avoids that flap; a real event still fires via
    ``_trigger_event``.
    """

    @property
    def available(self) -> bool:
        """Event entities remain available regardless of connection state."""
        return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FermaxBlueConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Fermax Blue event entities."""
    coordinators = entry.runtime_data
    entities: list[EventEntity] = []

    for coordinator in coordinators:
        entities.append(FermaxDoorbellEvent(coordinator))
        entities.append(FermaxDoorOpenedEvent(coordinator))
        entities.append(FermaxCameraOnEvent(coordinator))
        entities.append(FermaxCallStatusEvent(coordinator))

    async_add_entities(entities)


class FermaxDoorbellEvent(FermaxBlueEventEntity):
    """Event entity for doorbell rings."""

    _attr_translation_key = "doorbell"
    _attr_event_types = ["ring"]

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_doorbell_event"

    async def async_added_to_hass(self) -> None:
        """Register callbacks when added to hass."""
        await super().async_added_to_hass()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_DOORBELL_RING.format(self._device_id), self._handle_event
            )
        )

    @callback
    def _handle_event(self, door: str | None = None, room_id: str | None = None) -> None:
        attrs = {k: v for k, v in (("door", door), ("room_id", room_id)) if v}
        if attrs:
            self._trigger_event("ring", attrs)
        else:
            self._trigger_event("ring")
        self.async_write_ha_state()


class FermaxDoorOpenedEvent(FermaxBlueEventEntity):
    """Event entity for door openings."""

    _attr_translation_key = "door_opened"
    _attr_event_types = ["door_opened"]

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_door_opened_event"

    async def async_added_to_hass(self) -> None:
        """Register callbacks when added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_DOOR_OPENED.format(self._device_id),
                self._handle_event,
            )
        )

    @callback
    def _handle_event(self) -> None:
        self._trigger_event("door_opened")
        self.async_write_ha_state()


class FermaxCameraOnEvent(FermaxBlueEventEntity):
    """Event entity for camera preview activations."""

    _attr_translation_key = "camera_on"
    _attr_event_types = ["camera_on"]

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_camera_on_event"

    async def async_added_to_hass(self) -> None:
        """Register callbacks when added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CAMERA_ON.format(self._device_id),
                self._handle_event,
            )
        )

    @callback
    def _handle_event(self) -> None:
        self._trigger_event("camera_on")
        self.async_write_ha_state()


class FermaxCallStatusEvent(FermaxBlueEventEntity):
    """Event entity for calls answered or ended on the monitor or the app (#197).

    Its own entity, so automations triggered by any doorbell event change keep
    firing only on rings.
    """

    _attr_translation_key = "call"
    _attr_event_types = ["call_attended", "call_ended"]

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_call_event"

    async def async_added_to_hass(self) -> None:
        """Register callbacks when added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CALL_STATUS.format(self._device_id),
                self._handle_event,
            )
        )

    @callback
    def _handle_event(self, event_type: str, room_id: str | None, reason: str | None) -> None:
        attrs = {"room_id": room_id, "reason": reason}
        self._trigger_event(event_type, {k: v for k, v in attrs.items() if v} or None)
        self.async_write_ha_state()
