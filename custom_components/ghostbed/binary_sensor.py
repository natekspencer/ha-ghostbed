"""Binary sensor platform for the GhostBed integration."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity, GhostBedSideEntity

PARALLEL_UPDATES = 0

_WATER_LOW = BinarySensorEntityDescription(
    key="water_low",
    translation_key="water_low",
    device_class=BinarySensorDeviceClass.PROBLEM,
)

_IN_BED = BinarySensorEntityDescription(
    key="in_bed", device_class=BinarySensorDeviceClass.OCCUPANCY
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities([GhostBedWaterSensor(coordinator, _WATER_LOW)])
    async_add_entities(
        GhostBedInBedSensor(coordinator, _IN_BED, side) for side in coordinator.sides
    )


class GhostBedWaterSensor(GhostBedEntity, BinarySensorEntity):
    """Whether the bed needs more water."""

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the water is low."""
        return self.coordinator.water_low


class GhostBedInBedSensor(GhostBedSideEntity, BinarySensorEntity):
    """Whether somebody is in bed on one side."""

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the bed measures a heart or breathing rate."""
        return self._state.in_bed
