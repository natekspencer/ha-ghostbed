"""Bluetooth commands as the fields that the cloud takes.

The formats are those the official app sends when it is not on Bluetooth. Only
commands from the commands module are translated. The cloud also has fields that
reset the bed and turn its radios off, which nothing here can produce.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from . import commands
from .const import Code, Side
from .exceptions import GhostBedError
from .frame import RawMessage
from .schedule import Schedule, stage_minutes

_NO_CHANGE = 0xFF
_SIDES = {Side.LEFT: "l", Side.RIGHT: "r"}


def to_fields(*messages: RawMessage, now: datetime) -> dict[str, str]:
    """Return the fields for some commands.

    The bed's clock is set from now, as the official app does with each command.
    It must be timezone-aware. This is empty if there is nothing to send.
    """
    fields: dict[str, str] = {}
    for message in messages:
        if message == commands.request_status():
            continue  # The bed reports to the cloud by itself.
        if message.code == Code.SYNC_TIME:
            fields["deviceTime"] = str(int.from_bytes(message.payload))
            continue
        translate = _TRANSLATIONS.get(message.code)
        if translate is None:
            raise GhostBedError(f"Command {message.code:02X} does not work over Wi-Fi")
        fields |= translate(message.payload, now)
    if fields:
        clock = commands.sync_time(now)
        fields.setdefault("deviceTime", str(int.from_bytes(clock.payload)))
    return fields


def _side(payload: bytes) -> str:
    return _SIDES[Side(payload[0])]


def _each_side(name: str, payload: bytes) -> dict[str, str]:
    return {
        f"{side}{name}": str(value)
        for side, value in zip("lr", payload, strict=True)
        if value != _NO_CHANGE
    }


def _boost(payload: bytes, _: datetime) -> dict[str, str]:
    fields = {}
    for side, offset in (("l", 0), ("r", 3)):
        fields[f"{side}BoostEn"] = str(payload[offset])
        minutes = int.from_bytes(payload[offset + 1 : offset + 3])
        fields[f"{side}BoostLeft"] = str(minutes)
    return fields


def _settings(payload: bytes, _: datetime) -> dict[str, str]:
    sounds, unit, *radios = payload
    if any(radio != _NO_CHANGE for radio in radios):
        raise GhostBedError("The radios cannot be changed over Wi-Fi")
    fields = {}
    if sounds != _NO_CHANGE:
        fields["quiet"] = str(sounds)  # Despite the name, 1 is with sounds.
    if unit != _NO_CHANGE:
        fields["tempUint"] = str(unit)
    return fields


def _daily_hygiene(payload: bytes, now: datetime) -> dict[str, str]:
    enabled, hour, minute = payload[:3]
    first = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if first <= now:
        first += timedelta(days=1)
    return {
        "dryEn": str(enabled),
        "dryTime": first.strftime("%Y-%m-%d %H:%M"),
        "dryType": "1",
    }


def _schedule(side: str) -> Callable[[bytes, datetime], dict[str, str]]:
    def translate(payload: bytes, _: datetime) -> dict[str, str]:
        schedule = Schedule.from_payload(payload)
        stages = zip(
            stage_minutes(schedule.start, schedule.end),
            (
                schedule.bedtime_temperature,
                schedule.mid_sleep_temperature,
                schedule.before_waking_temperature,
            ),
            strict=True,
        )
        start, end = schedule.start, schedule.end
        parts = (
            f"{start.hour}:{start.minute:02}-{end.hour}:{end.minute:02}",
            *(f"{minutes}-{temperature}" for minutes, temperature in stages),
            "1",
            f"{sum(1 << day for day in schedule.days):02x}",
            str(int(schedule.enabled)),
            str(int(schedule.staged)),
        )
        return {f"{side}CustomM1": ",".join(parts)}

    return translate


_TRANSLATIONS: dict[int, Callable[[bytes, datetime], dict[str, str]]] = {
    Code.POWER: lambda p, _: _each_side("Enable", p),
    Code.TEMPERATURE: lambda p, _: {f"{_side(p)}Temp": str(p[1])},
    Code.MODE: lambda p, _: {f"{_side(p)}Mode": str(p[1])},
    Code.TIMER: lambda p, _: {f"{_side(p)}WorkTime": str(int.from_bytes(p[-2:]))},
    Code.BOOST: _boost,
    Code.RESPONSE: lambda p, _: _each_side("Run", p),
    Code.SETTINGS: _settings,
    Code.DAILY_HYGIENE: _daily_hygiene,
    Code.SCHEDULE_LEFT: _schedule("l"),
    Code.SCHEDULE_RIGHT: _schedule("r"),
    Code.RUN_SELF_TEST: lambda _, __: {"selfTest": "1"},
}
