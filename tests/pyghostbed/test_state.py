"""Test parsing messages and building state from them."""

from dataclasses import replace
from datetime import time
from typing import Any

import pytest

from custom_components.ghostbed.pyghostbed import (
    Action,
    BedState,
    ClimateResponse,
    ErrorCode,
    Mode,
    RawMessage,
    Side,
    SideState,
    TemperatureUnit,
    parse_message,
)

# Left: on, 80 now, 72 target. Right: off, 75 now, 70 target, daily hygiene.
CLIMATE = "E7 01 00 50 48 4B 46 00 0E 00 00 00 01"


def _apply(*messages: str, state: BedState | None = None) -> BedState:
    state = state or BedState()
    for message in messages:
        data = bytes.fromhex(message)
        parsed = parse_message(RawMessage(data[0], data[1:]))
        assert parsed is not None
        state = state.apply(parsed)
    return state


def test_climate() -> None:
    """Both sides are read from the climate message."""
    state = _apply(CLIMATE)
    assert state.left == SideState(
        power=True,
        current_temperature=80,
        target_temperature=72,
        mode=Mode.NORMAL,
        heating=False,
    )
    assert state.right == SideState(
        power=False,
        current_temperature=75,
        target_temperature=70,
        mode=Mode.DAILY_HYGIENE,
        heating=True,
    )
    assert state.water_low is False
    assert not state.left.hygiene_running
    assert state.right.hygiene_running
    assert state.side(Side.LEFT) is state.left
    assert state.side(Side.RIGHT) is state.right


def test_climate_keeps_values_not_reported() -> None:
    """0xFF does not overwrite what is known."""
    before = _apply(CLIMATE)
    after = _apply("E7" + "FF" * 12, state=before)
    assert after == before


@pytest.mark.parametrize("water", ["01 00", "00 01"])
def test_climate_water_low(water: str) -> None:
    """Either sensor reports low water."""
    assert _apply(f"E7 01 01 50 48 4B 46 00 00 {water} 00 00").water_low


def test_vitals() -> None:
    """Zero means there is no reading, so old values are cleared."""
    state = _apply("72 3C 0E 00 00 41 10")
    assert (state.left.heart_rate, state.left.breathing_rate) == (60, 14)
    assert (state.right.heart_rate, state.right.breathing_rate) == (65, 16)
    state = _apply("72 00 00 00 00 41 10", state=state)
    assert (state.left.heart_rate, state.left.breathing_rate) == (None, None)


def test_settings() -> None:
    """Settings that are not reported are kept."""
    state = _apply("93 00 01 01 00")
    assert state.muted is True
    assert state.unit is TemperatureUnit.FAHRENHEIT
    assert state.bluetooth_on is True
    assert state.wifi_on is False
    state = _apply("93 01 FF FF FF", state=state)
    assert state.muted is False
    assert state.unit is TemperatureUnit.FAHRENHEIT


def test_fault() -> None:
    """The fault message sets the error, unit and low water."""
    state = _apply("EF 02 01")
    assert state.error is ErrorCode.WATER_LOW
    assert state.water_low is True
    assert state.unit is TemperatureUnit.FAHRENHEIT
    state = _apply("EF 00 00", state=state)
    assert state.error is ErrorCode.NONE
    assert state.water_low is False
    assert state.unit is TemperatureUnit.CELSIUS
    state = _apply("EF FF 63", state=state)
    assert state.error == 99
    assert state.unit is TemperatureUnit.CELSIUS


def test_timers() -> None:
    """Timer messages set remaining and total minutes."""
    state = _apply("ED 00 5A 00 1E", "ED FF FF FF FF", "ED FF FF 00 00")
    assert state.left.timer_remaining == 90
    assert state.right.timer_remaining == 0
    state = _apply("E8" + "00" * 8 + "0078" + "00" * 8 + "003C")
    assert state.left.timer_total == 120
    assert state.right.timer_total == 60


def test_boost() -> None:
    """Boost minutes are only set while boost is on."""
    state = _apply("F7 01 00 3C 00 00 3C")
    assert state.left.boost_remaining == 60
    assert state.right.boost_remaining is None
    assert _apply("F7 01 FF FF 00 FF FF").left.boost_remaining == 0


def test_climate_response() -> None:
    """Unknown values are passed through."""
    state = _apply("F4 02 09")
    assert state.left.climate_response is ClimateResponse.RESPONSIVE
    assert state.right.climate_response == 9


def test_schedules() -> None:
    """Each side has its own schedule."""
    data = "151E061E 00B44E 00B443 00B446 01 1F 01 01"
    state = _apply(f"F2 {data}")
    assert state.left.schedule is not None
    assert state.left.schedule.start == time(21, 30)
    assert state.right.schedule is None
    assert _apply(f"F3 {data}").right.schedule == state.left.schedule


def test_bed_details() -> None:
    """The remaining messages set one thing each."""
    state = _apply("E9 46", "EB 01", "EC 01 0D 05", "14 312E3200", "15 342E35", "F8 01")
    assert state == BedState(
        ambient_temperature=70,
        double_bed=True,
        daily_hygiene_enabled=True,
        daily_hygiene_start=time(13, 5),
        firmware_version="1.2",
        bluetooth_version="4.5",
    )


def test_self_test() -> None:
    """Faults are listed once the test is complete."""
    state = _apply("F6 03 01 00 00 00 00 00 00 00 00 00")
    assert state.self_test is not None
    assert not state.self_test.complete
    assert state.self_test.faults == ()
    state = _apply("F6 FE 01 02 03 01 04 00 07 01 00 00")
    assert state.self_test is not None
    assert state.self_test.complete
    assert state.self_test.faults == (
        "left_pump",
        "right_thermoelectric_module",
        "left_fan",
        "right_fan",
        "water_level_sensor",
        "left_mattress_temperature_sensor",
        "right_radiator_temperature_sensor",
        "temperature_humidity_module",
    )


@pytest.mark.parametrize(
    "message",
    ["01 02", "E7 01", "E9 FF", "EB FF", "F4 FF FF", "EC 01 63 00", "F2" + "FF" * 17],
)
def test_unusable_messages(message: str) -> None:
    """Unknown, short, empty and invalid messages are ignored."""
    data = bytes.fromhex(message)
    assert parse_message(RawMessage(data[0], data[1:])) is None


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"power": None}, None),
        ({"power": False}, Action.OFF),
        ({"current_temperature": None}, None),
        ({"target_temperature": 71}, Action.HOLDING),
        ({"target_temperature": 72}, Action.HEATING),
        ({"target_temperature": 68}, Action.COOLING),
    ],
)
def test_action(changes: dict[str, Any], expected: Action | None) -> None:
    """The action follows the official app's dial."""
    side = SideState(power=True, current_temperature=70, target_temperature=70)
    assert replace(side, **changes).action is expected


def test_schedule_never_set_up() -> None:
    """A schedule of zeros means there is none, and clears an earlier one."""
    schedule = "F2 16 00 06 1E 00 B4 42 00 3C 44 00 B4 48 01 7F 01 01" + " FF" * 34
    state = _apply(schedule)
    assert state.left.schedule is not None
    state = _apply("F2" + " 00" * 51, state=state)
    assert state.left.schedule is None
