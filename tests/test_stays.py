"""Test measuring how long somebody is in bed."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from custom_components.ghostbed.pyghostbed import SideState
from custom_components.ghostbed.stays import Stay, StayTracker
from tests.common import MockConfigEntry, async_fire_time_changed
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise

IN_BED = SideState(heart_rate=60, breathing_rate=15, in_bed=True)
OUT = SideState(in_bed=False)


class Night:
    """Reports to a tracker every minute, as the integration does."""

    def __init__(self) -> None:
        """Start in the evening."""
        self.tracker = StayTracker()
        self.now = datetime(2027, 1, 6, 22, tzinfo=UTC)

    def __call__(self, side: SideState | None, minutes: int) -> Stay | None:
        """Let time pass and return the last stay."""
        for _ in range(minutes):
            self.tracker.update(self.now, side)
            self.now += timedelta(minutes=1)
        self.tracker.update(self.now, side)
        return self.tracker.last


@pytest.fixture
def night() -> Night:
    """Return a night that is yet to start."""
    return Night()


def test_night(night: Night) -> None:
    """Getting up shows the night so far, without the breaks."""
    assert night(OUT, 30) is None
    assert night(IN_BED, 240) is None
    assert night(OUT, 5) == Stay(240, 60, 15)
    assert night(SideState(heart_rate=50, in_bed=True), 240) == Stay(240, 60, 15)
    assert night(OUT, 600) == Stay(480, 55, 15)


def test_short_stays(night: Night) -> None:
    """A nap does not count, nor does it replace or lengthen the night."""
    night(IN_BED, 240)
    night(OUT, 300)
    night(IN_BED, 100)
    assert night(OUT, 120) == Stay(240, 60, 15)
    night(IN_BED, 200)
    assert night(OUT, 1) == Stay(200, 60, 15)


@pytest.mark.parametrize(
    ("lost", "expected"),
    [
        pytest.param(5, 405, id="moment"),
        pytest.param(30, 400, id="while"),
        pytest.param(90, 200, id="long"),
    ],
)
def test_connection_lost(night: Night, lost: int, expected: int) -> None:
    """Only a short loss counts as being in bed, and a long one ends the stay."""
    night(IN_BED, 200)
    night(None, lost)
    if lost == 90:
        assert night(IN_BED, 0) == Stay(200, 60, 15)
    night(IN_BED, 200)
    assert night(OUT, 1) == Stay(expected, 60, 15)


def test_got_up_while_not_connected(night: Night) -> None:
    """The night is shown once it is known that nobody is in bed."""
    night(IN_BED, 200)
    assert night(None, 300) is None
    assert night(OUT, 1) == Stay(200, 60, 15)


def test_silence(night: Night) -> None:
    """Hours without any report, such as in a paused computer, do not count."""
    night(IN_BED, 200)
    night.now += timedelta(hours=5)
    assert night(OUT, 1) == Stay(200, 60, 15)


@pytest.mark.parametrize("side", [IN_BED, OUT, None])
def test_storing(night: Night, side: SideState | None) -> None:
    """A tracker continues from what was stored."""
    night(IN_BED, 200)
    night(OUT, 2)
    night(IN_BED, 60)
    night(side, 1)
    night.tracker = StayTracker.from_dict(night.tracker.as_dict())
    night(IN_BED, 60)
    stay = night(OUT, 1)
    assert stay and 320 <= stay.minutes <= 322


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int
) -> None:
    for _ in range(minutes // 5):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


def _states(hass: HomeAssistant) -> list[str]:
    names = ("time_in_bed", "average_heart_rate", "average_breathing_rate")
    ids = ["binary_sensor.bed_left_side_in_bed"]
    ids += [f"sensor.bed_left_side_measured_{name}" for name in names]
    return [state.state for entity in ids if (state := hass.states.get(entity))]


async def test_entities(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """The sensors work without an account, and a restart does not end the night."""

    async def report(heart_rate: int, breathing_rate: int) -> None:
        bed.left.heart_rate, bed.left.breathing_rate = heart_rate, breathing_rate
        bed.report()
        await hass.async_block_till_done()

    unknown = [STATE_UNKNOWN] * 3
    assert _states(hass) == ["off", *unknown]
    await report(58, 14)
    await _wait(hass, freezer, 120)
    assert _states(hass) == ["on", *unknown]

    advertise(hass, bed)
    await hass.config_entries.async_reload(setup.entry_id)
    await hass.async_block_till_done()
    assert _states(hass) == ["on", *unknown]
    await _wait(hass, freezer, 120)
    await report(0, 0)
    assert _states(hass) == ["off", "4.0", "58", "14"]

    bed.available = False
    bed.drop_connection()
    await hass.async_block_till_done()
    assert _states(hass) == [STATE_UNAVAILABLE, "4.0", "58", "14"]

    key = f"ghostbed.{setup.entry_id}"
    assert key in hass_storage
    await hass.config_entries.async_remove(setup.entry_id)
    assert key not in hass_storage


async def test_disconnects_without_saving(
    bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """The bed is disconnected even if the time in bed cannot be saved."""
    assert bed.connected
    with (
        patch.object(Store, "async_save", side_effect=OSError),
        pytest.raises(OSError),
    ):
        await setup.runtime_data.async_shutdown()
    assert not bed.connected
