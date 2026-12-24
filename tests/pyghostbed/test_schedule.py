"""Test schedules."""

from dataclasses import replace
from datetime import time

import pytest

from custom_components.ghostbed.pyghostbed import Schedule
from custom_components.ghostbed.pyghostbed.schedule import stage_minutes

SCHEDULE = Schedule(
    enabled=False,
    start=time(22),
    end=time(7),
    days=frozenset({0, 6}),
    bedtime_temperature=26,
    mid_sleep_temperature=19,
    before_waking_temperature=21,
)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (time(21, 30), time(6, 30), (180, 180, 180)),
        (time(0), time(7), (180, 60, 180)),
        (time(1), time(5), (80, 80, 80)),
        (time(23), time(0, 40), (33, 33, 34)),
    ],
)
def test_stage_minutes(start: time, end: time, expected: tuple[int, int, int]) -> None:
    """Nights are split as in the official app."""
    assert stage_minutes(start, end) == expected


def test_round_trip() -> None:
    """A staged schedule survives encoding."""
    schedule = replace(SCHEDULE, staged=True)
    payload = schedule.to_payload()
    assert payload[14] == 0b1000001  # Monday is bit 0 and Sunday is bit 6.
    assert Schedule.from_payload(payload) == schedule


def test_unstaged_uses_one_temperature() -> None:
    """Without stages, the bedtime temperature applies all night."""
    payload = SCHEDULE.to_payload()
    assert (payload[6], payload[9], payload[12]) == (26, 26, 26)


def test_every_day() -> None:
    """0xFF also means every day."""
    payload = bytearray(SCHEDULE.to_payload())
    payload[14] = 0xFF
    assert Schedule.from_payload(bytes(payload)).days == frozenset(range(7))


def test_invalid() -> None:
    """Invalid schedules are rejected."""
    with pytest.raises(ValueError):
        replace(SCHEDULE, days=frozenset({7})).to_payload()
    with pytest.raises(ValueError):
        Schedule.from_payload(bytes(16))
    with pytest.raises(ValueError):
        Schedule.from_payload(b"\xff" * 17)
