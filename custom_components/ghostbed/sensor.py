"""Sensor platform for the GhostBed integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import ConnectionType
from .coordinator import GhostBedConfigEntry, GhostBedCoordinator
from .entity import GhostBedEntity, GhostBedSideEntity
from .pyghostbed import BedState, ErrorCode, Side, SideState, TemperatureUnit
from .pyghostbed.sleep import SleepReport
from .sleep import GhostBedSleepCoordinator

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
class GhostBedSleepSensorDescription(SensorEntityDescription):
    """Describes a sensor of how somebody slept on one side."""

    value_fn: Callable[[SleepReport], int | datetime | None]


def _measurement(
    key: str, value_fn: Callable[[SleepReport], int | None], unit: str | None = None
) -> GhostBedSleepSensorDescription:
    return GhostBedSleepSensorDescription(
        key=key,
        native_unit_of_measurement=unit,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=value_fn,
    )


def _duration(
    key: str,
    value_fn: Callable[[SleepReport], int | None],
    shown_in: UnitOfTime = UnitOfTime.MINUTES,
) -> GhostBedSleepSensorDescription:
    return GhostBedSleepSensorDescription(
        key=key,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1 if shown_in is UnitOfTime.HOURS else 0,
        suggested_unit_of_measurement=shown_in,
        value_fn=value_fn,
    )


def _local(time: datetime | None) -> datetime | None:
    # The bed's clock is set from Home Assistant's time zone.
    return time and time.replace(tzinfo=dt_util.get_default_time_zone())


SLEEP_SENSORS = (
    _measurement("sleep_score", lambda sleep: sleep.score),
    _measurement("sleep_age", lambda sleep: sleep.sleep_age, UnitOfTime.YEARS),
    _measurement("sleep_efficiency", lambda sleep: sleep.efficiency, PERCENTAGE),
    _measurement("deep_sleep", lambda sleep: sleep.deep, PERCENTAGE),
    _measurement("light_sleep", lambda sleep: sleep.light, PERCENTAGE),
    _measurement("rem_sleep", lambda sleep: sleep.rem, PERCENTAGE),
    _measurement("wake_ups", lambda sleep: sleep.wake_ups),
    _measurement("average_heart_rate", lambda sleep: sleep.heart_rate, "bpm"),
    _measurement("average_breathing_rate", lambda sleep: sleep.breathing_rate, "brpm"),
    _duration("time_asleep", lambda sleep: sleep.time_asleep, UnitOfTime.HOURS),
    _duration("time_in_bed", lambda sleep: sleep.time_in_bed, UnitOfTime.HOURS),
    _duration("time_awake", lambda sleep: sleep.time_awake),
    _duration("time_to_fall_asleep", lambda sleep: sleep.time_to_fall_asleep),
    GhostBedSleepSensorDescription(
        key="bedtime",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda sleep: _local(sleep.bedtime),
    ),
    GhostBedSleepSensorDescription(
        key="wake_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda sleep: _local(sleep.wake_time),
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
    if sleep := coordinator.sleep:
        async_add_entities(
            GhostBedSleepSensor(coordinator, sleep, description, side)
            for side in coordinator.sides
            for description in SLEEP_SENSORS
        )


class GhostBedSideSensor(GhostBedSideEntity, SensorEntity):
    """A sensor of one side."""

    entity_description: GhostBedSideSensorDescription

    @property
    @override
    def native_value(self) -> int | None:
        """Return the value."""
        return self.entity_description.value_fn(self._state)


class GhostBedSleepSensor(GhostBedSideEntity, SensorEntity):
    """How somebody slept on one side last night."""

    entity_description: GhostBedSleepSensorDescription

    def __init__(
        self,
        coordinator: GhostBedCoordinator,
        sleep: GhostBedSleepCoordinator,
        description: GhostBedSleepSensorDescription,
        side: Side,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, description, side)
        self._sleep = sleep

    @override
    async def async_added_to_hass(self) -> None:
        """Also listen for new reports."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._sleep.async_add_listener(self._handle_coordinator_update)
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether there were reports, which stay true without a connection."""
        # This is None until the first ones arrive.
        return bool(self._sleep.data)

    @property
    @override
    def native_value(self) -> int | datetime | None:
        """Return the value, or None if nobody slept here."""
        report = self._sleep.data[self._side]
        return None if report is None else self.entity_description.value_fn(report)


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
