"""Climate platform for the GhostBed integration."""

from typing import Any, override

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    PRESET_BOOST,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry, GhostBedCoordinator
from .entity import GhostBedSideEntity
from .pyghostbed import BOOST_MINUTES, Action, Side, TemperatureUnit, commands

PARALLEL_UPDATES = 1

_ACTIONS = {
    Action.OFF: HVACAction.OFF,
    Action.COOLING: HVACAction.COOLING,
    Action.HEATING: HVACAction.HEATING,
    Action.HOLDING: HVACAction.IDLE,
}
_DESCRIPTION = ClimateEntityDescription(key="climate")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the climate entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        GhostBedClimate(coordinator, _DESCRIPTION, side) for side in coordinator.sides
    )


class GhostBedClimate(GhostBedSideEntity, ClimateEntity):
    """Temperature control of one side."""

    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
    _attr_preset_modes = [PRESET_NONE, PRESET_BOOST]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_target_temperature_step = 1

    def __init__(
        self,
        coordinator: GhostBedCoordinator,
        description: ClimateEntityDescription,
        side: Side,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, description, side)
        if len(coordinator.sides) > 1:
            self._attr_name = None  # Named after the side.

    @property
    def _unit(self) -> TemperatureUnit:
        # Celsius is zero, so this cannot be shortened with "or".
        unit = self._bed.unit
        return TemperatureUnit.FAHRENHEIT if unit is None else unit

    @property
    def native_temperature_unit(self) -> str:
        """Return the unit the bed uses."""
        if self._unit is TemperatureUnit.CELSIUS:
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    @property
    @override
    def min_temp(self) -> float:
        """Return the lowest target temperature."""
        return self._unit.min_temperature

    @property
    @override
    def max_temp(self) -> float:
        """Return the highest target temperature."""
        return self._unit.max_temperature

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        return self._state.current_temperature

    @property
    def native_target_temperature(self) -> float | None:
        """Return the target temperature."""
        return self._state.target_temperature

    # Home Assistant 2026.10 uses these names instead.
    if not hasattr(ClimateEntity, "native_temperature_unit"):
        temperature_unit = native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    @property
    @override
    def hvac_mode(self) -> HVACMode | None:
        """Return whether the side is on."""
        if self._state.power is None:
            return None
        return HVACMode.HEAT_COOL if self._state.power else HVACMode.OFF

    @property
    @override
    def hvac_action(self) -> HVACAction | None:
        """Return what the side is doing."""
        action = self._state.action
        return None if action is None else _ACTIONS[action]

    @property
    @override
    def preset_mode(self) -> str:
        """Return whether boost is on."""
        return PRESET_NONE if self._state.boost_remaining is None else PRESET_BOOST

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Turn the side on or off."""
        power = hvac_mode is not HVACMode.OFF
        if self._side is Side.LEFT:
            command = commands.set_power(left=power)
        else:
            command = commands.set_power(right=power)
        await self._send(self._client.send(command))

    @override
    async def async_turn_on(self) -> None:
        """Turn the side on."""
        await self.async_set_hvac_mode(HVACMode.HEAT_COOL)

    @override
    async def async_turn_off(self) -> None:
        """Turn the side off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature, and the mode if one is given."""
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(hvac_mode)
        temperature = round(kwargs[ATTR_TEMPERATURE])
        await self._send(self._client.set_temperature(self._side, temperature))

    @override
    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Turn boost on or off."""
        minutes = BOOST_MINUTES if preset_mode == PRESET_BOOST else 0
        await self._send(self._client.set_boost(self._side, minutes))
