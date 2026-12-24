"""Sleep schedules."""

from dataclasses import dataclass
from datetime import time
from typing import Self

ALL_DAYS = frozenset(range(7))

_PAYLOAD_SIZE = 17
_RESERVED = b"\xff" * 34


def stage_minutes(start: time, end: time) -> tuple[int, int, int]:
    """Split a night into bedtime, mid-sleep and before-waking minutes.

    This matches the official app: three hours at each end of nights of seven
    hours or more, and thirds otherwise.
    """
    total = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if total < 0:
        total += 24 * 60
    if total >= 7 * 60:
        return 180, total - 360, 180
    bedtime = total // 3
    middle = (total - bedtime) // 2
    return bedtime, middle, total - bedtime - middle


@dataclass(frozen=True, slots=True, kw_only=True)
class Schedule:
    """A nightly schedule for one side.

    Days use the numbering of date.weekday(), where Monday is 0. The mid-sleep
    and before-waking temperatures only apply when staged is true.
    """

    enabled: bool
    start: time
    end: time
    days: frozenset[int] = ALL_DAYS
    staged: bool = False
    bedtime_temperature: int
    mid_sleep_temperature: int
    before_waking_temperature: int

    def to_payload(self) -> bytes:
        """Return the message payload for this schedule."""
        if not self.days <= ALL_DAYS:
            raise ValueError("Days must be between 0 and 6")
        temperatures = (
            self.bedtime_temperature,
            self.mid_sleep_temperature if self.staged else self.bedtime_temperature,
            self.before_waking_temperature if self.staged else self.bedtime_temperature,
        )
        payload = bytes(
            (self.start.hour, self.start.minute, self.end.hour, self.end.minute)
        )
        for minutes, temperature in zip(
            stage_minutes(self.start, self.end), temperatures, strict=True
        ):
            payload += minutes.to_bytes(2) + bytes((temperature,))
        days = sum(1 << day for day in self.days)
        return payload + bytes((1, days, self.enabled, self.staged)) + _RESERVED

    @classmethod
    def from_payload(cls, payload: bytes) -> Self:
        """Return the schedule in a message payload.

        Raises ValueError if the payload is invalid.
        """
        if len(payload) < _PAYLOAD_SIZE:
            raise ValueError("Schedule payload is too short")
        days = payload[14]
        return cls(
            enabled=payload[15] == 1,
            start=time(payload[0], payload[1]),
            end=time(payload[2], payload[3]),
            days=frozenset(day for day in range(7) if days & 1 << day),
            staged=payload[16] == 1,
            bedtime_temperature=payload[6],
            mid_sleep_temperature=payload[9],
            before_waking_temperature=payload[12],
        )
