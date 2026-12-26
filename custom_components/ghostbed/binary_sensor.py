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
from .entity import GhostBedEntity

PARALLEL_UPDATES = 0

_WATER_LOW = BinarySensorEntityDescription(
    key="water_low",
    translation_key="water_low",
    device_class=BinarySensorDeviceClass.PROBLEM,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensor."""
    async_add_entities([GhostBedWaterSensor(entry.runtime_data, _WATER_LOW)])


class GhostBedWaterSensor(GhostBedEntity, BinarySensorEntity):
    """Whether the bed needs more water."""

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the water is low."""
        return self.coordinator.water_low
