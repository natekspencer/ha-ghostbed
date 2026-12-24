"""Time platform for the GhostBed integration."""

from datetime import time
from typing import override

from homeassistant.components.time import TimeEntity, TimeEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity, GhostBedSleepEntity

PARALLEL_UPDATES = 1

_DAILY_HYGIENE_START = TimeEntityDescription(
    key="daily_hygiene_start",
    translation_key="daily_hygiene_start",
    entity_category=EntityCategory.CONFIG,
)
_SLEEP_WINDOW_START = TimeEntityDescription(
    key="sleep_window_start",
    translation_key="sleep_window_start",
    entity_category=EntityCategory.CONFIG,
)
_SLEEP_WINDOW_END = TimeEntityDescription(
    key="sleep_window_end",
    translation_key="sleep_window_end",
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the time entities."""
    coordinator = entry.runtime_data
    async_add_entities([GhostBedHygieneTime(coordinator, _DAILY_HYGIENE_START)])
    if sleep := coordinator.sleep:
        async_add_entities(
            entity(coordinator, sleep, description, side)
            for side in coordinator.sides
            for entity, description in (
                (GhostBedSleepWindowStart, _SLEEP_WINDOW_START),
                (GhostBedSleepWindowEnd, _SLEEP_WINDOW_END),
            )
        )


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


class GhostBedSleepWindowStart(GhostBedSleepEntity, TimeEntity):
    """When the part of the day that a side's sleep reports cover starts."""

    @property
    @override
    def native_value(self) -> time:
        """Return the time."""
        return self._sleep.data.windows[self._side].start

    @override
    async def async_set_value(self, value: time) -> None:
        """Set the time."""
        await self._send(self._sleep.async_set_window(self._side, start=value))


class GhostBedSleepWindowEnd(GhostBedSleepEntity, TimeEntity):
    """When the part of the day that a side's sleep reports cover ends."""

    @property
    @override
    def native_value(self) -> time:
        """Return the time."""
        return self._sleep.data.windows[self._side].end

    @override
    async def async_set_value(self, value: time) -> None:
        """Set the time."""
        await self._send(self._sleep.async_set_window(self._side, end=value))
