"""Test that the check of a real bed notices problems and puts things back."""

import asyncio
import io
import json
from collections.abc import Callable
from typing import Any, cast

import pytest

from custom_components.ghostbed.pyghostbed import (
    BedState,
    GhostBedConnectionError,
    RawMessage,
    encode_frame,
)
from custom_components.ghostbed.pyghostbed.cloud import BrokerLogin, GhostBedCloud
from custom_components.ghostbed.pyghostbed.cloud_client import GhostBedCloudClient
from scripts import cloud_check
from scripts.cloud_check import Check, describe_payload, differences, recording
from scripts.cloud_probe import Recorder

START = {
    "quiet": 1,
    **{f"{side}Enable": 0 for side in "lr"},
    **{f"{side}Temp": 80 for side in "lr"},
    **{f"{side}Run": 0 for side in "lr"},
    **{f"{side}WorkTime": 0 for side in "lr"},
    **{f"{side}BoostEn": 0 for side in "lr"},
    **{f"{side}BoostLeft": 0 for side in "lr"},
}


class FakeBed:
    """A cloud with a bed, on which most commands turn a side on."""

    def __init__(self) -> None:
        """Initialize the bed."""
        self.values = dict(START)
        self.ignored: set[str] = set()
        self.sent: list[dict[str, str]] = []
        self.hook: Callable[[dict[str, str]], None] = lambda _: None
        self._received: Callable[[bytes], None] | None = None

    async def broker_login(self) -> BrokerLogin:
        """Return a broker login."""
        return BrokerLogin("broker.example", "client", "user", "password")

    async def subscribe(
        self,
        _: BrokerLogin,
        __: str,
        received: Callable[[bytes], None],
        ___: Callable[[], None],
    ) -> FakeBed:
        """Subscribe to the bed."""
        self._received = received
        self._report()
        return self

    async def close(self) -> None:
        """End the subscription."""

    async def set_parameters(self, _: str, fields: dict[str, str]) -> None:
        """Handle a command."""
        del fields["deviceTime"]
        self.sent.append(fields)
        self.hook(fields)
        for key, value in fields.items():
            if key in self.ignored:
                continue
            self.values[key] = int(value)
            if key != "quiet" and not key.endswith("Enable"):
                self.values[f"{key[0]}Enable"] = 1
        assert self._received
        self._received(b'{"cmd": "setting"}')
        self._report()

    def _report(self) -> None:
        v = self.values
        frame = encode_frame(
            RawMessage(0x93, bytes((v["quiet"], 1, 1, 1))),
            RawMessage(
                0xE7,
                bytes((v["lEnable"], v["rEnable"], 70, v["lTemp"], 70, v["rTemp"]))
                + bytes(6),
            ),
            RawMessage(0xF4, bytes((v["lRun"], v["rRun"]))),
            RawMessage(0xED, v["lWorkTime"].to_bytes(2) + v["rWorkTime"].to_bytes(2)),
            RawMessage(
                0xF7,
                bytes((v["lBoostEn"],))
                + v["lBoostLeft"].to_bytes(2)
                + bytes((v["rBoostEn"],))
                + v["rBoostLeft"].to_bytes(2),
            ),
        )
        payload = json.dumps({"params": {"Ble": frame.hex()}}).encode()
        assert self._received
        asyncio.get_running_loop().call_later(0.001, self._received, payload)


@pytest.fixture
def bed(monkeypatch: pytest.MonkeyPatch) -> FakeBed:
    """Return a fake bed, and make the check fast."""
    for name, seconds in (("WAIT", 0.1), ("PAUSE", 0.005), ("SETTLE", 0.01)):
        monkeypatch.setattr(cloud_check, name, seconds)
    return FakeBed()


async def _check(bed: FakeBed) -> tuple[Check, GhostBedCloudClient]:
    client = GhostBedCloudClient(
        cast(GhostBedCloud, bed), "bed1", subscriber=bed.subscribe
    )
    await client.connect()
    return Check(client, Recorder(None)), client


async def test_all_pass(bed: FakeBed) -> None:
    """Every command is tried, and the bed ends as it was."""
    check, client = await _check(bed)
    assert await check.run()
    assert list(check.results) == [
        "sounds off",
        "left on",
        "left target 81, try 1",
        "left target 81, try 2",
        "left target 81, try 3",
        "left response GENTLE",
        "left timer 30 minutes",
        "left boost 60 minutes",
        "everything as before",
    ]
    assert bed.values == START
    assert not [key for sent in bed.sent for key in sent if key.startswith("r")]
    await client.disconnect()


@pytest.mark.parametrize(
    ("field", "failed"),
    [
        ("quiet", "sounds off"),
        ("lRun", "left response GENTLE"),
        ("lWorkTime", "left timer 30 minutes"),
        ("lBoostLeft", "left boost 60 minutes"),
    ],
)
async def test_ignored_command(bed: FakeBed, field: str, failed: str) -> None:
    """A command that does nothing fails, and the others are still tried."""
    bed.ignored.add(field)
    check, client = await _check(bed)
    assert not await check.run()
    assert [name for name, passed in check.results.items() if not passed] == [failed]
    assert snapshot_is_start(bed)
    await client.disconnect()


def snapshot_is_start(bed: FakeBed) -> bool:
    """Return whether nothing that matters is left changed."""
    return {**bed.values, "lBoostLeft": 0} == START


