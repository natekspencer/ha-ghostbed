"""Select platform for the GhostBed integration."""

from typing import override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedSideEntity
from .pyghostbed import ClimateResponse

PARALLEL_UPDATES = 1

_CLIMATE_RESPONSE = SelectEntityDescription(
    key="climate_response",
    entity_category=EntityCategory.CONFIG,
    options=["gentle", "standard", "responsive"],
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
