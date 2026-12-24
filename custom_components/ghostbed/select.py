"""Select platform for the GhostBed integration."""

from typing import override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ConnectionPreference
from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity, GhostBedSideEntity
from .pyghostbed import ClimateResponse

PARALLEL_UPDATES = 1

_CLIMATE_RESPONSE = SelectEntityDescription(
    key="climate_response",
    entity_category=EntityCategory.CONFIG,
    options=["gentle", "standard", "responsive"],
)
_CONNECTION = SelectEntityDescription(
    key="connection_preference",
    translation_key="connection_preference",
    entity_category=EntityCategory.CONFIG,
    options=list(ConnectionPreference),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the selects."""
    coordinator = entry.runtime_data
    async_add_entities(
        GhostBedResponseSelect(coordinator, _CLIMATE_RESPONSE, side)
        for side in coordinator.sides
    )
    if coordinator.has_both:
        async_add_entities((GhostBedConnectionSelect(coordinator, _CONNECTION),))


class GhostBedResponseSelect(GhostBedSideEntity, SelectEntity):
    """How quickly a side reaches its target temperature."""

    @property
    @override
    def current_option(self) -> str | None:
        """Return the climate response, or None if it is not a known one."""
        response = self._state.climate_response
        return response.name.lower() if isinstance(response, ClimateResponse) else None

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the climate response."""
        await self._send(
            self._client.set_climate_response(
                self._side, ClimateResponse[option.upper()]
            )
        )


class GhostBedConnectionSelect(GhostBedEntity, SelectEntity):
    """Which connections to use."""

    @property
    @override
    def available(self) -> bool:
        """Return True, as this may be what gets the bed connected."""
        return True

    @property
    @override
    def current_option(self) -> str:
        """Return the preference."""
        return self.coordinator.preference

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the preference. Changing the connection happens afterwards."""
        self.coordinator.async_set_preference(ConnectionPreference(option))
