"""Switch platform for the GhostBed integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity, GhostBedSideEntity
from .pyghostbed import BedState, GhostBedClient, commands

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class GhostBedSwitchDescription(SwitchEntityDescription):
    """Describes a switch of a bed."""

    is_on_fn: Callable[[BedState], bool | None]
    set_fn: Callable[[GhostBedClient, bool], Awaitable[None]]


SWITCHES = (
    GhostBedSwitchDescription(
        key="daily_hygiene",
        translation_key="daily_hygiene",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda bed: bed.daily_hygiene_enabled,
        set_fn=lambda client, on: client.set_daily_hygiene(enabled=on),
    ),
    GhostBedSwitchDescription(
        key="hygiene_cycle",
        translation_key="hygiene_cycle",
        # This makes the mattress hot for hours, so it takes a deliberate step
        # to have it where a voice assistant or a stray tap could start it.
        entity_registry_enabled_default=False,
        is_on_fn=lambda bed: bed.left.hygiene_running or bed.right.hygiene_running,
        set_fn=lambda client, on: client.send(*commands.set_hygiene_cycle(on)),
    ),
    GhostBedSwitchDescription(
        key="sounds",
        translation_key="sounds",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda bed: None if bed.muted is None else not bed.muted,
        set_fn=lambda client, on: client.send(commands.set_muted(not on)),
    ),
)
_SCHEDULE = SwitchEntityDescription(
    key="schedule", entity_category=EntityCategory.CONFIG
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""
    coordinator = entry.runtime_data
    async_add_entities(
        GhostBedSwitch(coordinator, description) for description in SWITCHES
    )
    async_add_entities(
        GhostBedScheduleSwitch(coordinator, _SCHEDULE, side)
        for side in coordinator.sides
    )


class GhostBedSwitch(GhostBedEntity, SwitchEntity):
    """A switch of a bed."""

    entity_description: GhostBedSwitchDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the switch is on."""
        return self.entity_description.is_on_fn(self._bed)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        await self._send(self.entity_description.set_fn(self._client, True))

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        await self._send(self.entity_description.set_fn(self._client, False))


class GhostBedScheduleSwitch(GhostBedSideEntity, SwitchEntity):
    """Whether a side follows its schedule, which is set in the official app."""

    @property
    @override
    def available(self) -> bool:
        """Return whether there is a schedule to turn on or off."""
        return super().available and self._state.schedule is not None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the schedule is on."""
        schedule = self._state.schedule
        return None if schedule is None else schedule.enabled

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the schedule on."""
        await self._set_enabled(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the schedule off."""
        await self._set_enabled(False)

    async def _set_enabled(self, enabled: bool) -> None:
        # Actions are not sent to unavailable entities.
        assert self._state.schedule
        schedule = replace(self._state.schedule, enabled=enabled)
        await self._send(self._client.set_schedule(self._side, schedule))