async def test_right_side_changes(bed: FakeBed) -> None:
    """Turning the right side on by accident is noticed and undone."""

    def hook(fields: dict[str, str]) -> None:
        if fields.get("lBoostEn") == "1":
            bed.values["rEnable"] = 1

    bed.hook = hook
    check, client = await _check(bed)
    assert not await check.run()
    assert not check.results["left boost 60 minutes"]
    assert check.results["everything as before"]
    assert bed.values == START
    await client.disconnect()


async def test_failed_undo(bed: FakeBed) -> None:
    """If undoing fails, it is done again at the end."""
    failures = [True]

    def hook(fields: dict[str, str]) -> None:
        if fields.get("lWorkTime") == "0" and failures:
            failures.clear()
            raise GhostBedConnectionError("no")

    bed.hook = hook
    check, client = await _check(bed)
    assert not await check.run()
    assert check.results["everything as before"]
    assert bed.values == START
    await client.disconnect()


async def test_interrupted(bed: FakeBed) -> None:
    """Stopping part way puts back what was tried."""
    reached = asyncio.Event()

    def hook(fields: dict[str, str]) -> None:
        if fields.get("lWorkTime") == "30":
            reached.set()

    bed.hook = hook
    check, client = await _check(bed)
    task = asyncio.create_task(check.run())
    await reached.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bed.values == START
    await client.disconnect()


async def test_interrupted_while_restoring(bed: FakeBed) -> None:
    """Stopping while putting things back does not stop that."""
    restoring = asyncio.Event()

    def hook(_: dict[str, str]) -> None:
        if len(check.results) == 8:  # All steps are done.
            restoring.set()

    check, client = await _check(bed)
    bed.hook = hook
    task = asyncio.create_task(check.run())
    await restoring.wait()
    assert bed.values["lEnable"] == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bed.values == START
    await client.disconnect()


@pytest.mark.parametrize("field", ["lEnable", "rEnable", "rWorkTime", "lBoost"])
async def test_not_while_in_use(bed: FakeBed, field: str) -> None:
    """Nothing is sent if a side is on."""
    if field == "lBoost":
        bed.values |= {"lBoostEn": 1, "lBoostLeft": 0}  # Its last minute.
    else:
        bed.values[field] = 1
    check, client = await _check(bed)
    assert not await check.run()
    assert not bed.sent
    await client.disconnect()


@pytest.mark.parametrize(("field", "value"), [("lTemp", 105), ("lRun", 9)])
async def test_not_if_it_cannot_be_put_back(
    bed: FakeBed, field: str, value: int
) -> None:
    """Nothing is sent if the bed has a value that cannot be set."""
    bed.values[field] = value
    check, client = await _check(bed)
    assert not await check.run()
    assert not bed.sent
    await client.disconnect()


async def test_undone_to_something_else(bed: FakeBed) -> None:
    """Changing to any other value does not count as undone."""
    tries: list[dict[str, str]] = []

    def hook(fields: dict[str, str]) -> None:
        if fields.get("lRun") == "0" and not tries:
            tries.append(fields)
            fields["lRun"] = "2"

    bed.hook = hook
    check, client = await _check(bed)
    assert not await check.run()
    assert not check.results["left response GENTLE"]
    assert check.results["everything as before"]
    await client.disconnect()


async def test_restore_needs_new_reports(bed: FakeBed) -> None:
    """If the bed cannot be reached at the end, it is not called restored."""
    check, client = await _check(bed)
    connect = client.connect

    async def refused() -> None:
        raise GhostBedConnectionError("no")

    client.connect = refused  # type: ignore[method-assign]
    assert not await check.run()
    assert not check.results["everything as before"]
    client.connect = connect  # type: ignore[method-assign]
    await client.disconnect()


def test_differences_hide_health_data() -> None:
    """Heart and breathing rates are not recorded."""
    old, new = BedState(), BedState()
    changes: dict[str, Any] = {"heart_rate": 60, "breathing_rate": 15, "power": True}
    for name, value in changes.items():
        object.__setattr__(new.left, name, value)
    assert differences(old, new) == ["left power: None -> True"]


@pytest.mark.parametrize(
    ("payload", "text"),
    [
        (
            b'{"cmd": "setting", "code": "secret"}',
            "acknowledged 'setting'",
        ),
        (b'{"cmd": "lz_sleep_raw", "id": "secret"}', "cmd 'lz_sleep_raw'"),
        (b"[]", "not an object"),
        (b"\xff", "not JSON"),
    ],
)
def test_describe_payload(payload: bytes, text: str) -> None:
    """Only the kind of a message is recorded."""
    assert describe_payload(payload) == text


async def test_arrivals_are_recorded(bed: FakeBed) -> None:
    """Each report is recorded, and still reaches the client."""
    file = io.StringIO()
    client = GhostBedCloudClient(
        cast(GhostBedCloud, bed),
        "bed1",
        subscriber=recording(bed.subscribe, Recorder(file)),
    )
    await client.connect()
    assert client.state.left.target_temperature == 80
    assert "report, 5 messages" in file.getvalue()
    await client.disconnect()


async def test_unseen_change_is_not_called_undone(bed: FakeBed) -> None:
    """A change that never showed is undone, but that is not reported as OK."""
    bed.ignored.add("lTemp")
    file = io.StringIO()
    client = GhostBedCloudClient(
        cast(GhostBedCloud, bed), "bed1", subscriber=bed.subscribe
    )
    await client.connect()
    assert not await Check(client, Recorder(file)).run()
    assert {"lTemp": "80"} in bed.sent
    assert "OK: undo left target" not in file.getvalue()
    await client.disconnect()
