"""Test how the simulated bed behaves."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import datetime, time
from unittest.mock import Mock

import pytest
from bleak.exc import BleakError

from custom_components.ghostbed.pyghostbed import (
    Action,
    ErrorCode,
    GhostBedClient,
    RawMessage,
    Schedule,
    Side,
    TemperatureUnit,
    commands,
)
from custom_components.ghostbed.pyghostbed.const import NOTIFY_UUID, WRITE_UUID, Code
from tests.pyghostbed.simulator import SimulatedBed


@pytest.fixture
def bed() -> SimulatedBed:
    """Return a simulated bed."""
    return SimulatedBed()


@pytest.fixture
async def client(bed: SimulatedBed) -> AsyncGenerator[GhostBedClient]:
    """Return a client that is connected to the bed."""
    client = GhostBedClient(bed.device, connector=bed.connect)
    await client.connect()
    await _settle()
    yield client
    await client.disconnect()


async def _settle() -> None:
    """Let the bed's notifications arrive."""
    await asyncio.sleep(0)


async def test_power_and_temperature(bed: SimulatedBed, client: GhostBedClient) -> None:
    """A side that is on moves to its target and stays there."""
    await client.send(commands.set_power(left=True))
    await client.set_temperature(Side.LEFT, 72)
    await _settle()
    assert client.state.left.action is Action.COOLING
    assert client.state.right.action is Action.OFF

    bed.advance(30)
    await _settle()
    assert client.state.left.current_temperature == 72
    assert client.state.side(Side.LEFT).action is Action.HOLDING
    assert client.state.right.current_temperature == 70

    await client.set_temperature(Side.LEFT, 80)
    await _settle()
    assert client.state.left.heating is True


async def test_boost(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Boost is faster and runs out."""
    await client.send(commands.set_power(left=True, right=True))
    await client.set_boost(Side.LEFT, 3)
    bed.advance(2)
    await _settle()
    assert client.state.left.current_temperature == 71
    assert client.state.right.current_temperature == 73
    assert client.state.left.boost_remaining == 1
    bed.advance(1)
    await _settle()
    assert client.state.left.boost_remaining is None


async def test_timer(bed: SimulatedBed, client: GhostBedClient) -> None:
    """The timer turns its side off."""
    await client.send(commands.set_power(left=True, right=True))
    await client.send(commands.set_timer(Side.RIGHT, 30))
    bed.advance(10)
    await _settle()
    assert client.state.right.timer_total == 30
    assert client.state.right.timer_remaining == 20
    bed.advance(20)
    await _settle()
    assert client.state.right.power is False
    assert client.state.left.power is True


async def test_turning_off_clears_timer(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """Turning a side off ends its timer and boost."""
    await client.send(commands.set_power(left=True))
    await client.send(commands.set_timer(Side.LEFT, 30))
    await client.set_boost(Side.LEFT, 60)
    await client.send(commands.set_power(left=False))
    await _settle()
    assert client.state.left.timer_remaining == 0
    assert client.state.left.boost_remaining is None


async def test_hygiene_cycle(bed: SimulatedBed, client: GhostBedClient) -> None:
    """A hygiene cycle heats the bed for four hours."""
    await client.send(*commands.set_hygiene_cycle(True))
    bed.advance(239)
    await _settle()
    assert client.state.left.hygiene_running
    assert client.state.right.current_temperature == 104
    bed.advance(1)
    await _settle()
    assert not client.state.left.hygiene_running

    await client.send(*commands.set_hygiene_cycle(True))
    await client.send(*commands.set_hygiene_cycle(False))
    await _settle()
    assert not client.state.right.hygiene_running


async def test_settings(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Changing the unit converts every temperature."""
    schedule = Schedule(
        enabled=True,
        start=time(22),
        end=time(6),
        bedtime_temperature=68,
        mid_sleep_temperature=68,
        before_waking_temperature=68,
    )
    await client.set_schedule(Side.LEFT, schedule)
    await client.send(commands.set_muted(True))
    await client.send(commands.set_temperature_unit(TemperatureUnit.CELSIUS))
    await client.send(commands.set_temperature_unit(TemperatureUnit.CELSIUS))
    await _settle()
    assert client.state.muted is True
    assert client.state.unit is TemperatureUnit.CELSIUS
    assert client.state.left.target_temperature == 21
    assert client.state.left.schedule is not None
    assert client.state.left.schedule.bedtime_temperature == 20

    await client.send(commands.set_temperature_unit(TemperatureUnit.FAHRENHEIT))
    await _settle()
    assert client.state.left.target_temperature == 70


async def test_daily_hygiene_and_self_test(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """Daily hygiene is stored and the self-test passes."""
    await client.send(
        commands.set_daily_hygiene(True, time(13, 30), datetime(2026, 12, 16)),
        commands.run_self_test(),
    )
    await _settle()
    assert client.state.daily_hygiene_enabled is True
    assert client.state.daily_hygiene_start == time(13, 30)
    assert client.state.self_test is not None
    assert client.state.self_test.complete
    assert client.state.self_test.faults == ()


async def test_reporting_changes(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Values set on the bed reach the client."""
    bed.error = ErrorCode.WATER_LOW
    bed.left.heart_rate = 58
    bed.left.breathing_rate = 14
    bed.report()
    await _settle()
    assert client.state.error is ErrorCode.WATER_LOW
    assert client.state.water_low is True
    assert client.state.left.heart_rate == 58
    assert client.state.left.breathing_rate == 14
    assert client.state.right.heart_rate is None


async def test_bad_commands_are_ignored(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """Short, unknown and out-of-range commands change nothing."""
    before = client.state
    await client.send(
        RawMessage(Code.BOOST, b"\x01"),
        RawMessage(0x01),
        RawMessage(Code.TEMPERATURE, b"\x02\x46"),
    )
    bed.report()
    await _settle()
    assert client.state == before


async def test_connection_rules(bed: SimulatedBed) -> None:
    """The bed enforces what a real Bluetooth device would."""
    bed.drop_connection()  # Nothing is connected yet, so this does nothing.
    bed.report()
    disconnected = Mock()
    connection = await bed.connect(bed.device, disconnected)
    with pytest.raises(BleakError, match="already"):
        await bed.connect(bed.device, Mock())

    notify = connection.services.get_characteristic(NOTIFY_UUID)
    write = connection.services.get_characteristic(WRITE_UUID)
    assert notify and write
    with pytest.raises(BleakError, match="not supported"):
        await connection.write_gatt_char(notify, b"", True)
    with pytest.raises(BleakError, match="Write type"):
        await connection.write_gatt_char(write, b"", False)

    await connection.disconnect()
    await connection.disconnect()
    disconnected.assert_called_once_with(connection)
    with pytest.raises(BleakError, match="Not connected"):
        await connection.write_gatt_char(write, b"", True)
