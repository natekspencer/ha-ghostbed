"""Sensor platform for the GhostBed integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity, GhostBedSideEntity
from .pyghostbed import ErrorCode, SideState, TemperatureUnit

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class GhostBedSideSensorDescription(SensorEntityDescription):
    """Describes a sensor of one side."""

    value_fn: Callable[[SideState], int | None]


SIDE_SENSORS = (
    GhostBedSideSensorDescription(
        key="heart_rate",
        native_unit_of_measurement="bpm",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda side: side.heart_rate,
    ),
    GhostBedSideSensorDescription(
        key="breathing_rate",
        native_unit_of_measurement="brpm",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda side: side.breathing_rate,
    ),
    GhostBedSideSensorDescription(
        key="boost_remaining",
        device_class=SensorDeviceClass.DURATION,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=lambda side: side.boost_remaining or 0,
    ),
)
_AMBIENT_TEMPERATURE = SensorEntityDescription(
    key="ambient_temperature",
    translation_key="ambient_temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=0,  # The bed only reports whole degrees.
)
_ERROR = SensorEntityDescription(
    key="error",
    translation_key="error",
    device_class=SensorDeviceClass.ENUM,
    entity_category=EntityCategory.DIAGNOSTIC,
    options=[error.name.lower() for error in ErrorCode],
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        (
            GhostBedAmbientSensor(coordinator, _AMBIENT_TEMPERATURE),
            GhostBedErrorSensor(coordinator, _ERROR),
        )
    )
    async_add_entities(
        GhostBedSideSensor(coordinator, description, side)
        for side in coordinator.sides
        for description in SIDE_SENSORS
    )


class GhostBedSideSensor(GhostBedSideEntity, SensorEntity):
    """A sensor of one side."""

    entity_description: GhostBedSideSensorDescription

    @property
    @override
    def native_value(self) -> int | None:
        """Return the value."""
        return self.entity_description.value_fn(self._state)


class GhostBedAmbientSensor(GhostBedEntity, SensorEntity):
    """The ambient temperature."""

    @property
    @override
    def native_unit_of_measurement(self) -> str:
        """Return the unit the bed uses."""
        if self._bed.unit is TemperatureUnit.CELSIUS:
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    @property
    @override
    def native_value(self) -> int | None:
        """Return the temperature, once its unit is known."""
        return None if self._bed.unit is None else self._bed.ambient_temperature


class GhostBedErrorSensor(GhostBedEntity, SensorEntity):
    """The error the bed is reporting."""

    @property
    @override
    def native_value(self) -> str | None:
        """Return the error, or None if it is not a known one."""
        error = self._bed.error
        return error.name.lower() if isinstance(error, ErrorCode) else None
