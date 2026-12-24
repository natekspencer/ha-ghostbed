"""Test commands as cloud fields, against what the official app sends."""

from dataclasses import replace
from datetime import datetime, time, timedelta, timezone

import pytest

from custom_components.ghostbed.pyghostbed import (
    GhostBedError,
    RawMessage,
    Schedule,
    Side,
    TemperatureUnit,
    commands,
)
from custom_components.ghostbed.pyghostbed.cloud_commands import to_fields

NOW = datetime(2026, 12, 16, 22, 15, tzinfo=timezone(timedelta(hours=-7)))
F = TemperatureUnit.FAHRENHEIT
SCHEDULE = Schedule(
    enabled=True,
    start=time(22, 0),
    end=time(6, 30),
    days=frozenset({0, 1, 6}),
    bedtime_temperature=78,
    mid_sleep_temperature=67,
    before_waking_temperature=70,
)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (commands.set_power(left=True), {"lEnable": "1"}),
        (commands.set_power(left=False, right=False), {"lEnable": "0", "rEnable": "0"}),
        (commands.set_temperature(Side.LEFT, 80, F), {"lTemp": "80"}),
        (commands.set_temperature(Side.RIGHT, 61, F), {"rTemp": "61"}),
        (commands.set_timer(Side.LEFT, 480), {"lWorkTime": "480"}),
        (commands.set_timer(Side.RIGHT, 0), {"rWorkTime": "0"}),
        (
            commands.set_boost(left_minutes=60, right_minutes=0),
            {"lBoostEn": "1", "lBoostLeft": "60", "rBoostEn": "0", "rBoostLeft": "0"},
        ),
        (commands.set_climate_response(2, 1), {"lRun": "2", "rRun": "1"}),
        (commands.set_muted(True), {"quiet": "0"}),
        (commands.set_muted(False), {"quiet": "1"}),
        (commands.set_temperature_unit(F), {"tempUint": "1"}),
        (commands.set_temperature_unit(TemperatureUnit.CELSIUS), {"tempUint": "0"}),
        (commands.run_self_test(), {"selfTest": "1"}),
        (
            commands.set_daily_hygiene(True, time(9, 5), NOW),
            {"dryEn": "1", "dryTime": "2026-12-17 09:05", "dryType": "1"},
        ),
        (
            commands.set_daily_hygiene(False, time(23, 0), NOW),
            {"dryEn": "0", "dryTime": "2026-12-16 23:00", "dryType": "1"},
        ),
        (
            commands.set_schedule(Side.LEFT, SCHEDULE, F),
            {"lCustomM1": "22:00-6:30,180-78,150-78,180-78,1,43,1,0"},
        ),
        (
            commands.set_schedule(Side.RIGHT, replace(SCHEDULE, staged=True), F),
            {"rCustomM1": "22:00-6:30,180-78,150-67,180-70,1,43,1,1"},
        ),
    ],
)
def test_fields(message: RawMessage, expected: dict[str, str]) -> None:
    """Each command has the app's fields, and the time."""
    fields = to_fields(message, now=NOW)
    device_time = fields.pop("deviceTime")
    assert fields == expected
    # Local time, as if it were in UTC+8.
    clock = datetime.fromtimestamp(int(device_time), timezone(timedelta(hours=8)))
    assert clock.replace(tzinfo=None) == datetime(2026, 12, 16, 22, 15)


@pytest.mark.parametrize(("running", "mode"), [(True, "9"), (False, "0")])
def test_hygiene_cycle(running: bool, mode: str) -> None:
    """Commands that go together make one set of fields."""
    fields = to_fields(*commands.set_hygiene_cycle(running), now=NOW)
    assert fields.keys() == {"deviceTime", "lMode", "rMode"}
    assert fields["lMode"] == fields["rMode"] == mode


def test_clock_and_status() -> None:
    """The clock can be set by itself. Asking for the status needs nothing."""
    assert to_fields(commands.sync_time(NOW), now=NOW).keys() == {"deviceTime"}
    assert to_fields(commands.request_status(), now=NOW) == {}


@pytest.mark.parametrize(
    "message",
    [
        RawMessage(0xF8, b"\x01"),
        RawMessage(0xEB, b"\x01"),
        RawMessage(0x93, b"\xff\xff\x00\xff"),
        RawMessage(0x93, b"\xff\xff\xff\x00"),
    ],
)
def test_refused(message: RawMessage) -> None:
    """Resetting the bed and turning its radios off cannot be sent."""
    with pytest.raises(GhostBedError):
        to_fields(message, now=NOW)
