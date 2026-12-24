"""Base entities for the GhostBed integration."""

from collections.abc import Awaitable

from homeassistant.const import CONF_DEVICE_ID
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import GhostBedCoordinator
from .pyghostbed import (
    BedClient,
    BedState,
    GhostBedAuthError,
    GhostBedError,
    Side,
    SideState,
)


class GhostBedEntity(CoordinatorEntity[GhostBedCoordinator]):
    """An entity of a bed."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: GhostBedCoordinator, description: EntityDescription
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}_{description.key}"
        self._attr_device_info = DeviceInfo(
            manufacturer="GhostBed",
            model="Climate Pro",
            name=coordinator.config_entry.title,
            sw_version=coordinator.data.firmware_version,
        )
        if coordinator.address == coordinator.config_entry.data.get(CONF_DEVICE_ID):
            # The cloud did not know the bed's Bluetooth address.
            self._attr_device_info["identifiers"] = {(DOMAIN, coordinator.address)}
        else:
            self._attr_device_info["connections"] = {
                (CONNECTION_BLUETOOTH, coordinator.address)
            }

    @property
    def _bed(self) -> BedState:
        return self.coordinator.data

    @property
    def _client(self) -> BedClient:
        # Entities are only added once there is a client.
        assert self.coordinator.client
        return self.coordinator.client

    async def _send(self, command: Awaitable[None]) -> None:
        """Wait for a command to be sent, translating any failure."""
        try:
            await command
        except GhostBedAuthError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="signed_out"
            ) from err
        except GhostBedError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err


class GhostBedSideEntity(GhostBedEntity):
    """An entity of one side of a bed."""

    def __init__(
        self,
        coordinator: GhostBedCoordinator,
        description: EntityDescription,
        side: Side,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, description)
        self._side = side
        key = f"{side.name.lower()}_{description.key}"
        self._attr_unique_id = f"{coordinator.address}_{key}"
        # The side is part of the name, so each side has its own translation.
        self._attr_translation_key = (
            key if len(coordinator.sides) > 1 else description.key
        )

    @property
    def _state(self) -> SideState:
        return self._bed.side(self._side)
