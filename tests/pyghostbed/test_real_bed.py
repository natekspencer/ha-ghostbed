"""Test against frames recorded from a real bed."""

from pathlib import Path

import pytest

from custom_components.ghostbed.pyghostbed import (
    Action,
    BedState,
    ClimateResponse,
    FrameDecoder,
    RawMessage,
    TemperatureUnit,
    decode_frame,
    parse_message,
)
from custom_components.ghostbed.pyghostbed.const import Code, Side
from custom_components.ghostbed.pyghostbed.messages import ScheduleMessage

FIXTURE = Path(__file__).parent.parent / "fixtures" / "status_4.1.87.txt"
# Codes the bed sends that nothing is known about.
UNKNOWN = {0x22, 0xB6, 0xEA}


def _frames() -> list[bytes]:
    lines = FIXTURE.read_text().splitlines()
    return [bytes.fromhex(line) for line in lines if not line.startswith("#")]


def test_every_message_is_understood() -> None:
    """Each message the bed sends is parsed, apart from the unknown ones."""
    for frame in _frames():
        for raw in decode_frame(frame):
            assert (parse_message(raw) is None) == (raw.code in UNKNOWN), raw


@pytest.mark.parametrize("chunk_size", [20, 244])
def test_status(chunk_size: int) -> None:
    """The status reads as the bed showed it, however it is split up."""
    decoder = FrameDecoder()
    state = BedState()
    for frame in _frames():
        for start in range(0, len(frame), chunk_size):
            for raw in decoder.feed(frame[start : start + chunk_size]):
                if message := parse_message(raw):
                    state = state.apply(message)

    assert state.unit is TemperatureUnit.FAHRENHEIT
    assert state.firmware_version == "4.1.87-201"
    assert state.muted is False
    assert state.water_low is False
    assert state.error == 0
    assert state.ambient_temperature == 73
    assert state.daily_hygiene_enabled is False
    assert state.self_test is not None
    assert state.self_test.faults == ()
    for side, current, target in (
        (state.left, 69, 65),
        (state.right, 82, 80),
    ):
        assert side.power is True
        assert side.current_temperature == current
        assert side.target_temperature == target
        assert side.action is Action.COOLING
        assert side.mode == 0xFE  # Not a hygiene cycle.
        assert not side.hygiene_running
        assert side.heart_rate is None  # Nobody was in bed.
        assert side.breathing_rate is None
        assert side.timer_remaining == 0
        assert side.boost_remaining is None
        assert side.climate_response is ClimateResponse.STANDARD
        assert side.schedule is None  # None had been set up.


# Sent by the same bed right after it was switched to Celsius.
CELSIUS_MESSAGES = (
    "93 01 00 01 01",
    "E7 00 00 16 1a 16 1a 00 00 00 00 01 01",
    "E9 17 01 16 16 15 00 00 00 00 00 00 00 00",
    "F2 "
    "00 00 00 00 00 00 ef 00 00 ef 00 00 ef 00 00 00 00 00 00 00 "
    "00 00 00 ef 00 00 ef 00 00 ef 00 00 00 00 00 00 00 00 00 00 "
    "ef 00 00 ef 00 00 ef 00 00 00 00",
)


def test_celsius() -> None:
    """The bed converts what it reports to the unit it is set to."""
    state = BedState()
    messages = []
    for text in CELSIUS_MESSAGES:
        data = bytes.fromhex(text)
        if message := parse_message(RawMessage(data[0], data[1:])):
            messages.append(message)
            state = state.apply(message)

    assert state.unit is TemperatureUnit.CELSIUS
    assert state.left.current_temperature == 22  # 71 °F
    assert state.left.target_temperature == 26  # 80 °F
    assert state.ambient_temperature == 23  # 75 °F
    # A schedule that was never set has 0 °F temperatures, -17 °C here.
    assert ScheduleMessage(Side.LEFT, None) in messages


def test_mqtt_settings_are_left_out() -> None:
    """The recording does not include the bed's MQTT login."""
    codes = {raw.code for frame in _frames() for raw in decode_frame(frame)}
    assert 0x50 not in codes
    assert Code.CLIMATE in codes
