"""Test the cloud probe's decoding, and that it hides private values."""

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, TextIO, cast
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from custom_components.ghostbed.pyghostbed import (
    BedState,
    RawMessage,
    SideState,
    encode_frame,
)
from scripts import cloud_probe
from scripts.cloud_probe import (
    Bed,
    CloudError,
    Recorder,
    broker_host,
    command,
    describe,
    describe_status,
    nudge_left,
    status_topic,
)

SECRET = "not-to-be-shown"


def _status(params: dict[str, Any]) -> str:
    return "\n".join(describe_status(json.dumps({"params": params}).encode()))


def test_status_is_decoded() -> None:
    """Frames and named fields are shown."""
    frame = encode_frame(RawMessage(0x93, bytes((1, 1, 1, 1))))
    text = _status({"Ble": frame.hex(), "L_Temp": "80"})
    assert "Ble 93 01 01 01 01  SettingsMessage(" in text
    assert "L_Temp = '80'" in text


@pytest.mark.parametrize("key", ["devId", "mac", "wifi", "devMsg", "somethingNew"])
def test_other_fields_are_hidden(key: str) -> None:
    """Values of fields not known to be safe are not shown."""
    for value in (SECRET, {"a": SECRET}, [SECRET]):
        text = _status({key: value})
        assert key in text
        assert SECRET not in text


def test_broker_login_is_hidden() -> None:
    """The bed's own broker login is not shown."""
    frame = encode_frame(RawMessage(0x50, SECRET.encode()))
    text = _status({"Ble": frame.hex()})
    assert text.endswith(f"Ble 50 ({len(SECRET)} bytes not shown)")


@pytest.mark.parametrize("payload", [SECRET.encode(), b"\xff\xfe", b"1234", b"[1]"])
def test_unexpected_status(payload: bytes) -> None:
    """Anything else is described without its content."""
    (line,) = describe_status(payload)
    assert line.startswith("not ")
    assert SECRET not in line


def test_frame_alone() -> None:
    """A frame can be sent without JSON around it."""
    frame = encode_frame(RawMessage(0xF8, b"\x00"))
    (line,) = describe_status(frame.hex().encode())
    assert line.startswith("F8 00  FactoryResetMessage(")


def test_describe_hides_values() -> None:
    """Only names, types and lengths are shown."""
    text = describe({"token": SECRET, "id": 123456, "user": {"email": SECRET}})
    assert text == "{token: <15 characters>, id: <int>, user: {email: <15 characters>}}"


def test_broker_must_use_tls() -> None:
    """Only TLS brokers on the usual port are used."""
    assert broker_host("ssl://broker.example:8883") == "broker.example"
    assert broker_host("mqtts://broker.example") == "broker.example"
    for url in ("tcp://broker.example:1883", "ssl://broker.example:1883", ""):
        with pytest.raises(CloudError):
            broker_host(url)


def test_topics_have_no_wildcards() -> None:
    """Only one bed's own topic can be listened to."""
    assert status_topic("abc") == "device/ghost/abc"
    for bed_id in ("", "+", "#", "a/b"):
        with pytest.raises(CloudError):
            status_topic(bed_id)


def test_command() -> None:
    """A command has the bed, the time as the app sends it, and the fields."""
    now = datetime(2026, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=-7)))
    shifted = datetime(2026, 1, 1, 19, 4, tzinfo=UTC)
    assert command("abc", {"lTemp": "81"}, now) == {
        "devId": "abc",
        "deviceTime": str(int(shifted.timestamp())),
        "lTemp": "81",
    }


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"factory": "1"},
        {"lTemp": "80", "factory": "1"},
        {"lEnable": "1"},
        {"lTemp": "200"},
        {"lTemp": ""},
    ],
)
def test_command_refuses_the_rest(fields: dict[str, str]) -> None:
    """Nothing but targets and turning off can be sent."""
    with pytest.raises(CloudError):
        command("abc", fields, datetime.now(UTC))


