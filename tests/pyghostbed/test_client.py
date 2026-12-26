"""Test the client against the simulated bed."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

from custom_components.ghostbed.pyghostbed import (
    ClimateResponse,
    GhostBedClient,
    GhostBedConnectionError,
    GhostBedError,
    RawMessage,
    Schedule,
    Side,
    TemperatureUnit,
    commands,
    encode_frame,
)
from custom_components.ghostbed.pyghostbed.const import NOTIFY_UUID, WRITE_UUID, Code
from tests.pyghostbed.simulator import (
    SimulatedBed,
    SimulatedConnection,
)

NOW = datetime(2026, 12, 16, 22, 15, tzinfo=timezone(timedelta(hours=-7)))


@pytest.fixture
def bed() -> SimulatedBed:
    """Return a simulated bed."""
    return SimulatedBed()


@pytest.fixture
async def client(bed: SimulatedBed) -> AsyncGenerator[GhostBedClient]:
    """Return a client for the simulated bed."""
    client = GhostBedClient(bed.device, connector=bed.connect, now=lambda: NOW)
    yield client
    await client.disconnect()


async def _settle() -> None:
    """Let the bed's notifications arrive."""
    for _ in range(3):
        await asyncio.sleep(0)


async def test_connect(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Connecting sets the clock, then loads the status."""
    listener = Mock()
    client.subscribe(listener)
    assert not client.connected

    await client.connect()
    await _settle()

    assert client.connected
    assert [message.code for message in bed.received] == [
        Code.SYNC_TIME,
        Code.SETTINGS,
    ]
    assert bed.clock == datetime(2026, 12, 16, 22, 15)
    assert client.state.unit is TemperatureUnit.FAHRENHEIT
    assert client.state.left.current_temperature == 75
    assert client.state.firmware_version == "1.0.0"
    listener.assert_called()


async def test_connect_twice(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Connecting again while connected does nothing."""
    await asyncio.gather(client.connect(), client.connect())
    assert len(bed.received) == 2


async def test_default_clock_is_local_time(bed: SimulatedBed) -> None:
    """The bed's clock is set to local time by default."""
    client = GhostBedClient(bed.device, connector=bed.connect)
    await client.connect()
    await client.disconnect()
    assert bed.clock is not None
    assert abs(datetime.now() - bed.clock) < timedelta(minutes=1)


async def test_connect_fails(bed: SimulatedBed, client: GhostBedClient) -> None:
    """A bed that is out of reach raises a library error, then recovers."""
    bed.available = False
    with pytest.raises(GhostBedConnectionError, match="Could not connect"):
        await client.connect()
    assert not client.connected

    bed.available = True
    await client.connect()
    assert client.connected


async def test_setup_failure_disconnects(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """The bed is not left connected when setting up fails."""
    bed.fail_writes = True
    with pytest.raises(GhostBedConnectionError, match="Could not send"):
        await client.connect()
    assert not client.connected

    bed.fail_writes = False
    await client.connect()


async def test_cancelled_setup_disconnects(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """The bed is not left connected when connecting is cancelled."""
    with (
        patch.object(
            SimulatedConnection, "start_notify", side_effect=asyncio.CancelledError
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await client.connect()
    await client.connect()
    assert client.connected


async def test_subscription_failure(bed: SimulatedBed, client: GhostBedClient) -> None:
    """A failed subscription raises a library error."""
    with (
        patch.object(SimulatedConnection, "start_notify", side_effect=BleakError),
        pytest.raises(GhostBedConnectionError, match="Could not subscribe"),
    ):
        await client.connect()
    assert not client.connected


@pytest.mark.parametrize("uuid", [NOTIFY_UUID, WRITE_UUID])
async def test_wrong_device(
    bed: SimulatedBed, client: GhostBedClient, uuid: str
) -> None:
    """A device without the bed's characteristics is rejected."""
    connection = await bed.connect(bed.device, Mock())
    find = connection.services.get_characteristic
    services = Mock(
        get_characteristic=lambda wanted: None if wanted == uuid else find(wanted)
    )
    with (
        patch.object(bed, "connect", AsyncMock(return_value=connection)) as connect,
        patch.object(SimulatedConnection, "services", services),
        pytest.raises(GhostBedConnectionError, match="not a Climate Pro"),
    ):
        await GhostBedClient(bed.device, connector=connect).connect()
    assert not connection.is_connected


async def test_connection_lost(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Listeners hear about a lost connection, and reconnecting works."""
    await client.connect()
    await _settle()
    connected: list[bool] = []
    client.subscribe(lambda: connected.append(client.connected))

    bed.drop_connection()
    assert connected == [False]
    with pytest.raises(GhostBedConnectionError, match="not connected"):
        await client.send(commands.set_muted(True))

    bed.left.power = True
    await client.connect()
    await _settle()
    assert client.connected
    assert client.state.left.power is True


@pytest.mark.parametrize("replies", [True, False])
async def test_silent_bed(
    bed: SimulatedBed, client: GhostBedClient, replies: bool
) -> None:
    """A silent bed is asked for its status, and disconnected without a reply."""
    module = "custom_components.ghostbed.pyghostbed.client"
    with (
        patch(f"{module}._SILENT_AFTER", 0.02),
        patch(f"{module}._REPLY_TIMEOUT", 0.02),
        patch.object(bed, "send", wraps=bed.send) as send,
    ):
        await client.connect()
        await _settle()
        listener = Mock()
        client.subscribe(listener)
        if not replies:
            send.side_effect = lambda *_: None
        await asyncio.sleep(0.15)
        assert client.connected is replies
        assert listener.called is not replies
        assert [message.code for message in bed.received].count(Code.SETTINGS) > 1
    await client.connect()
    assert client.connected


async def test_reconnecting_clears_state(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """Values from an earlier connection are not kept."""
    await client.connect()
    await _settle()
    bed.drop_connection()
    assert client.state.unit is TemperatureUnit.FAHRENHEIT

    await client.connect()
    assert client.state.unit is None


async def test_lost_mid_frame(bed: SimulatedBed) -> None:
    """Half a frame from a lost connection does not hold up the next one."""
    connections: list[SimulatedConnection] = []

    async def connect(
        device: BLEDevice, disconnected: Callable[[Any], None]
    ) -> SimulatedConnection:
        connections.append(await bed.connect(device, disconnected))
        return connections[-1]

    client = GhostBedClient(bed.device, connector=connect)
    await client.connect()
    await _settle()
    # The start of a frame that is longer than the whole status.
    connections[0].notify(encode_frame(RawMessage(0x01, bytes(230)))[:20])
    await _settle()
    bed.drop_connection()

    await client.connect()
    await _settle()
    assert client.state.unit is TemperatureUnit.FAHRENHEIT
    await client.disconnect()


async def test_disconnect(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Disconnecting tells listeners once, and is safe to repeat."""
    await client.connect()
    await _settle()
    listener = Mock()
    client.subscribe(listener)
    await client.disconnect()
    await client.disconnect()
    assert not client.connected
    listener.assert_called_once()


async def test_disconnect_error(bed: SimulatedBed, client: GhostBedClient) -> None:
    """An error while disconnecting still leaves the client disconnected."""
    await client.connect()
    with patch.object(SimulatedConnection, "disconnect", side_effect=BleakError):
        await client.disconnect()
    assert not client.connected


async def test_unsubscribe(bed: SimulatedBed, client: GhostBedClient) -> None:
    """A removed listener is not called, and removing it twice is safe."""
    listener = Mock()
    unsubscribe = client.subscribe(listener)
    unsubscribe()
    unsubscribe()
    await client.connect()
    listener.assert_not_called()


async def test_listener_only_called_for_changes(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """Repeated and unknown reports do not call listeners."""
    await client.connect()
    await _settle()
    listener = Mock()
    client.subscribe(listener)
    bed.report()
    bed.send(RawMessage(0x01, b"\x00"))
    await _settle()
    listener.assert_not_called()


@pytest.mark.parametrize("with_response", [True, False])
async def test_write_type(
    bed: SimulatedBed, client: GhostBedClient, with_response: bool
) -> None:
    """The write type follows what the bed supports."""
    bed.write_with_response = with_response
    await client.connect()
    assert bed.received


async def test_set_temperature(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Temperatures use the unit the bed reports."""
    bed.unit = TemperatureUnit.CELSIUS
    await client.connect()
    with pytest.raises(GhostBedError, match="unit"):
        await client.set_temperature(Side.LEFT, 20)

    await _settle()
    await client.set_temperature(Side.LEFT, 20)
    await _settle()
    assert client.state.left.target_temperature == 20
    with pytest.raises(ValueError):
        await client.set_temperature(Side.LEFT, 68)


async def test_set_schedule(bed: SimulatedBed, client: GhostBedClient) -> None:
    """A schedule survives the trip to the bed and back, even in pieces."""
    bed.chunk_size = 20
    schedule = Schedule(
        enabled=True,
        start=time(22),
        end=time(6, 30),
        staged=True,
        bedtime_temperature=66,
        mid_sleep_temperature=68,
        before_waking_temperature=72,
    )
    await client.connect()
    await _settle()
    await client.set_schedule(Side.RIGHT, schedule)
    await _settle()
    assert client.state.right.schedule == schedule
    assert client.state.left.schedule is None


async def test_boosting_both_sides(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Boosting one side right after the other keeps both going."""
    await client.connect()
    await _settle()
    await asyncio.gather(
        client.set_boost(Side.LEFT, 60), client.set_boost(Side.RIGHT, 60)
    )
    assert (bed.left.boost_remaining, bed.right.boost_remaining) == (60, 60)

    bed.advance(10)
    await _settle()
    await client.set_boost(Side.LEFT, 0)
    assert (bed.left.boost_remaining, bed.right.boost_remaining) == (0, 50)


async def test_climate_response_keeps_other_side(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """Changing one side's climate response leaves the other alone."""
    bed.right.climate_response = 7  # Not a known value.
    await client.connect()
    await _settle()
    await client.set_climate_response(Side.LEFT, ClimateResponse.GENTLE)
    assert (bed.left.climate_response, bed.right.climate_response) == (1, 7)
    await client.set_climate_response(Side.RIGHT, ClimateResponse.RESPONSIVE)
    assert (bed.left.climate_response, bed.right.climate_response) == (1, 2)


async def test_set_daily_hygiene(bed: SimulatedBed, client: GhostBedClient) -> None:
    """Changing one daily hygiene setting keeps the other."""
    await client.connect()
    with pytest.raises(GhostBedError, match="daily hygiene"):
        await client.set_daily_hygiene(enabled=True)

    await _settle()
    await asyncio.gather(
        client.set_daily_hygiene(start=time(13, 30)),
        client.set_daily_hygiene(enabled=True),
    )
    assert bed.daily_hygiene == bytes((1, 13, 30))


async def test_failed_write_leaves_state(
    bed: SimulatedBed, client: GhostBedClient
) -> None:
    """A boost that could not be sent is not shown as running."""
    await client.connect()
    await _settle()
    bed.fail_writes = True
    with pytest.raises(GhostBedConnectionError):
        await client.set_boost(Side.LEFT, 60)
    assert client.state.left.boost_remaining is None


async def test_default_connector(bed: SimulatedBed) -> None:
    """Real beds are reached through bleak-retry-connector."""
    device = BLEDevice(bed.device.address, None, None)

    async def establish(
        client_class: object, device: BLEDevice, name: str, disconnected: Mock
    ) -> SimulatedConnection:
        assert name == bed.device.address
        return await bed.connect(device, disconnected)

    with patch(
        "custom_components.ghostbed.pyghostbed.client.establish_connection", establish
    ):
        client = GhostBedClient(device, now=lambda: NOW.astimezone(UTC))
        await client.connect()
    assert client.connected
    await client.disconnect()


def test_mqtt_login_is_not_logged() -> None:
    """Message 50 holds the bed's MQTT login, which must stay out of logs."""
    from custom_components.ghostbed.pyghostbed.base import describe

    secret = RawMessage(0x50, b"mqtt://server\x00user\x00password")
    assert describe(secret) == "50 (27 bytes not shown)"
    assert describe(RawMessage(0x22, b"\x01")) == "22 01"
