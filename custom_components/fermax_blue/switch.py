"""Switch platform for Fermax Blue."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .coordinator import FermaxBlueConfigEntry, FermaxBlueCoordinator
from .entity import FermaxBlueEntity, action_errors

_LOGGER = logging.getLogger(__name__)

# Actions go to the Fermax cloud one at a time
PARALLEL_UPDATES = 1

# How long turning notifications on waits for the push connection before
# writing its state; a slower connection is picked up by the watchdog tick.
NOTIFICATION_START_TIMEOUT = 15


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FermaxBlueConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Fermax Blue switches."""
    coordinators = entry.runtime_data
    entities: list[SwitchEntity] = []

    for coordinator in coordinators:
        # Both act on the push token: set up without Firebase credentials there is none
        if coordinator.notification_listener:
            entities.append(FermaxNotificationSwitch(coordinator))
            entities.append(FermaxDndSwitch(coordinator))
        entities.append(FermaxPhotoCallerSwitch(coordinator))
        entities.append(FermaxRingPreviewSwitch(coordinator))
        entities.append(FermaxRingPhotoSwitch(coordinator))

    async_add_entities(entities)


class FermaxNotificationSwitch(FermaxBlueEntity, SwitchEntity):
    """Switch to enable/disable doorbell notifications."""

    _attr_translation_key = "notifications"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_notifications"
        self._is_on = True

    @property
    def is_on(self) -> bool:
        """Return True if notifications are enabled."""
        if self.coordinator.notification_listener:
            return self.coordinator.notification_listener.is_started
        return self._is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable notifications."""
        if self.coordinator.notification_listener:
            if not await self.coordinator.start_notifications():
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="push_registration_failed"
                )
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(NOTIFICATION_START_TIMEOUT):
                    await self.coordinator.notification_listener.wait_started()
            self._is_on = True
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable notifications."""
        if self.coordinator.notification_listener:
            await self.coordinator.notification_listener.stop()
            self._is_on = False
            self.async_write_ha_state()


class FermaxRingPreviewSwitch(FermaxBlueEntity, SwitchEntity, RestoreEntity):
    """Switch for the receive-only live preview on doorbell ring.

    Per-device, purely local (no Fermax API involved), and restored across
    restarts. When on, a ring starts a receive-only stream so the camera
    shows the current visitor; the call is never answered.
    """

    _attr_translation_key = "ring_preview"
    _attr_entity_category = EntityCategory.CONFIG
    # Coordinator attribute this switch drives; also the unique id suffix
    _setting = "ring_preview"

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_{self._setting}"

    async def async_added_to_hass(self) -> None:
        """Restore the previous setting when added to hass."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            setattr(self.coordinator, self._setting, last_state.state == STATE_ON)

    @property
    def is_on(self) -> bool:
        """Return True if the setting is enabled."""
        return bool(getattr(self.coordinator, self._setting))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the setting."""
        setattr(self.coordinator, self._setting, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the setting."""
        setattr(self.coordinator, self._setting, False)
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Always available — a local setting, not device state."""
        return True


class FermaxRingPhotoSwitch(FermaxRingPreviewSwitch):
    """Switch for the photo on doorbell ring.

    Like the ring preview, but the session leaves the call as soon as it has
    one picture of the visitor. With both on, the live preview wins.
    """

    _attr_translation_key = "ring_photo"
    _setting = "ring_photo"


class FermaxDndSwitch(FermaxBlueEntity, SwitchEntity):
    """Switch for Do Not Disturb mode."""

    _attr_translation_key = "dnd"

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_dnd"
        self._optimistic_state: bool | None = None

    @property
    def is_on(self) -> bool | None:
        """Return True if DND is enabled."""
        if self._optimistic_state is not None:
            return self._optimistic_state
        return self.coordinator.dnd_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Do Not Disturb."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Do Not Disturb."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        """Show the new state while the cloud call runs, then the real one."""
        self._optimistic_state = enabled
        self.async_write_ha_state()
        try:
            with action_errors("dnd_failed"):
                await self.coordinator.set_dnd(enabled)
        finally:
            self._optimistic_state = None
            self.async_write_ha_state()


class FermaxPhotoCallerSwitch(FermaxBlueEntity, SwitchEntity):
    """Switch to enable/disable photo caller."""

    _attr_translation_key = "photo_caller"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{self._device_id}_photo_caller"
        self._optimistic_state: bool | None = None

    @property
    def is_on(self) -> bool | None:
        """Return True if photo caller is enabled."""
        if self._optimistic_state is not None:
            return self._optimistic_state
        if self.coordinator.device_info:
            return self.coordinator.device_info.photocaller
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable photo caller."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable photo caller."""
        await self._async_set(False)

    async def _async_set(self, enabled: bool) -> None:
        """Show the new state while the cloud call runs, then the real one."""
        self._optimistic_state = enabled
        self.async_write_ha_state()
        try:
            with action_errors("photo_caller_failed"):
                await self.coordinator.set_photo_caller(enabled)
        finally:
            self._optimistic_state = None
            self.async_write_ha_state()
