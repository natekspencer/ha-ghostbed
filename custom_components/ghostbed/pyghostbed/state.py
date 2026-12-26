"""The state of a bed, built up from its messages."""

from dataclasses import dataclass, field, replace
from datetime import time
from enum import StrEnum
from typing import Self

from .const import ErrorCode, Mode, Side, TemperatureUnit
from .messages import (
    AmbientMessage,
    BluetoothVersionMessage,
    BoostMessage,
    ClimateMessage,
    ClimateResponseMessage,
    DailyHygieneMessage,
    DoubleBedMessage,
    FactoryResetMessage,
    FaultMessage,
    FirmwareVersionMessage,
    Message,
    ScheduleMessage,
    SelfTestMessage,
    SettingsMessage,
    SideClimate,
    SideVitals,
    TimerRemainingMessage,
    TimerTotalMessage,
    VitalsMessage,
)
from .schedule import Schedule

# The official app treats a side as holding within this many degrees.
_HOLDING_RANGE = 1.5


class Action(StrEnum):
    """What a side is doing."""

    OFF = "off"
    COOLING = "cooling"
    HEATING = "heating"
    HOLDING = "holding"


@dataclass(frozen=True, slots=True, kw_only=True)
class SideState:
    """State of one side. None means not known yet."""

    power: bool | None = None
    current_temperature: int | None = None
    target_temperature: int | None = None
    mode: int | None = None
    heating: bool | None = None
    heart_rate: int | None = None
    breathing_rate: int | None = None
    in_bed: bool | None = None
    """Whether somebody is in bed, which is when there is a heart or breathing rate."""
    timer_remaining: int | None = None
    timer_total: int | None = None
    boost_remaining: int | None = None
    """Boost minutes remaining, or None if boost is off."""
    climate_response: int | None = None
    schedule: Schedule | None = None

    @property
    def action(self) -> Action | None:
        """Return what the side is doing, worked out as the official app does."""
        if self.power is None:
            return None
        if not self.power:
            return Action.OFF
        if self.current_temperature is None or self.target_temperature is None:
            return None
        difference = self.target_temperature - self.current_temperature
        if abs(difference) <= _HOLDING_RANGE:
            return Action.HOLDING
        return Action.HEATING if difference > 0 else Action.COOLING

    @property
    def hygiene_running(self) -> bool:
        """Return whether a hygiene cycle is running."""
        return self.mode in (Mode.HYGIENE, Mode.DAILY_HYGIENE)

    def _with_climate(self, climate: SideClimate) -> Self:
        def known[T](new: T | None, old: T | None) -> T | None:
            return old if new is None else new

        return replace(
            self,
            power=known(climate.power, self.power),
            current_temperature=known(
                climate.current_temperature, self.current_temperature
            ),
            target_temperature=known(
                climate.target_temperature, self.target_temperature
            ),
            mode=known(climate.mode, self.mode),
            heating=known(climate.heating, self.heating),
        )

    def _with_vitals(self, vitals: SideVitals) -> Self:
        return replace(
            self,
            heart_rate=vitals.heart_rate,
            breathing_rate=vitals.breathing_rate,
            in_bed=not (vitals.heart_rate is vitals.breathing_rate is None),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class BedState:
    """State of the bed. None means not known yet."""

    left: SideState = field(default_factory=SideState)
    right: SideState = field(default_factory=SideState)
    unit: TemperatureUnit | None = None
    water_low: bool | None = None
    error: int | None = None
    ambient_temperature: int | None = None
    muted: bool | None = None
    bluetooth_on: bool | None = None
    wifi_on: bool | None = None
    double_bed: bool | None = None
    daily_hygiene_enabled: bool | None = None
    daily_hygiene_start: time | None = None
    self_test: SelfTestMessage | None = None
    firmware_version: str | None = None
    bluetooth_version: str | None = None

    def side(self, side: Side) -> SideState:
        """Return the state of one side."""
        return self.left if side is Side.LEFT else self.right

    def apply(self, message: Message) -> Self:
        """Return the state updated with a message."""
        left, right = self.left, self.right
        match message:
            case ClimateMessage():
                return replace(
                    self,
                    left=left._with_climate(message.left),
                    right=right._with_climate(message.right),
                    water_low=message.water_low,
                )
            case VitalsMessage():
                return replace(
                    self,
                    left=left._with_vitals(message.left),
                    right=right._with_vitals(message.right),
                )
            case SettingsMessage():
                updates = {
                    name: value
                    for name in ("muted", "unit", "bluetooth_on", "wifi_on")
                    if (value := getattr(message, name)) is not None
                }
                return replace(self, **updates)
            case FaultMessage():
                return replace(
                    self,
                    error=message.error,
                    water_low=message.error == ErrorCode.WATER_LOW,
                )
            case TimerRemainingMessage():
                if message.left is not None:
                    left = replace(left, timer_remaining=message.left)
                if message.right is not None:
                    right = replace(right, timer_remaining=message.right)
            case TimerTotalMessage():
                left = replace(left, timer_total=message.left)
                right = replace(right, timer_total=message.right)
            case BoostMessage():
                left = replace(left, boost_remaining=message.left)
                right = replace(right, boost_remaining=message.right)
            case ClimateResponseMessage():
                left = replace(left, climate_response=message.left)
                right = replace(right, climate_response=message.right)
            case ScheduleMessage(side=Side.LEFT):
                left = replace(left, schedule=message.schedule)
            case ScheduleMessage():
                right = replace(right, schedule=message.schedule)
            case DailyHygieneMessage():
                return replace(
                    self,
                    daily_hygiene_enabled=message.enabled,
                    daily_hygiene_start=message.start,
                )
            case AmbientMessage():
                return replace(self, ambient_temperature=message.temperature)
            case DoubleBedMessage():
                return replace(self, double_bed=message.enabled)
            case SelfTestMessage():
                return replace(self, self_test=message)
            case FirmwareVersionMessage():
                return replace(self, firmware_version=message.version)
            case BluetoothVersionMessage():
                return replace(self, bluetooth_version=message.version)
            case FactoryResetMessage():
                return self
        return replace(self, left=left, right=right)