class FakeBed:
    """A bed that turns a side on when its target is set, as a real one does."""

    def __init__(self, bed: Bed, power: tuple[bool, bool]) -> None:
        """Initialize the bed."""
        self.bed = bed
        self.targets = [80, 80]
        self.power = list(power)
        self.sent: list[dict[str, str]] = []
        self.deaf = False
        self.also_right = False
        self.fail_on: int | None = None

    def report(self) -> None:
        """Send a status."""
        climate = bytes(
            (*self.power, 70, self.targets[0], 70, self.targets[1], *bytes(6))
        )
        frame = encode_frame(RawMessage(0x93, bytes((1, 1, 1, 1))))
        self.bed.received(json.dumps({"params": {"Ble": frame.hex()}}).encode())
        frame = encode_frame(RawMessage(0xE7, climate))
        self.bed.received(json.dumps({"params": {"Ble": frame.hex()}}).encode())

    async def send(self, fields: dict[str, str]) -> None:
        """Handle a command."""
        self.sent.append(fields)
        if len(self.sent) == self.fail_on:
            raise CloudError("no")
        if self.deaf:
            return
        for key, value in fields.items():
            side = "lr".index(key[0])
            if key.endswith("Temp"):
                self.targets[side] = int(value)
                self.power[side] = True
                if self.also_right:
                    self.power[1] = True
            else:
                self.power[side] = False


async def _nudge(
    monkeypatch: pytest.MonkeyPatch, power: tuple[bool, bool], **options: Any
) -> tuple[FakeBed, bool]:
    for name, seconds in (("WAIT", 0.1), ("HOLD", 0.02), ("SETTLE", 0.02)):
        monkeypatch.setattr(cloud_probe, name, seconds)
    recorder = Recorder(None)
    fake = FakeBed(Bed(recorder), power)
    for name, value in options.items():
        setattr(fake, name, value)

    async def report() -> None:
        while True:
            fake.report()
            await asyncio.sleep(0.005)

    task = asyncio.create_task(report())
    try:
        return fake, await nudge_left(fake.bed, fake.send, recorder)
    finally:
        task.cancel()


