"""Test the sleep reports."""

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_EMAIL,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.ghostbed.const import CONF_REFRESH_TOKEN
from custom_components.ghostbed.pyghostbed import GhostBedError, Side
from custom_components.ghostbed.pyghostbed.sleep import (
    DEFAULT_WINDOW,
    SleepReport,
    windows_from_reply,
)
from tests.common import MockConfigEntry, async_fire_time_changed

from .fake_cloud import BED, EMAIL, FakeCloud

SCORE = "sensor.bed_left_side_sleep_score"


def _report(evening: str, morning: str, **changes: Any) -> dict[str, Any]:
    """Return a report as the cloud sends it, for a night of eight hours in bed."""
    return {
        "type": 1,
        "macId": BED["devId"],
        "reportTime": evening,
        "sleepWindow": f"{evening} 22:00~{morning} 07:00",
        "sleepScore": 82,
        "sleepDuration": "7h 30m",
        "sleepAge": 40,
        "sleepEfficiency": 94,
        "sleepDeepProp": 20,
        "sleepLightProp": 55,
        "sleepDreamProp": 25,
        "heartRateList": [61, 60],
        "respiratoryRateList": [15, 14],
        "aveHeartRate": 61,
        "aveRespiratoryRate": 15,
        "onbedTime": "8h",
        "sleepWakeTime": "18m",
        "awakeningTime": 2,
        "sleepFallAsleep": 12,
        "sleepGoTime": f"{evening} 22:45:00",
        "wakeTime": f"{morning} 06:45:00",
        "timeline": None,
        "quality": None,
        **changes,
    }


def _empty(evening: str, morning: str) -> dict[str, Any]:
    """Return the report of a night when nobody slept."""
    zeros = ("sleepScore", "sleepAge", "sleepEfficiency", "awakeningTime")
    texts = ("sleepDuration", "onbedTime", "sleepWakeTime", "sleepGoTime", "wakeTime")
    return _report(
        evening,
        morning,
        **dict.fromkeys(zeros, 0),
        **dict.fromkeys(texts, "0"),
        sleepFallAsleep=None,
    )


TUESDAY = ("2027-01-05", "2027-01-06")
WEDNESDAY = ("2027-01-06", "2027-01-07")


@pytest.fixture
async def account(
    hass: HomeAssistant, cloud: FakeCloud, freezer: FrozenDateTimeFactory
) -> MockConfigEntry:
    """Return an entry with an account, on a Thursday at eight in the morning."""
    await hass.config.async_set_time_zone("America/Denver")
    freezer.move_to("2027-01-07 15:00:00+00:00")
    entry = MockConfigEntry(
        domain="ghostbed",
        title="Bed",
        unique_id="00:00:5E:00:53:01",
        data={
            "address": "00:00:5E:00:53:01",
            "local_name": BED["bluetoothName"],
            CONF_DEVICE_ID: BED["devId"],
            CONF_EMAIL: EMAIL,
            CONF_REFRESH_TOKEN: cloud.issue(),
        },
        options={"connection": "wifi_only"},
    )
    entry.add_to_hass(hass)
    return entry


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, **time: int
) -> None:
    freezer.tick(timedelta(**time))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def _state(hass: HomeAssistant, entity_id: str = SCORE) -> str:
    state = hass.states.get(entity_id)
    assert state, entity_id
    return state.state


async def test_sensors(
    hass: HomeAssistant, cloud: FakeCloud, account: MockConfigEntry
) -> None:
    """Last night's report is shown for each side."""
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY)
    cloud.reports[2, WEDNESDAY[0]] = _empty(*WEDNESDAY)
    await _set_up(hass, account)
    for name, expected in {
        "sleep_score": "82",
        "sleep_age": "40",
        "sleep_efficiency": "94",
        "deep_sleep": "20",
        "light_sleep": "55",
        "rem_sleep": "25",
        "wake_ups": "2",
        "average_heart_rate": "61",
        "average_breathing_rate": "15",
        "time_asleep": "7.5",
        "time_in_bed": "8.0",
        "time_awake": "18",
        "time_to_fall_asleep": "12",
        "bedtime": "2027-01-07T05:45:00+00:00",
        "wake_time": "2027-01-07T13:45:00+00:00",
    }.items():
        state = _state(hass, f"sensor.bed_left_side_{name}")
        if name not in ("bedtime", "wake_time"):
            assert float(state) == float(expected), name
        else:
            assert state == expected
        assert _state(hass, f"sensor.bed_right_side_{name}") == STATE_UNKNOWN


