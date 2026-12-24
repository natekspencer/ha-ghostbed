"""Test commands against payloads worked out from the official app's code."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta, timezone

import pytest

from custom_components.ghostbed.pyghostbed import (
    ClimateResponse,
    RawMessage,
    Schedule,
    Side,
    commands,
)
from custom_components.ghostbed.pyghostbed import TemperatureUnit as Unit

NOW = datetime(2026, 12, 31, 20, 30, tzinfo=UTC)
SCHEDULE = Schedule(
    enabled=True,
    start=time(21, 30),
    end=time(6, 30),
    days=frozenset({0, 1, 2, 3, 4}),
    staged=True,
    bedtime_temperature=78,
    mid_sleep_temperature=67,
    before_waking_temperature=70,
)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (commands.request_status(), "0693FFFFFFFF"),
        (commands.set_power(left=True), "04E001FF"),
        (commands.set_power(right=False), "04E0FF00"),
        (commands.set_power(left=True, right=True), "04E00101"),
        (commands.set_temperature(Side.LEFT, 72, Unit.FAHRENHEIT), "04E10048"),
        (commands.set_temperature(Side.RIGHT, 16, Unit.CELSIUS), "04E10110"),
        (commands.set_timer(Side.LEFT, 90), "0DE30001FFFFFFFFFFFFFF005A"),
        (commands.set_timer(Side.RIGHT, 0), "0DE30100FFFFFFFFFFFFFF0000"),
        (commands.set_boost(left_minutes=60, right_minutes=0), "08F701003C000000"),
        (commands.set_boost(left_minutes=0, right_minutes=60), "08F700000001003C"),
        (
            commands.set_climate_response(
                ClimateResponse.GENTLE, ClimateResponse.RESPONSIVE
            ),
            "04F40102",
        ),
        (commands.set_muted(True), "069300FFFFFF"),
        (commands.set_muted(False), "069301FFFFFF"),
        (commands.set_temperature_unit(Unit.FAHRENHEIT), "0693FF01FFFF"),
        (commands.set_temperature_unit(Unit.CELSIUS), "0693FF00FFFF"),
        (commands.run_self_test(), "03F501"),
        (commands.set_daily_hygiene(True, time(21, 0), NOW), "09EC0115001A0C1F01"),
        (commands.set_daily_hygiene(True, time(13, 5), NOW), "09EC010D051B010101"),
        (commands.set_daily_hygiene(False, time(13, 5), NOW), "09EC000D05FFFFFF01"),
    ],
)
def test_commands(message: RawMessage, expected: str) -> None:
    """Commands have the expected bytes."""
    assert bytes(message).hex().upper() == expected


@pytest.mark.parametrize(("running", "mode"), [(True, "09"), (False, "00")])
def test_hygiene_cycle(running: bool, mode: str) -> None:
    """The hygiene cycle is set on both sides."""
    left, right = commands.set_hygiene_cycle(running)
    assert bytes(left).hex() == f"04e200{mode}"
    assert bytes(right).hex() == f"04e201{mode}"


def test_sync_time() -> None:
    """The clock is local time, less eight hours."""
    zone = timezone(timedelta(hours=-7))
    message = commands.sync_time(datetime(2026, 1, 1, tzinfo=zone))
    expected = int(datetime(2025, 12, 31, 16, tzinfo=UTC).timestamp())
    assert message == RawMessage(0x12, expected.to_bytes(4))


def test_set_schedule() -> None:
    """Schedules include stage lengths and reserved bytes."""
    message = commands.set_schedule(Side.LEFT, SCHEDULE, Unit.FAHRENHEIT)
    expected = "151E061E 00B44E 00B443 00B446 01 1F 01 01"
    assert message == RawMessage(0xF2, bytes.fromhex(expected) + b"\xff" * 34)
    message = commands.set_schedule(
        Side.RIGHT, replace(SCHEDULE, staged=False), Unit.FAHRENHEIT
    )
    assert message.code == 0xF3


@pytest.mark.parametrize(
    "command",
    [
        lambda: commands.set_power(),
        lambda: commands.set_temperature(Side.LEFT, 60, Unit.FAHRENHEIT),
        lambda: commands.set_temperature(Side.LEFT, 105, Unit.FAHRENHEIT),
        lambda: commands.set_temperature(Side.LEFT, 15, Unit.CELSIUS),
        lambda: commands.set_temperature(Side.LEFT, 72, Unit.CELSIUS),
        lambda: commands.set_timer(Side.LEFT, -1),
        lambda: commands.set_timer(Side.LEFT, 0xFFFF),
        lambda: commands.set_boost(left_minutes=-1, right_minutes=0),
        lambda: commands.set_schedule(Side.LEFT, SCHEDULE, Unit.CELSIUS),
        lambda: commands.sync_time(datetime(2026, 1, 1)),
    ],
)
def test_invalid_values(command: Callable[[], RawMessage]) -> None:
    """Values the official app would not send are rejected."""
    with pytest.raises(ValueError):
        command()
