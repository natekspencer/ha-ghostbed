"""Sleep reports, which GhostBed's cloud makes from what the bed sends it."""

import re
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any, Self

from .const import Side
from .exceptions import GhostBedError

_DURATION = re.compile(r"(?:(\d+)h)?\s*(?:(\d+)m?)?")


def _minutes(value: Any) -> int | None:
    """Return the minutes in a duration such as "6h 15m", "10m" or 10."""
    match = _DURATION.fullmatch(str(value).strip())
    if not match or not any(match.groups()):
        return None
    hours, minutes = (int(part or 0) for part in match.groups())
    return hours * 60 + minutes


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except TypeError, ValueError:
        return None


def _number(value: Any) -> int | None:
    return round(value) if isinstance(value, int | float) else None


@dataclass(frozen=True, slots=True)
class SleepWindow:
    """The part of the day that one side's reports cover, in local time."""

    start: time
    end: time


# What the official app shows if the cloud has none.
DEFAULT_WINDOW = SleepWindow(time(22, 0), time(6, 30))

_WINDOW_FIELDS = {Side.LEFT: ("lInBed", "lUpBed"), Side.RIGHT: ("rInBed", "rUpBed")}


def windows_from_reply(data: Any) -> dict[Side, SleepWindow]:
    """Return each side's window from a reply."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise GhostBedError("The cloud sent an invalid sleep window")
    windows = {}
    for side, (start, end) in _WINDOW_FIELDS.items():
        try:
            windows[side] = SleepWindow(
                _clock(data.get(start), DEFAULT_WINDOW.start),
                _clock(data.get(end), DEFAULT_WINDOW.end),
            )
        except (TypeError, ValueError) as err:
            raise GhostBedError("The cloud sent an invalid sleep window") from err
    return windows


def windows_to_fields(windows: dict[Side, SleepWindow]) -> dict[str, str]:
    """Return what to send for the windows of both sides."""
    return {
        field: f"{value:%H:%M}"
        for side, (start, end) in _WINDOW_FIELDS.items()
        for field, value in (
            (start, windows[side].start),
            (end, windows[side].end),
        )
    }


def _clock(value: Any, default: time) -> time:
    return default if value is None else time.fromisoformat(value)


@dataclass(frozen=True, slots=True)
class SleepReport:
    """How somebody slept on one side for a night. Times have no time zone."""

    window_end: datetime | None
    """When the time the user has set for sleeping ends. Until then, it can change."""
    score: int | None
    """Out of 100."""
    sleep_age: int | None
    """In years."""
    time_asleep: int | None
    """This and the other durations are in minutes."""
    time_in_bed: int | None
    time_awake: int | None
    time_to_fall_asleep: int | None
    efficiency: int | None
    """This and the stages are percentages."""
    deep: int | None
    light: int | None
    rem: int | None
    wake_ups: int | None
    heart_rate: int | None
    breathing_rate: int | None
    bedtime: datetime | None
    wake_time: datetime | None

    @classmethod
    def from_reply(cls, data: Any) -> Self | None:
        """Return the report in a reply, or None if nobody slept."""
        if data is None:
            return None
        if not isinstance(data, dict):
            raise GhostBedError("The cloud sent an invalid sleep report")
        # Without any sleep, every value is zero.
        if not (time_asleep := _minutes(data.get("sleepDuration"))):
            return None
        _, _, window_end = str(data.get("sleepWindow")).partition("~")
        return cls(
            window_end=_time(window_end),
            score=_number(data.get("sleepScore")),
            sleep_age=_number(data.get("sleepAge")) or None,
            time_asleep=time_asleep,
            time_in_bed=_minutes(data.get("onbedTime")),
            time_awake=_minutes(data.get("sleepWakeTime")),
            time_to_fall_asleep=_minutes(data.get("sleepFallAsleep")),
            efficiency=_number(data.get("sleepEfficiency")),
            deep=_number(data.get("sleepDeepProp")),
            light=_number(data.get("sleepLightProp")),
            rem=_number(data.get("sleepDreamProp")),
            wake_ups=_number(data.get("awakeningTime")),
            heart_rate=_number(data.get("aveHeartRate")) or None,
            breathing_rate=_number(data.get("aveRespiratoryRate")) or None,
            bedtime=_time(data.get("sleepGoTime")),
            wake_time=_time(data.get("wakeTime")),
        )
