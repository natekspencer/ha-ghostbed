"""Time in bed and average vital signs, measured from what the bed reports.

Unlike the cloud's sleep reports, these need no account and do not depend on the sleep
window. They cannot tell whether somebody is asleep.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Self

from .pyghostbed import SideState

# Who comes back within this time continues the same stay.
_LONGEST_BREAK = timedelta(hours=1)
# Shorter stays, such as a nap or sitting on the bed, do not replace the last night.
_SHORTEST_STAY = timedelta(hours=3)
# Without news from the bed for longer than this, it is not known who was in it.
_LONGEST_SILENCE = timedelta(minutes=10)


@dataclass(slots=True)
class _Average:
    """An average over time."""

    total: float = 0
    seconds: float = 0

    def add(self, value: int | None, seconds: float) -> None:
        if value is not None:
            self.total += value * seconds
            self.seconds += seconds

    @property
    def value(self) -> int | None:
        return round(self.total / self.seconds) if self.seconds else None


@dataclass(frozen=True, slots=True)
class Stay:
    """A stay in bed that was long enough to count."""

    minutes: int
    heart_rate: int | None
    breathing_rate: int | None


@dataclass(slots=True)
class StayTracker:
    """Measures how long somebody is in bed on one side."""

    last: Stay | None = None
    """The last long stay, updated each time that somebody gets up."""
    _seconds: float = 0
    _heart: _Average = field(default_factory=_Average)
    _breathing: _Average = field(default_factory=_Average)
    _in_bed_at: datetime | None = None
    """When somebody was last known to be in bed."""
    _side: SideState | None = None
    """The last report, or None if nobody was in bed or it is not known."""
    _got_up: bool = False

    def update(self, now: datetime, side: SideState | None) -> None:
        """Handle a report, or None if the bed is not connected.

        Call this at least every few minutes, also if nothing changed.
        """
        since = self._in_bed_at
        passed = now - since if since else timedelta()
        if self._side and passed <= _LONGEST_SILENCE:
            self._add(passed, self._side)
            self._in_bed_at = now
        in_bed = side.in_bed if side else None
        if in_bed:
            if passed > _LONGEST_BREAK:
                self._finish()
                self._seconds = 0
                self._heart, self._breathing = _Average(), _Average()
            elif not self._side and not self._got_up and passed <= _LONGEST_SILENCE:
                # The connection was lost for a moment.
                self._add(passed, None)
            self._in_bed_at = now
            self._got_up = False
        elif in_bed is False and not self._got_up:
            self._got_up = True
            self._finish()
        self._side = side if in_bed else None

    def _add(self, passed: timedelta, side: SideState | None) -> None:
        seconds = max(passed.total_seconds(), 0)
        self._seconds += seconds
        if side:
            self._heart.add(side.heart_rate, seconds)
            self._breathing.add(side.breathing_rate, seconds)

    def _finish(self) -> None:
        if self._seconds >= _SHORTEST_STAY.total_seconds():
            self.last = Stay(
                round(self._seconds / 60), self._heart.value, self._breathing.value
            )

    def as_dict(self) -> dict[str, Any]:
        """Return what to store, so that a restart does not end the stay."""
        last = self.last
        return {
            "last": last and [last.minutes, last.heart_rate, last.breathing_rate],
            "seconds": self._seconds,
            "heart": [self._heart.total, self._heart.seconds],
            "breathing": [self._breathing.total, self._breathing.seconds],
            "in_bed_at": self._in_bed_at and self._in_bed_at.isoformat(),
            "got_up": self._got_up,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Return a tracker that continues from what was stored."""
        in_bed_at = data["in_bed_at"]
        return cls(
            last=Stay(*data["last"]) if data["last"] else None,
            _seconds=data["seconds"],
            _heart=_Average(*data["heart"]),
            _breathing=_Average(*data["breathing"]),
            _in_bed_at=datetime.fromisoformat(in_bed_at) if in_bed_at else None,
            _got_up=data["got_up"],
        )
