"""Tests for what helps users find out what is wrong: the log and diagnostics."""

import logging

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, CONF_EMAIL
from homeassistant.core import HomeAssistant

from custom_components.ghostbed.const import CONF_REFRESH_TOKEN
from tests.common import (
    ClientSessionGenerator,
    MockConfigEntry,
    get_diagnostics_for_config_entry,
)
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise
from .fake_cloud import BED, EMAIL, FakeCloud


@pytest.fixture(autouse=True)
def log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    """Turn on debug logging as a user does, for the integration only."""
    caplog.set_level(logging.WARNING)
    caplog.set_level(logging.DEBUG, "custom_components.ghostbed")
    return caplog


async def test_log(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    log: pytest.LogCaptureFixture,
) -> None:
    """The log says what happens in words, without messages or vital signs."""
    bed.left.heart_rate = 57
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert "Bed: connected over bluetooth in " in log.text
    assert "left heart rate: reading" in log.text
    assert "57" not in "".join(
        r.getMessage() for r in log.records if "heart" in r.getMessage()
    )
    assert "Received" not in log.text
    assert "Sending" not in log.text

    log.clear()
    bed.left.target_temperature += 2
    bed.report()
    await hass.async_block_till_done()
    assert "Bed: left target temperature 70 → 72 °F" in log.text

    log.clear()
    bed.report()
    await hass.async_block_till_done()
    assert not log.records

    bed.available = False
    bed.drop_connection()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Lost the bluetooth connection to Bed after 0:00:0" in log.text


async def test_raw_messages(
    hass: HomeAssistant, setup: MockConfigEntry, log: pytest.LogCaptureFixture
) -> None:
    """The messages themselves can be logged for development."""
    log.set_level(logging.DEBUG, "pyghostbed.raw")
    await setup.runtime_data.client.set_boost(setup.runtime_data.sides[0], 5)
    assert "Sending " in log.text


async def test_out_of_range(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    log: pytest.LogCaptureFixture,
    bed: SimulatedBed,
    hass_client: ClientSessionGenerator,
) -> None:
    """Diagnostics say what is wrong with a bed that could not be loaded."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "Bed: could not connect over bluetooth after " in log.text
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    [problem] = diagnostics["recent_problems"]
    assert problem["connection"] == "bluetooth"
    assert problem["problem"] == "The bed is not in range"


async def test_same_problem(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    log: pytest.LogCaptureFixture,
    setup: MockConfigEntry,
    bed: SimulatedBed,
) -> None:
    """A problem that stays the same is not repeated every minute."""
    log.clear()
    bed.available = False
    bed.drop_connection()
    for _ in range(3):
        await entry.runtime_data.async_refresh()
    assert log.text.count("could not connect over bluetooth") == 1


async def test_changing_connections(
    hass: HomeAssistant,
    bed: SimulatedBed,
    cloud: FakeCloud,
    entry: MockConfigEntry,
    log: pytest.LogCaptureFixture,
    hass_client: ClientSessionGenerator,
) -> None:
    """The log and diagnostics say why the other connection is in use."""
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_DEVICE_ID: BED["devId"],
            CONF_EMAIL: EMAIL,
            CONF_REFRESH_TOKEN: cloud.issue(),
        },
    )
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    bed.available = False
    bed.drop_connection()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Bed: now uses wifi instead of bluetooth" in log.text

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diagnostics["connection"] == "wifi"
    assert list(diagnostics["paused_until"]) == ["bluetooth"]
    assert diagnostics["recent_problems"][0]["problem"].startswith("Lost after 0:00:0")
    for value in entry.data.values():
        assert value not in str(diagnostics)
