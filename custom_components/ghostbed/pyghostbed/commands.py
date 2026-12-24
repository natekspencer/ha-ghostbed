"""Commands that can be sent to the bed.

Each function returns a message, or messages that belong in one frame. Pass
them to encode_frame(). Turning the Bluetooth and Wi-Fi radios off and
answering a factory reset are left out on purpose, as either can leave the bed
unreachable.
"""

from datetime import datetime, time, timedelta

from .const import Code, Mode, Side, TemperatureUnit
from .frame import RawMessage
from .schedule import Schedule

_NO_CHANGE = 0xFF
_MAX_MINUTES = 0xFFFE  # 0xFFFF means no value.
_CLOCK_UTC_OFFSET = 8 * 60 * 60


def _optional(value: int | None) -> int:
    return _NO_CHANGE if value is None else value


def _minutes(minutes: int) -> bytes:
    if not 0 <= minutes <= _MAX_MINUTES:
        raise ValueError(f"Minutes must be between 0 and {_MAX_MINUTES}")
    return minutes.to_bytes(2)


def _check_temperature(temperature: int, unit: TemperatureUnit) -> None:
    if not unit.min_temperature <= temperature <= unit.max_temperature:
        raise ValueError(
            f"Temperature must be between {unit.min_temperature} "
            f"and {unit.max_temperature}"
        )


def request_status() -> RawMessage:
    """Ask for the current status, as the official app does on connecting."""
    return RawMessage(Code.SETTINGS, bytes((_NO_CHANGE,) * 4))


def sync_time(now: datetime) -> RawMessage:
    """Set the bed's clock. The datetime must be timezone-aware."""
    offset = now.utcoffset()
    if offset is None:
        raise ValueError("The time must be timezone-aware")
    # The official app sends local time as if it were a UTC+8 clock.
    seconds = int(now.timestamp() + offset.total_seconds()) - _CLOCK_UTC_OFFSET
    return RawMessage(Code.SYNC_TIME, seconds.to_bytes(4))


def set_power(*, left: bool | None = None, right: bool | None = None) -> RawMessage:
    """Turn sides on or off. None leaves a side unchanged."""
    if left is None and right is None:
        raise ValueError("Set at least one side")
    return RawMessage(Code.POWER, bytes((_optional(left), _optional(right))))


def set_temperature(side: Side, temperature: int, unit: TemperatureUnit) -> RawMessage:
    """Set a side's target, in the unit that the bed is set to."""
    _check_temperature(temperature, unit)
    return RawMessage(Code.TEMPERATURE, bytes((side, temperature)))


def set_hygiene_cycle(running: bool) -> tuple[RawMessage, RawMessage]:
    """Start or end the four-hour hygiene cycle on the whole bed.

    The mattress gets hot during a cycle, so nobody should be in bed.
    """
    mode = Mode.HYGIENE if running else Mode.NORMAL
    return (
        RawMessage(Code.MODE, bytes((Side.LEFT, mode))),
        RawMessage(Code.MODE, bytes((Side.RIGHT, mode))),
    )


def set_daily_hygiene(enabled: bool, start: time, now: datetime) -> RawMessage:
    """Set the daily one-hour hygiene cycle.

    The time is local, and now is used to work out the date of the first cycle.
    """
    payload = bytes((enabled, start.hour, start.minute))
    if enabled:
        first = now.replace(
            hour=start.hour, minute=start.minute, second=0, microsecond=0
        )
        if first <= now:
            first += timedelta(days=1)
        payload += bytes((first.year % 100, first.month, first.day))
    else:
        payload += bytes((_NO_CHANGE,) * 3)
    return RawMessage(Code.DAILY_HYGIENE, payload + b"\x01")


def set_timer(side: Side, minutes: int) -> RawMessage:
    """Turn a side off after some minutes. Zero cancels the timer."""
    payload = bytes((side, minutes > 0)) + bytes((_NO_CHANGE,) * 7)
    return RawMessage(Code.TIMER, payload + _minutes(minutes))


def set_boost(*, left_minutes: int, right_minutes: int) -> RawMessage:
    """Set boost on both sides. Zero turns it off.

    The bed has no way to leave a side unchanged, so pass the remaining minutes
    of a side that should keep going.
    """
    return RawMessage(
        Code.BOOST,
        bytes((left_minutes > 0,))
        + _minutes(left_minutes)
        + bytes((right_minutes > 0,))
        + _minutes(right_minutes),
    )


def set_climate_response(left: int, right: int) -> RawMessage:
    """Set how quickly each side reaches its target.

    Use ClimateResponse values, or the raw value that the bed reported.
    """
    return RawMessage(Code.RESPONSE, bytes((left, right)))


def set_schedule(side: Side, schedule: Schedule, unit: TemperatureUnit) -> RawMessage:
    """Set a side's schedule, in the unit that the bed is set to."""
    _check_temperature(schedule.bedtime_temperature, unit)
    if schedule.staged:
        _check_temperature(schedule.mid_sleep_temperature, unit)
        _check_temperature(schedule.before_waking_temperature, unit)
    code = Code.SCHEDULE_LEFT if side is Side.LEFT else Code.SCHEDULE_RIGHT
    return RawMessage(code, schedule.to_payload())


def set_muted(muted: bool) -> RawMessage:
    """Mute or unmute the bed's sounds."""
    return RawMessage(Code.SETTINGS, bytes((not muted, *(_NO_CHANGE,) * 3)))


def set_temperature_unit(unit: TemperatureUnit) -> RawMessage:
    """Set the unit the bed uses."""
    return RawMessage(Code.SETTINGS, bytes((_NO_CHANGE, unit, _NO_CHANGE, _NO_CHANGE)))


def run_self_test() -> RawMessage:
    """Start a self-test."""
    return RawMessage(Code.RUN_SELF_TEST, b"\x01")
