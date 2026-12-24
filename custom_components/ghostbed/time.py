"""Time platform for the GhostBed integration."""

from datetime import time
from typing import override

from homeassistant.components.time import TimeEntity, TimeEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity

PARALLEL_UPDATES = 1

_DAILY_HYGIENE_START = TimeEntityDescription(
    key="daily_hygiene_start",
    translation_key="daily_hygiene_start",
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the time entity."""
    async_add_entities([GhostBedHygieneTime(entry.runtime_data, _DAILY_HYGIENE_START)])


class GhostBedHygieneTime(GhostBedEntity, TimeEntity):
    """When the daily hygiene cycle starts."""

    @property
    @override
    def native_value(self) -> time | None:
        """Return the start time."""
        return self._bed.daily_hygiene_start

    @override
    async def async_set_value(self, value: time) -> None:
        """Set the start time."""
        await self._send(self._client.set_daily_hygiene(start=value))