async def test_log(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The log says which report is shown, without how anybody slept."""
    caplog.set_level("DEBUG", "custom_components.ghostbed.sleep")
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY)
    cloud.reports[2, WEDNESDAY[0]] = _empty(*WEDNESDAY)
    await _set_up(hass, account)
    assert "left side, 2027-01-07: there is no report" in caplog.text
    assert "left side, 2027-01-06: this report is shown" in caplog.text
    assert "right side, 2027-01-06: there is no sleep yet" in caplog.text


async def test_time_asleep_precision(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Rounding hours for display changes them by less than a minute."""
    await _set_up(hass, account)
    for name in ("time_asleep", "time_in_bed"):
        entity = entity_registry.async_get(f"sensor.bed_left_side_{name}")
        assert entity
        assert entity.options["sensor"]["suggested_display_precision"] == 2


async def test_night_has_to_end(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The night before stays until the last one has ended."""
    freezer.move_to("2027-01-07 12:00:00+00:00")  # Five in the morning.
    cloud.reports[1, TUESDAY[0]] = _report(*TUESDAY, sleepScore=70)
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY, sleepScore=30)
    await _set_up(hass, account)
    assert _state(hass) == "70"
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY)
    await _wait(hass, freezer, hours=2, minutes=1)
    assert _state(hass) == "82"


async def test_nobody_slept(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A night without sleep does not show an older one all day."""
    cloud.reports[1, TUESDAY[0]] = _report(*TUESDAY, sleepScore=70)
    cloud.reports[1, WEDNESDAY[0]] = _empty(*WEDNESDAY)
    await _set_up(hass, account)
    assert _state(hass) == "70"  # The report could still be on its way.
    await _wait(hass, freezer, hours=6)
    assert _state(hass) == "70"
    await _wait(hass, freezer, hours=2)
    assert _state(hass) == STATE_UNKNOWN


async def test_nobody_slept_in_a_long_window(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The night before is also found if two are yet to end."""
    freezer.move_to("2027-01-08 07:30:00+00:00")  # Half past midnight.
    for evening, morning in (TUESDAY, WEDNESDAY):
        window = f"{evening} 23:00~{morning} 18:30"
        cloud.reports[1, evening] = _empty(evening, morning) | {"sleepWindow": window}
    cloud.reports[1, TUESDAY[0]]["sleepDuration"] = "7h 30m"
    cloud.reports[1, TUESDAY[0]]["sleepScore"] = 70
    await _set_up(hass, account)
    assert _state(hass) == "70"


async def test_sleeping_in_the_day(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A window can start and end on the same day."""
    today = WEDNESDAY[1]
    for day, score in ((TUESDAY[1], 70), (today, 30)):
        window = f"{day} 07:30~{day} 16:00"
        cloud.reports[1, day] = _report(day, day, sleepWindow=window, sleepScore=score)
    await _set_up(hass, account)
    assert _state(hass) == "70"
    cloud.reports[1, today]["sleepScore"] = 82
    await _wait(hass, freezer, hours=8, minutes=1)
    assert _state(hass) == "82"


async def test_cloud_offline(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Last night's values stay while the cloud and the bed cannot be reached."""
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY)
    await _set_up(hass, account)
    cloud.online = False
    cloud.drop_connection()
    await _wait(hass, freezer, minutes=31)
    assert _state(hass, "climate.bed_left_side") == STATE_UNAVAILABLE
    assert _state(hass) == "82"


async def test_no_reports_yet(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The bed works without the reports, which are asked for again."""
    cloud.reports_fail = True
    await _set_up(hass, account)
    assert _state(hass) == STATE_UNAVAILABLE
    assert _state(hass, "climate.bed_left_side") == "off"
    cloud.reports_fail = False
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY)
    await _wait(hass, freezer, minutes=31)
    assert _state(hass) == "82"


async def test_signed_out(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Being signed out asks the user to sign in again."""
    await _set_up(hass, account)
    cloud.sign_out()
    await _wait(hass, freezer, hours=2)
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH


async def _set_time(hass: HomeAssistant, entity_id: str, time: str) -> None:
    await hass.services.async_call(
        "time", "set_value", {"entity_id": entity_id, "time": time}, blocking=True
    )


async def test_window(
    hass: HomeAssistant,
    cloud: FakeCloud,
    account: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The sleep window can be changed, which changes the report."""
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY, sleepScore=60)
    await _set_up(hass, account)
    window = "time.bed_{}_side_sleep_window_{}"
    assert _state(hass, window.format("left", "start")) == "22:00:00"
    assert _state(hass, window.format("left", "end")) == "07:00:00"
    assert _state(hass, window.format("right", "start")) == "23:15:00"
    assert _state(hass, window.format("right", "end")) == "08:00:00"

    # Changes in the app since then are kept.
    assert cloud.window
    cloud.window["rUpBed"] = "09:00"
    cloud.reports[1, WEDNESDAY[0]] = _report(*WEDNESDAY)
    await _set_time(hass, window.format("left", "end"), "07:45:00")
    await _set_time(hass, window.format("left", "start"), "00:00:00")
    assert cloud.window == {
        **{"lInBed": "00:00", "lUpBed": "07:45"},
        **{"rInBed": "23:15", "rUpBed": "09:00"},
    }
    assert _state(hass, window.format("left", "start")) == "00:00:00"
    assert _state(hass, window.format("left", "end")) == "07:45:00"
    assert _state(hass, window.format("right", "end")) == "09:00:00"
    await _wait(hass, freezer, seconds=30)
    assert _state(hass) == "82"

    cloud.reports_fail = True
    with pytest.raises(HomeAssistantError):
        await _set_time(hass, window.format("left", "end"), "08:00:00")
    assert _state(hass, window.format("left", "end")) == "07:45:00"


def test_odd_windows() -> None:
    """A window that was never set is the app's, and other replies are refused."""
    assert windows_from_reply(None) == dict.fromkeys(Side, DEFAULT_WINDOW)
    replies: list[Any] = [[], {"lInBed": "x"}, {"rUpBed": 7}]
    for reply in replies:
        with pytest.raises(GhostBedError):
            windows_from_reply(reply)


async def test_no_account(hass: HomeAssistant, setup: MockConfigEntry) -> None:
    """There are no sleep sensors without an account."""
    assert hass.states.get("sensor.bed_left_side_heart_rate")
    assert not hass.states.get(SCORE)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [("6h 15m", 375), ("8h", 480), ("10m", 10), ("10", 10), ("", None), ("x", None)],
)
def test_durations(text: str, minutes: int | None) -> None:
    """Durations are read as the app shows them."""
    report = SleepReport.from_reply(_report(*WEDNESDAY, onbedTime=text))
    assert report and report.time_in_bed == minutes


def test_odd_replies() -> None:
    """Missing values are unknown, and other replies are refused."""
    assert SleepReport.from_reply(None) is None
    report = SleepReport.from_reply({})
    assert report and report.time_asleep is None
    report = SleepReport.from_reply({"sleepDuration": "7h", "sleepScore": "x"})
    assert report and report.time_asleep == 420
    assert (report.score, report.bedtime, report.window_end) == (None, None, None)
    with pytest.raises(GhostBedError):
        SleepReport.from_reply([])
