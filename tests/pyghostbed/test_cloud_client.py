"""Test the Wi-Fi client against a fake cloud."""

import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import cast
from unittest.mock import Mock

import pytest

from custom_components.ghostbed.pyghostbed import (
    ClimateResponse,
    GhostBedConnectionError,
    RawMessage,
    Side,
    TemperatureUnit,
    commands,
    encode_frame,
)
from custom_components.ghostbed.pyghostbed import cloud_client as module
from custom_components.ghostbed.pyghostbed.cloud import BrokerLogin, GhostBedCloud
from custom_components.ghostbed.pyghostbed.cloud_client import (
    GhostBedCloudClient,
    is_acknowledgement,
    status_messages,
)

ACKNOWLEDGEMENT = b'{"cmd": "setting", "code": "x", "data": "x", "time": "x"}'
NOW = datetime(2026, 12, 16, 22, 15, tzinfo=timezone(timedelta(hours=-7)))


def _status(target: int = 80) -> bytes:
    frame = encode_frame(
        RawMessage(0x93, bytes((1, 1, 1, 1))),
        RawMessage(0xE7, bytes((1, 0, 70, target, 71, 65, 0, 0, 0, 0, 1, 1))),
    )
    return json.dumps({"cmd": "data_change", "params": {"Ble": frame.hex()}}).encode()


class FakeCloud:
    """A cloud with one bed."""

    def __init__(self) -> None:
        """Initialize the cloud."""
        self.sent: list[dict[str, str]] = []
        self.logins = 0
        self.reporting = True
        self.unacknowledged = 0
        self.topic: str | None = None
        self.received: Callable[[bytes], None] | None = None
        self.lost: Callable[[], None] | None = None
        self.open = 0

    async def broker_login(self) -> BrokerLogin:
        """Return a broker login."""
        self.logins += 1
        return BrokerLogin("broker.example", "client", "user", "password")

    async def set_parameters(self, bed_id: str, fields: dict[str, str]) -> None:
        """Handle a command."""
        assert bed_id == "bed1"
        assert fields.pop("deviceTime")
        self.sent.append(fields)
        if self.unacknowledged:
            self.unacknowledged -= 1
        else:
            self.report(ACKNOWLEDGEMENT)  # Before the cloud replies.

    async def subscribe(
        self,
        _: BrokerLogin,
        topic: str,
        received: Callable[[bytes], None],
        lost: Callable[[], None],
    ) -> FakeCloud:
        """Subscribe to a topic."""
        self.topic, self.received, self.lost = topic, received, lost
        self.open += 1
        if self.reporting:
            asyncio.get_running_loop().call_soon(received, _status())
        return self

    async def close(self) -> None:
        """End the subscription."""
        self.open -= 1

    def report(self, payload: bytes) -> None:
        """Send a message to the client."""
        assert self.received
        self.received(payload)


@pytest.fixture
def cloud() -> FakeCloud:
    """Return a fake cloud."""
    return FakeCloud()


@pytest.fixture
def client(cloud: FakeCloud) -> GhostBedCloudClient:
    """Return a client for the fake cloud."""
    return GhostBedCloudClient(
        cast(GhostBedCloud, cloud),
        "bed1",
        subscriber=cloud.subscribe,
        now=lambda: NOW,
    )


async def test_connect(cloud: FakeCloud, client: GhostBedCloudClient) -> None:
    """Connecting waits for the bed's status."""
    assert not client.connected
    await asyncio.gather(client.connect(), client.connect())
    assert client.connected
    assert cloud.logins == 1
    assert cloud.topic == "device/ghost/bed1"
    assert client.state.unit is TemperatureUnit.FAHRENHEIT
    assert client.state.left.target_temperature == 80
    assert client.state.right.power is False

    listener = Mock()
    client.subscribe(listener)
    cloud.report(_status())
    listener.assert_not_called()
    cloud.report(_status(81))
    listener.assert_called_once()
    assert client.state.left.target_temperature == 81

    await client.disconnect()
    assert not client.connected
    assert cloud.open == 0
    cloud.report(_status(82))  # Too late to matter.
    assert client.state.left.target_temperature == 81
    assert not client.connected