@pytest.mark.parametrize("power", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("also_right", [False, True])
async def test_nudge_puts_everything_back(
    monkeypatch: pytest.MonkeyPatch, power: tuple[bool, bool], also_right: bool
) -> None:
    """Targets and power end as they were."""
    fake, passed = await _nudge(monkeypatch, power, also_right=also_right)
    assert passed
    assert fake.sent[:2] == [{"lTemp": "81"}, {"lTemp": "80"}]
    assert fake.targets == [80, 80]
    assert fake.power == list(power)


async def test_nudge_not_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the bed does not react, everything is still put back."""
    fake, passed = await _nudge(monkeypatch, (False, False), deaf=True)
    assert not passed
    off = [{"lEnable": "0"}, {"rEnable": "0"}]
    assert fake.sent == [{"lTemp": "81"}, {"lTemp": "80"}, *off]


@pytest.mark.parametrize("minutes", [0, 60])
async def test_nudge_refuses_a_boost(minutes: int) -> None:
    """Nothing is sent while a boost is on, also in its last minute."""
    recorder = Recorder(None)
    fake = FakeBed(Bed(recorder), (False, False))
    fake.bed.state = BedState(left=SideState(boost_remaining=minutes))
    task = asyncio.create_task(nudge_left(fake.bed, fake.send, recorder))
    await asyncio.sleep(0)
    fake.report()
    assert not await task
    assert fake.sent == []


async def test_failed_restore_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed command while putting things back is sent again."""
    fake, passed = await _nudge(monkeypatch, (False, False), fail_on=2)
    assert passed
    assert fake.targets == [80, 80]
    assert fake.power == [False, False]


async def test_interrupted_nudge_is_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopping the script part way still puts everything back."""
    monkeypatch.setattr(cloud_probe, "HOLD", 10)
    monkeypatch.setattr(cloud_probe, "SETTLE", 0.02)
    recorder = Recorder(None)
    fake = FakeBed(Bed(recorder), (False, False))
    task = asyncio.create_task(nudge_left(fake.bed, fake.send, recorder))
    for step in range(100):
        await asyncio.sleep(0.005)
        fake.report()
        if step == 10:
            assert fake.targets == [81, 80]
            task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.targets == [80, 80]
    assert fake.power == [False, False]


async def test_interrupted_restore_is_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopping the script while it puts things back does not stop that."""
    monkeypatch.setattr(cloud_probe, "HOLD", 0)
    monkeypatch.setattr(cloud_probe, "SETTLE", 0.05)
    recorder = Recorder(None)
    fake = FakeBed(Bed(recorder), (False, False))
    task = asyncio.create_task(nudge_left(fake.bed, fake.send, recorder))
    cancelled = False
    for _ in range(100):
        await asyncio.sleep(0.005)
        fake.report()
        if len(fake.sent) == 2 and not cancelled:
            assert fake.power == [True, False]
            cancelled = task.cancel()
    assert cancelled
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.targets == [80, 80]
    assert fake.power == [False, False]


async def test_interrupted_twice(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Stopping the restore as well says how the bed was."""
    monkeypatch.setattr(cloud_probe, "HOLD", 0)
    monkeypatch.setattr(cloud_probe, "SETTLE", 10)
    recorder = Recorder(None)
    fake = FakeBed(Bed(recorder), (False, False))
    task = asyncio.create_task(nudge_left(fake.bed, fake.send, recorder))
    while len(fake.sent) < 2:
        await asyncio.sleep(0.005)
        fake.report()
    for _ in range(2):
        task.cancel()
        await asyncio.sleep(0.005)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "CHECK THE BED: it was ((80, False)" in capsys.readouterr().out


async def test_server_messages_are_hidden(capsys: pytest.CaptureFixture[str]) -> None:
    """What was sent is not shown if the server repeats it."""
    email = "someone@example.com"
    reply = {"code": 500, "message": f"{email} {SECRET} 654321 is wrong"}
    response = Mock(status=200, json=AsyncMock(return_value=reply))
    session = MagicMock()
    session.post.return_value.__aenter__.return_value = response
    api = cloud_probe.Api(session, Recorder(None), email)
    with pytest.raises(CloudError) as err:
        await api.sign_in(SECRET, "654321")
    for text in (str(err.value), capsys.readouterr().out):
        assert "<email> <hidden> <hidden> is wrong" in text


def test_failed_recording_is_not_fatal(capsys: pytest.CaptureFixture[str]) -> None:
    """A full disk stops the recording, but not the script."""
    file = Mock(write=Mock(side_effect=OSError))
    recorder = Recorder(cast(TextIO, file))
    recorder.log("a", "first")
    recorder.log("a", "second")
    assert file.write.call_count == 1
    output = capsys.readouterr().out
    assert "Recording stopped: OSError" in output
    assert "second" in output
    with patch("builtins.print", side_effect=BrokenPipeError):
        recorder.log("a", "third")


@pytest.mark.parametrize("problem", ["connect", "subscribe", "disconnect", None])
async def test_broker_problems_are_noticed(problem: str | None) -> None:
    """Being refused or disconnected is a failure."""
    bad, good = Mock(is_failure=True), Mock(is_failure=False)
    login = {"brokerUrl": "ssl://broker.example:8883", "clientId": "c"}
    login |= {"username": "u", "password": "p"}
    failed = asyncio.Event()
    with patch("scripts.cloud_probe.mqtt.Client"):
        client = await cloud_probe._connect(login, {}, Recorder(None), failed)
    connected, subscribed = cast(Any, client.on_connect), cast(Any, client.on_subscribe)
    connected(client, None, None, bad if problem == "connect" else good)
    subscribed(client, None, 1, [good, bad if problem == "subscribe" else good])
    if problem == "disconnect":
        cast(Any, client.on_disconnect)(client, None, None, good)
    await asyncio.sleep(0)
    assert failed.is_set() is (problem is not None)
