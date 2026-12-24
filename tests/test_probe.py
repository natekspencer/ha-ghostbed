"""Test that the Bluetooth probe puts the bed back as it was."""

import asyncio
from collections.abc import Callable
from dataclasses import replace

import pytest
from bleak.exc import BleakError

from custom_components.ghostbed.pyghostbed import (
    BedState,
    RawMessage,
    SideState,
    TemperatureUnit,
    commands,
)
from custom_components.ghostbed.pyghostbed.const import Code
from scripts import probe

FAHRENHEIT, CELSIUS = TemperatureUnit.FAHRENHEIT, TemperatureUnit.CELSIUS


class FakeBed:
    """A bed on which setting a target turns the side on, as on a real one."""

    def __init__(self) -> None:
        """Initialize the bed, with both sides off."""
        side = SideState(target_temperature=80, power=False)
        self.state = BedState(unit=FAHRENHEIT, left=side, right=side)
        self.reports = 0
        self.climate_reports = 0
        self.silent = False
        self.drift = 0
        self.converts: tuple[str, ...] = ("left", "right")
        self.error: Exception = BleakError("no")
        self.fail: Callable[[RawMessage], bool] = lambda _: False

    def _side(self, name: str, **changes: object) -> None:
        side = replace(getattr(self.state, name), **changes)
        self.state = replace(self.state, **{name: side})

    async def send(self, message: RawMessage) -> None:
        """Handle a command."""
        if self.fail(message):
            raise self.error
        payload = message.payload
        match message.code:
            case Code.TEMPERATURE:
                name = "left" if payload[0] == 0 else "right"
                self._side(name, target_temperature=payload[1], power=True)
            case Code.POWER:
                for name, value in zip(("left", "right"), payload, strict=True):
                    if value != 0xFF:
                        self._side(name, power=bool(value))
            case Code.SETTINGS if payload[1] == 0xFF:
                self.climate_reports += not self.silent
            case Code.SETTINGS:
                unit = TemperatureUnit(payload[1])
                self.state = replace(self.state, unit=unit)
                self.reports += 1
                for name in self.converts:
                    target = 26 if unit is CELSIUS else 80 + self.drift
                    self._side(name, target_temperature=target)

    def count(self, code: Code) -> int:
        """Count the reports. One of the climate follows a request, unless silent."""
        return self.reports if code is Code.SETTINGS else self.climate_reports

    async def nudge(self, side: str = "left") -> bool:
        """Run the target test."""
        return await probe._nudge(
            side, self.send, self.wait_for, lambda: self.state, self.count
        )

    async def wait_for(self, _: str, test: Callable[[BedState], bool]) -> bool:
        """Check the state, which is always current."""
        return test(self.state)

    async def switch_unit(self) -> bool:
        """Run the unit test."""
        return await probe._switch_unit(
            self.send, self.wait_for, lambda: self.state, self.count
        )


@pytest.fixture
def bed(monkeypatch: pytest.MonkeyPatch) -> FakeBed:
    """Return a fake bed, without the pauses."""
    monkeypatch.setattr(probe, "_HOLD_SECONDS", 0)
    monkeypatch.setattr(probe, "_SETTLE_SECONDS", 0)
    return FakeBed()


@pytest.mark.parametrize("side", ["left", "right"])
async def test_nudge(bed: FakeBed, side: str) -> None:
    """The side is off again after changing its target."""
    before = bed.state
    assert await bed.nudge(side)
    assert bed.state == before


async def test_missed_report_of_power(bed: FakeBed) -> None:
    """A side that was off is turned off, also if it was never seen to be on."""
    sent = []

    async def send(message: RawMessage) -> None:
        sent.append(message)
        await bed.send(message)
        bed.state = replace(bed.state, left=replace(bed.state.left, power=False))

    nudge = probe._nudge("left", send, bed.wait_for, lambda: bed.state, bed.count)
    assert await nudge
    assert commands.set_power(left=False) in sent


async def test_restore_needs_a_new_report(
    bed: FakeBed, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the bed reported before the restore does not confirm it."""
    bed.silent = True
    bed.climate_reports = 1
    assert not await bed.nudge()
    assert "CHECK THE BED" in capsys.readouterr().out


@pytest.mark.parametrize("drift", [0, 1])
async def test_switch_unit(bed: FakeBed, drift: int) -> None:
    """A target that comes back different is corrected, and the side is off."""
    before = bed.state
    bed.drift = drift
    assert await bed.switch_unit()
    assert bed.state == before


async def test_only_one_target_converts(bed: FakeBed) -> None:
    """Both targets have to change with the unit."""
    before = bed.state
    bed.converts = ("left",)
    assert not await bed.switch_unit()
    assert bed.state == before


@pytest.mark.parametrize("error", [BleakError("no"), RuntimeError("backend")])
async def test_restore_fails(
    bed: FakeBed, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    """If the unit cannot be put back, the user is told."""
    bed.error = error
    bed.fail = lambda message: bed.reports == 1
    assert not await bed.switch_unit()
    output = capsys.readouterr().out
    assert "FAILED to send 93" in output
    assert "CHECK THE BED: unit FAHRENHEIT" in output
    assert "targets (80, 80), power [False, False]" in output


async def test_interrupted(bed: FakeBed, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopping the script still puts the bed back."""
    before = bed.state
    monkeypatch.setattr(probe, "_HOLD_SECONDS", 10)
    task = asyncio.create_task(bed.switch_unit())
    await asyncio.sleep(0.01)
    assert bed.state.unit is CELSIUS
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bed.state == before


async def test_interrupted_while_restoring(
    bed: FakeBed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopping the script while it puts the bed back does not stop that."""
    before = bed.state
    monkeypatch.setattr(probe, "_SETTLE_SECONDS", 0.02)
    task = asyncio.create_task(bed.nudge())
    await asyncio.sleep(0.01)
    assert bed.state.left.power
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bed.state == before


async def test_other_side_is_left_alone(bed: FakeBed) -> None:
    """Changes to the other side during a nudge are kept, also if new."""
    unknown = SideState()
    bed.state = replace(bed.state, right=unknown)
    changed = SideState(target_temperature=75, power=True)

    async def send(message: RawMessage) -> None:
        await bed.send(message)
        bed.state = replace(bed.state, right=changed)

    left = bed.state.left
    assert await probe._nudge("left", send, bed.wait_for, lambda: bed.state, bed.count)
    assert (bed.state.left, bed.state.right) == (left, changed)


async def test_unknown_power(bed: FakeBed) -> None:
    """Nothing is changed if the power could not be put back."""
    unknown = SideState(target_temperature=80)
    bed.state = before = replace(bed.state, left=unknown)
    assert not await bed.nudge()
    assert not await bed.switch_unit()
    assert bed.state == before


async def test_interrupted_twice(
    bed: FakeBed, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Giving up on the restore as well says so."""
    monkeypatch.setattr(probe, "_SETTLE_SECONDS", 10)
    task = asyncio.create_task(bed.nudge())
    for _ in range(2):
        await asyncio.sleep(0.01)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "CHECK THE BED" in capsys.readouterr().out