async def test_bed_offline(
    cloud: FakeCloud, client: GhostBedCloudClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reaching the broker is not enough if the bed does not report."""
    monkeypatch.setattr(module, "_FIRST_REPORT_TIMEOUT", 0.01)
    cloud.reporting = False
    with pytest.raises(GhostBedConnectionError, match="not reporting"):
        await client.connect()
    assert not client.connected
    assert cloud.open == 0
    cloud.reporting = True
    await client.connect()
    assert client.connected
    await client.disconnect()


async def test_bed_stops_reporting(
    cloud: FakeCloud, client: GhostBedCloudClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bed that goes quiet counts as disconnected, and can be reconnected."""
    monkeypatch.setattr(module, "_REPORT_TIMEOUT", 0.05)
    await client.connect()
    listener = Mock()
    client.subscribe(listener)
    for _ in range(4):
        await asyncio.sleep(0.02)
        cloud.report(_status())
    listener.assert_not_called()
    await asyncio.sleep(0.1)
    listener.assert_called_once()
    assert not client.connected
    await client.connect()
    assert client.connected
    assert cloud.logins == 2
    assert cloud.open == 1
    await client.disconnect()


async def test_broker_lost(cloud: FakeCloud, client: GhostBedCloudClient) -> None:
    """Losing the broker is noticed at once, but only for the current one."""
    await client.connect()
    listener = Mock()
    client.subscribe(listener)
    old = cloud.lost
    assert old
    old()
    listener.assert_called_once()
    assert not client.connected
    await client.connect()
    old()
    assert client.connected
    await client.disconnect()


async def test_lost_while_connecting(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """Losing the broker before the first status does not wait for the timeout."""
    cloud.reporting = False
    task = asyncio.create_task(client.connect())
    await asyncio.sleep(0.01)
    assert cloud.lost
    cloud.lost()
    with pytest.raises(GhostBedConnectionError, match="lost"):
        await task
    assert cloud.open == 0


async def test_lost_after_first_status(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """Losing the broker just after the first status is noticed."""
    cloud.reporting = False
    task = asyncio.create_task(client.connect())
    await asyncio.sleep(0.01)
    cloud.report(_status())
    assert cloud.lost
    cloud.lost()
    with pytest.raises(GhostBedConnectionError, match="lost"):
        await task
    assert not client.connected
    assert cloud.open == 0


async def test_lost_during_request(
    cloud: FakeCloud, client: GhostBedCloudClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing the connection does not wait for the cloud's reply."""
    await client.connect()
    ended = asyncio.Event()

    async def set_parameters(*_: object) -> None:
        try:
            await asyncio.sleep(10)
        finally:
            ended.set()

    monkeypatch.setattr(cloud, "set_parameters", set_parameters)
    task = asyncio.create_task(client.set_temperature(Side.LEFT, 81))
    await asyncio.sleep(0.01)
    assert cloud.lost
    cloud.lost()
    async with asyncio.timeout(1):
        with pytest.raises(GhostBedConnectionError, match="lost"):
            await task
    assert ended.is_set()
    await client.disconnect()


@pytest.mark.parametrize("minutes", [-1, 0xFFFF])
async def test_invalid_boost(
    cloud: FakeCloud, client: GhostBedCloudClient, minutes: int
) -> None:
    """Boost has the same limits as over Bluetooth."""
    await client.connect()
    with pytest.raises(ValueError, match="Minutes"):
        await client.set_boost(Side.LEFT, minutes)
    assert cloud.sent == []
    await client.disconnect()


async def test_commands(cloud: FakeCloud, client: GhostBedCloudClient) -> None:
    """Commands are the same as over Bluetooth, but can leave a side out."""
    await client.connect()
    await client.set_temperature(Side.LEFT, 81)
    await client.send(commands.set_power(left=False))
    await client.send(commands.request_status())
    await client.set_boost(Side.RIGHT, 60)
    await client.set_boost(Side.LEFT, 0)
    await client.set_climate_response(Side.LEFT, ClimateResponse.GENTLE)
    assert cloud.sent == [
        {"lTemp": "81"},
        {"lEnable": "0"},
        {"rBoostEn": "1", "rBoostLeft": "60"},
        {"lBoostEn": "0", "lBoostLeft": "0"},
        {"lRun": "1"},
    ]
    await client.disconnect()
    with pytest.raises(GhostBedConnectionError):
        await client.send(commands.set_power(left=True))


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait long for acknowledgements."""
    monkeypatch.setattr(module, "_ACKNOWLEDGE_TIMEOUT", 0.02)


@pytest.mark.usefixtures("fast")
async def test_sent_again(cloud: FakeCloud, client: GhostBedCloudClient) -> None:
    """A command that is not acknowledged is sent once more."""
    await client.connect()
    cloud.unacknowledged = 1
    await client.set_temperature(Side.LEFT, 81)
    assert cloud.sent == [{"lTemp": "81"}] * 2
    await client.disconnect()


@pytest.mark.usefixtures("fast")
async def test_never_acknowledged(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """A command that is missed twice fails, and the next one still works."""
    await client.connect()
    cloud.unacknowledged = 2
    with pytest.raises(GhostBedConnectionError, match="acknowledge"):
        await client.set_boost(Side.LEFT, 60)
    assert len(cloud.sent) == 2
    assert client.connected
    await client.set_boost(Side.LEFT, 0)
    assert len(cloud.sent) == 3
    await client.disconnect()


@pytest.fixture
def quiet(fast: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Take any pause as the bed being silent."""
    monkeypatch.setattr(module, "_QUIET_AFTER", 0.01)
    monkeypatch.setattr(module, "_CATCH_UP", 0.02)


@pytest.mark.usefixtures("quiet")
async def test_silent_bed_is_waited_for(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """A command is only sent again once the bed is heard from."""
    await client.connect()
    cloud.unacknowledged = 1
    task = asyncio.create_task(client.set_temperature(Side.LEFT, 81))
    await asyncio.sleep(0.1)
    assert len(cloud.sent) == 1
    cloud.report(_status())
    await task
    assert cloud.sent == [{"lTemp": "81"}] * 2
    await client.disconnect()


@pytest.mark.usefixtures("quiet")
async def test_acknowledged_after_silence(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """A command is not sent again if its acknowledgement was only delayed."""
    await client.connect()
    cloud.unacknowledged = 1
    task = asyncio.create_task(client.set_temperature(Side.LEFT, 81))
    await asyncio.sleep(0.1)
    cloud.report(_status())
    cloud.report(ACKNOWLEDGEMENT)
    await task
    assert len(cloud.sent) == 1
    await client.disconnect()


@pytest.mark.usefixtures("quiet")
async def test_bed_stays_silent(
    cloud: FakeCloud, client: GhostBedCloudClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Waiting for a silent bed ends."""
    monkeypatch.setattr(module, "_QUIET_TIMEOUT", 0.02)
    await client.connect()
    cloud.unacknowledged = 2
    with pytest.raises(GhostBedConnectionError, match="acknowledge"):
        await client.set_temperature(Side.LEFT, 81)
    assert len(cloud.sent) == 2
    await client.disconnect()


@pytest.mark.usefixtures("quiet")
async def test_lost_while_silent(cloud: FakeCloud, client: GhostBedCloudClient) -> None:
    """Losing the connection ends the wait for a silent bed."""
    await client.connect()
    cloud.unacknowledged = 1
    task = asyncio.create_task(client.set_temperature(Side.LEFT, 81))
    await asyncio.sleep(0.1)
    assert cloud.lost
    cloud.lost()
    async with asyncio.timeout(1):
        with pytest.raises(GhostBedConnectionError, match="lost"):
            await task
    assert len(cloud.sent) == 1
    await client.disconnect()


@pytest.mark.usefixtures("fast")
async def test_self_test_is_sent_once(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """A self-test is not started twice."""
    await client.connect()
    cloud.unacknowledged = 1
    with pytest.raises(GhostBedConnectionError, match="acknowledge"):
        await client.send(commands.run_self_test())
    assert cloud.sent == [{"selfTest": "1"}]
    await client.disconnect()


@pytest.mark.parametrize("on_purpose", [True, False])
async def test_lost_during_command(
    cloud: FakeCloud, client: GhostBedCloudClient, on_purpose: bool
) -> None:
    """A command ends at once if the connection does, and is not sent again."""
    await client.connect()
    cloud.unacknowledged = 1
    task = asyncio.create_task(client.set_temperature(Side.LEFT, 81))
    await asyncio.sleep(0.01)
    assert not task.done()
    if on_purpose:
        await client.disconnect()
    else:
        assert cloud.lost
        cloud.lost()
    async with asyncio.timeout(1):
        with pytest.raises(GhostBedConnectionError, match="lost"):
            await task
    assert len(cloud.sent) == 1
    await client.disconnect()


async def test_late_acknowledgement(
    cloud: FakeCloud, client: GhostBedCloudClient
) -> None:
    """An acknowledgement that nothing waits for is ignored."""
    await client.connect()
    cloud.report(ACKNOWLEDGEMENT)
    assert client.connected
    await client.disconnect()


@pytest.mark.parametrize(
    "payload", [b"", b"[]", b"1", b"{}", b'{"cmd": "log"}', _status()]
)
def test_not_acknowledgements(payload: bytes) -> None:
    """Only one kind of message is an acknowledgement."""
    assert is_acknowledgement(ACKNOWLEDGEMENT)
    assert not is_acknowledgement(payload)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"\xff",
        b"[]",
        b"{}",
        b'{"params": {"Ble": ""}}',
        b'{"params": {"Ble": "zz"}}',
        b'{"params": {"Ble": "aa10"}}',
        b'{"params": {"SETP": "5-15"}}',
        b'{"params": 1}',
    ],
)
def test_other_messages(payload: bytes) -> None:
    """Messages without a frame are ignored."""
    assert status_messages(payload) == []


@pytest.mark.parametrize("bed_id", ["", "#", "+", "a/b"])
def test_bed_id(cloud: FakeCloud, bed_id: str) -> None:
    """A client can only listen to one bed."""
    with pytest.raises(ValueError):
        GhostBedCloudClient(cast(GhostBedCloud, cloud), bed_id)
