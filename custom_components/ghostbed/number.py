"""Number platform for the GhostBed integration."""

from typing import override

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedSideEntity
from .pyghostbed import commands

PARALLEL_UPDATES = 1

_TIMER = NumberEntityDescription(
    key="timer",
    device_class=NumberDeviceClass.DURATION,
    mode=NumberMode.BOX,
    native_min_value=0,
    native_max_value=12 * 60,  # The longest the official app offers.
    native_step=1,
    native_unit_of_measurement=UnitOfTime.MINUTES,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the timers."""
    coordinator = entry.runtime_data
    async_add_entities(
        GhostBedTimer(coordinator, _TIMER, side) for side in coordinator.sides
    )


class GhostBedTimer(GhostBedSideEntity, NumberEntity):
    """Minutes until a side turns off. Zero means no timer."""

    @property
    @override
    def native_value(self) -> int | None:
        """Return the minutes remaining."""
        return self._state.timer_remaining

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Start or cancel the timer."""
        await self._send(
            self._client.send(commands.set_timer(self._side, round(value)))
        )
