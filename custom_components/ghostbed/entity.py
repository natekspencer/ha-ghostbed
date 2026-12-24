"""Base entities for the GhostBed integration."""

from collections.abc import Awaitable
from typing import Any, override

from homeassistant.const import CONF_DEVICE_ID
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import (
    CONNECTION_BLUETOOTH,
    ChildDeviceInfo,
    DeviceInfo,
)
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
from .sleep import GhostBedSleepCoordinator


def bed_device_fields(coordinator: GhostBedCoordinator) -> dict[str, Any]:
    """Return what describes the bed as a device.

    This is not a DeviceInfo, as that cannot be unpacked from Home Assistant 2026.12.
    """
    # The cloud may not know a bed's Bluetooth address, and has an ID instead.
    address = coordinator.address
    has_id = address == coordinator.config_entry.data.get(CONF_DEVICE_ID)
    return {
        "identifiers": {(DOMAIN, address)} if has_id else set(),
        "connections": set() if has_id else {(CONNECTION_BLUETOOTH, address)},
        "manufacturer": "GhostBed",
        "model": "Climate Pro",
        "name": coordinator.config_entry.title,
        "sw_version": coordinator.data.firmware_version,
    }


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
            **bed_device_fields(coordinator)  # type: ignore[typeddict-item]
        )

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
    """An entity of one side of a bed, which is a device of its own.

    Beds with a single zone have no sides, so there it belongs to the bed.
    """

    def __init__(
        self,
        coordinator: GhostBedCoordinator,
        description: EntityDescription,
        side: Side,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, description)
        self._side = side
        side_id = f"{coordinator.address}_{side.name.lower()}"
        self._attr_unique_id = f"{side_id}_{description.key}"
        self._attr_translation_key = description.key
        if len(coordinator.sides) > 1:
            self._attr_device_info = ChildDeviceInfo(
                identifiers={(DOMAIN, side_id)},
                parent_device_id=coordinator.device_id,
                translation_key=f"{side.name.lower()}_side",
            )

    @property
    def _state(self) -> SideState:
        return self._bed.side(self._side)


class GhostBedSleepEntity(GhostBedSideEntity):
    """An entity of one side with something about sleep, from the cloud."""

    def __init__(
        self,
        coordinator: GhostBedCoordinator,
        sleep: GhostBedSleepCoordinator,
        description: EntityDescription,
        side: Side,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, description, side)
        self._sleep = sleep

    @override
    async def async_added_to_hass(self) -> None:
        """Also listen for new reports."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._sleep.async_add_listener(self._handle_coordinator_update)
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether there were reports, which stay true without a connection."""
        # This is None until the first ones arrive.
        return bool(self._sleep.data)
