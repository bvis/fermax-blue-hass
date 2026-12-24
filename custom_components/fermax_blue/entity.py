"""Base entity for Fermax Blue integration."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import API_ERRORS
from .const import DOMAIN, MANUFACTURER
from .coordinator import FermaxBlueCoordinator


@contextmanager
def action_errors(translation_key: str, **placeholders: str) -> Iterator[None]:
    """Tell the user an action failed when its call to the cloud does."""
    try:
        yield
    except API_ERRORS as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders=placeholders,
        ) from err


class FermaxBlueEntity(CoordinatorEntity[FermaxBlueCoordinator]):
    """Base entity for Fermax Blue devices."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FermaxBlueCoordinator) -> None:
        super().__init__(coordinator)
        self._device_id = coordinator.pairing.device_id

    @property
    def available(self) -> bool:
        """Available while the cloud answers and the intercom can be used."""
        return (
            super().available
            and bool(self.coordinator.data)
            and (
                self.coordinator.data.get("connection_state") == "Connected"
                # Activated NOWIFI monitors can work despite this cloud state.
                or (
                    self.coordinator.data.get("connection_state") == "DISCONNECTED"
                    and self.coordinator.data.get("subtype") == "NOWIFI"
                    and self.coordinator.data.get("status") == "ACTIVATED"
                )
            )
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        info = self.coordinator.device_info
        model = f"{info.device_type} {info.subtype}" if info else "Unknown"

        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=f"Fermax {self.coordinator.pairing.tag}",
            manufacturer=MANUFACTURER,
            model=model,
            sw_version=None,
        )
