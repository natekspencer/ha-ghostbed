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
from homeassistant.helpers.typing import StateType

from .const import ConnectionType
from .coordinator import GhostBedConfigEntry
from .entity import GhostBedEntity, GhostBedSideEntity
from .pyghostbed import BedState, ErrorCode, SideState, TemperatureUnit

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


@dataclass(frozen=True, kw_only=True)
class GhostBedSensorDescription(SensorEntityDescription):
    """Describes a sensor of the whole bed."""

    value_fn: Callable[[BedState], StateType]


BED_SENSORS = (
    GhostBedSensorDescription(
        key="ambient_temperature",
        translation_key="ambient_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,  # The bed only reports whole degrees.
        # Without a unit, the temperature could be read as the wrong one.
        value_fn=lambda bed: None if bed.unit is None else bed.ambient_temperature,
    ),
    GhostBedSensorDescription(
        key="error",
        translation_key="error",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=[error.name.lower() for error in ErrorCode],
        # None if it is not a known error.
        value_fn=lambda bed: (
            bed.error.name.lower() if isinstance(bed.error, ErrorCode) else None
        ),
    ),
)
_DISCONNECTED = "disconnected"
_CONNECTION = SensorEntityDescription(
    key="connection_type",
    translation_key="connection_type",
    device_class=SensorDeviceClass.ENUM,
    entity_category=EntityCategory.DIAGNOSTIC,
    options=[*ConnectionType, _DISCONNECTED],
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GhostBedConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities((GhostBedConnectionSensor(coordinator, _CONNECTION),))
    async_add_entities(
        GhostBedSensor(coordinator, description) for description in BED_SENSORS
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


class GhostBedSensor(GhostBedEntity, SensorEntity):
    """A sensor of the whole bed."""

    entity_description: GhostBedSensorDescription

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit, which for temperatures is the one the bed uses."""
        if self.device_class is not SensorDeviceClass.TEMPERATURE:
            return super().native_unit_of_measurement
        if self._bed.unit is TemperatureUnit.CELSIUS:
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    @property
    @override
    def native_value(self) -> StateType:
        """Return the value."""
        return self.entity_description.value_fn(self._bed)


class GhostBedConnectionSensor(GhostBedEntity, SensorEntity):
    """The connection in use."""

    @property
    @override
    def available(self) -> bool:
        """Return True, as being disconnected is a value."""
        return True

    @property
    @override
    def native_value(self) -> str:
        """Return the connection."""
        return self.coordinator.connection or _DISCONNECTED
