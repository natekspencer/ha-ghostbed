"""Typed versions of the messages the bed sends."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import time

from .const import ClimateResponse, Code, ErrorCode, Mode, Side, TemperatureUnit
from .frame import RawMessage
from .schedule import Schedule

_NO_VALUE = 0xFF
_SELF_TEST_COMPLETE = 254
_SCHEDULE_SIZE = 17
_SCHEDULE_TEMPERATURES = (6, 9, 12)


@dataclass(frozen=True, slots=True)
class SideClimate:
    """Climate values for one side. None means not reported."""

    power: bool | None
    current_temperature: int | None
    target_temperature: int | None
    mode: int | None
    """Usually a Mode, or the raw value if it is not a known one."""
    heating: bool | None


@dataclass(frozen=True, slots=True)
class ClimateMessage:
    """Climate status of both sides."""

    left: SideClimate
    right: SideClimate
    water_low: bool


@dataclass(frozen=True, slots=True)
class SideVitals:
    """Vital signs for one side. None means there is no reading."""

    heart_rate: int | None
    breathing_rate: int | None


@dataclass(frozen=True, slots=True)
class VitalsMessage:
    """Live vital signs."""

    left: SideVitals
    right: SideVitals


@dataclass(frozen=True, slots=True)
class SettingsMessage:
    """Bed settings. None means not reported."""

    muted: bool | None
    unit: TemperatureUnit | None
    bluetooth_on: bool | None
    wifi_on: bool | None


@dataclass(frozen=True, slots=True)
class FaultMessage:
    """Current error."""

    error: int
    """Usually an ErrorCode, or the raw value if it is not a known one."""


@dataclass(frozen=True, slots=True)
class TimerRemainingMessage:
    """Timer minutes remaining. None means not reported."""

    left: int | None
    right: int | None


@dataclass(frozen=True, slots=True)
class TimerTotalMessage:
    """Timer minutes originally set."""

    left: int
    right: int


@dataclass(frozen=True, slots=True)
class BoostMessage:
    """Boost minutes remaining. None means boost is off."""

    left: int | None
    right: int | None


@dataclass(frozen=True, slots=True)
class ClimateResponseMessage:
    """Climate response. Usually a ClimateResponse, or else the raw value."""

    left: int
    right: int


@dataclass(frozen=True, slots=True)
class ScheduleMessage:
    """Schedule for one side, or None if none has been set up."""

    side: Side
    schedule: Schedule | None


@dataclass(frozen=True, slots=True)
class DailyHygieneMessage:
    """Daily hygiene cycle settings."""

    enabled: bool
    start: time


@dataclass(frozen=True, slots=True)
class AmbientMessage:
    """Ambient temperature."""

    temperature: int


@dataclass(frozen=True, slots=True)
class DoubleBedMessage:
    """Whether the bed is in double-bed mode."""

    enabled: bool


@dataclass(frozen=True, slots=True)
class SelfTestMessage:
    """Self-test progress, and the faults found once complete."""

    step: int
    faults: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """Return whether the test has finished."""
        return self.step == _SELF_TEST_COMPLETE


@dataclass(frozen=True, slots=True)
class FirmwareVersionMessage:
    """Firmware version."""

    version: str


@dataclass(frozen=True, slots=True)
class BluetoothVersionMessage:
    """Bluetooth firmware version."""

    version: str


@dataclass(frozen=True, slots=True)
class FactoryResetMessage:
    """Factory reset notice."""

    reset: bool


type Message = (
    AmbientMessage
    | BluetoothVersionMessage
    | BoostMessage
    | ClimateMessage
    | ClimateResponseMessage
    | DailyHygieneMessage
    | DoubleBedMessage
    | FactoryResetMessage
    | FaultMessage
    | FirmwareVersionMessage
    | ScheduleMessage
    | SelfTestMessage
    | SettingsMessage
    | TimerRemainingMessage
    | TimerTotalMessage
    | VitalsMessage
)


def _flag(value: int) -> bool | None:
    return {0: False, 1: True}.get(value)


def _temperature(value: int) -> int | None:
    # The official app ignores temperatures outside this range.
    return value if 10 <= value <= 150 else None


def _rate(value: int) -> int | None:
    return None if value in (0, _NO_VALUE) else value


def _word(payload: bytes, offset: int) -> int:
    return int.from_bytes(payload[offset : offset + 2])


def _enum[E: (Mode, ClimateResponse, ErrorCode)](enum: type[E], value: int) -> E | int:
    try:
        return enum(value)
    except ValueError:
        return value


def _climate(payload: bytes) -> ClimateMessage:
    def side(index: int) -> SideClimate:
        mode = payload[6 + index]
        return SideClimate(
            power=_flag(payload[index]),
            current_temperature=_temperature(payload[2 + 2 * index]),
            target_temperature=_temperature(payload[3 + 2 * index]),
            mode=None if mode == _NO_VALUE else _enum(Mode, mode),
            heating=_flag(payload[10 + index]),
        )

    return ClimateMessage(side(0), side(1), 1 in payload[8:10])


def _vitals(payload: bytes) -> VitalsMessage:
    return VitalsMessage(
        SideVitals(_rate(payload[0]), _rate(payload[1])),
        SideVitals(_rate(payload[4]), _rate(payload[5])),
    )


def _settings(payload: bytes) -> SettingsMessage:
    sounds_on = _flag(payload[0])
    unit = _flag(payload[1])
    return SettingsMessage(
        muted=None if sounds_on is None else not sounds_on,
        unit=None if unit is None else TemperatureUnit(unit),
        bluetooth_on=_flag(payload[2]),
        wifi_on=_flag(payload[3]),
    )


def _fault(payload: bytes) -> FaultMessage:
    # The app reads the first byte as the unit, but a real bed sent 1 in both
    # units, so the unit only comes from the settings message.
    return FaultMessage(_enum(ErrorCode, payload[1]))


def _timer_remaining(payload: bytes) -> TimerRemainingMessage:
    left, right = _word(payload, 0), _word(payload, 2)
    return TimerRemainingMessage(
        None if left == 0xFFFF else left, None if right == 0xFFFF else right
    )


def _timer_total(payload: bytes) -> TimerTotalMessage:
    return TimerTotalMessage(_word(payload, 8), _word(payload, 18))


def _boost(payload: bytes) -> BoostMessage:
    def side(offset: int) -> int | None:
        if payload[offset] != 1:
            return None
        minutes = _word(payload, offset + 1)
        return 0 if minutes == 0xFFFF else minutes

    return BoostMessage(side(0), side(3))


def _climate_response(payload: bytes) -> ClimateResponseMessage:
    return ClimateResponseMessage(
        _enum(ClimateResponse, payload[0]), _enum(ClimateResponse, payload[1])
    )


_BY_SIDE = {1: ("left",), 2: ("right",), 3: ("left", "right")}
_TEMPERATURE_SENSORS = {1: "mattress", 2: "water_block", 3: "ambient", 4: "radiator"}


def _self_test(payload: bytes) -> SelfTestMessage:
    step = payload[0]
    if step != _SELF_TEST_COMPLETE:
        return SelfTestMessage(step, ())
    faults: list[str] = []
    for index, part in (
        (1, "pump"),
        (2, "thermoelectric_module"),
        (3, "fan"),
        (6, "heart_rate_belt"),
        (7, "water_level_sensor"),
    ):
        if value := payload[index]:
            # Fall back to naming the part alone for an unknown value.
            sides = _BY_SIDE.get(value)
            faults += [f"{side}_{part}" for side in sides] if sides else [part]
    for index, side in ((4, "left"), (5, "right")):
        if value := payload[index]:
            sensor = _TEMPERATURE_SENSORS.get(value, "unknown")
            faults.append(f"{side}_{sensor}_temperature_sensor")
    for index, part in (
        (8, "temperature_humidity_module"),
        (9, "nfc_module"),
        (10, "reserved_module"),
    ):
        if payload[index]:
            faults.append(part)
    return SelfTestMessage(step, tuple(faults))


def _schedule(side: Side, payload: bytes) -> ScheduleMessage:
    # A bed that has never had a schedule reports zeros, apart from the
    # temperatures: 0 °F, which is 0xEF (-17 °C) when the bed is in Celsius.
    if not any(
        value
        for index, value in enumerate(payload[:_SCHEDULE_SIZE])
        if index not in _SCHEDULE_TEMPERATURES
    ):
        return ScheduleMessage(side, None)
    return ScheduleMessage(side, Schedule.from_payload(payload))


def _text(payload: bytes) -> str:
    return payload.decode("latin-1").strip("\x00 ")


# The minimum payload size and the parser for each message.
_PARSERS: dict[int, tuple[int, Callable[[bytes], Message]]] = {
    Code.FIRMWARE_VERSION: (1, lambda p: FirmwareVersionMessage(_text(p))),
    Code.BLUETOOTH_VERSION: (1, lambda p: BluetoothVersionMessage(_text(p))),
    Code.VITALS: (6, _vitals),
    Code.SETTINGS: (4, _settings),
    Code.CLIMATE: (12, _climate),
    Code.TIMER_TOTAL: (20, _timer_total),
    Code.AMBIENT: (1, lambda p: AmbientMessage(p[0])),
    Code.DOUBLE_BED: (1, lambda p: DoubleBedMessage(p[0] == 1)),
    Code.DAILY_HYGIENE: (
        3,
        lambda p: DailyHygieneMessage(p[0] == 1, time(p[1], p[2])),
    ),
    Code.TIMER_REMAINING: (4, _timer_remaining),
    Code.FAULT: (2, _fault),
    Code.SCHEDULE_LEFT: (17, lambda p: _schedule(Side.LEFT, p)),
    Code.SCHEDULE_RIGHT: (17, lambda p: _schedule(Side.RIGHT, p)),
    Code.RESPONSE: (2, _climate_response),
    Code.SELF_TEST: (11, _self_test),
    Code.BOOST: (6, _boost),
    Code.FACTORY_RESET: (1, lambda p: FactoryResetMessage(p[0] == 1)),
}

# A payload of only 0xFF has no values, so these have nothing to report.
_SKIP_WHEN_EMPTY = {Code.AMBIENT, Code.DAILY_HYGIENE, Code.DOUBLE_BED, Code.RESPONSE}


def parse_message(raw: RawMessage) -> Message | None:
    """Return the typed message, or None if it is unknown, empty or invalid."""
    parser = _PARSERS.get(raw.code)
    if parser is None or len(raw.payload) < parser[0]:
        return None
    if raw.code in _SKIP_WHEN_EMPTY and not raw.payload.strip(b"\xff"):
        return None
    try:
        return parser[1](raw.payload)
    except ValueError:
        return None
