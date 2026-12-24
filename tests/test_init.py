"""Test setting up, losing the connection and unloading."""

from datetime import datetime, timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ghostbed.const import DOMAIN
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise

CLIMATE = "climate.bed_left_side"


def _state(hass: HomeAssistant, entity_id: str = CLIMATE) -> str:
    state = hass.states.get(entity_id)
    assert state
    return state.state


async def test_setup_and_unload(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The bed is connected while loaded, and released afterwards."""
    assert hass.config_entries.async_loaded_entries(DOMAIN) == [setup]
    [device] = dr.async_entries_for_config_entry(device_registry, setup.entry_id)
    assert device.connections == {(dr.CONNECTION_BLUETOOTH, bed.device.address)}
    assert device.sw_version == "1.0.0"
    assert bed.clock is not None

    assert await hass.config_entries.async_unload(setup.entry_id)
    await hass.async_block_till_done()
    assert setup.state is ConfigEntryState.NOT_LOADED
    assert not bed.connected


async def test_not_in_range(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Setup is retried when the bed has not been seen."""
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason and "Could not find the bed" in entry.reason


async def test_cannot_connect(
    hass: HomeAssistant, bed: SimulatedBed, entry: MockConfigEntry
) -> None:
    """Setup is retried when connecting fails."""
    bed.available = False
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.reason and "Could not connect" in entry.reason


async def test_silent_bed(
    hass: HomeAssistant, bed: SimulatedBed, entry: MockConfigEntry
) -> None:
    """A bed that does not report its status is still set up."""
    advertise(hass, bed)
    with (
        patch.object(bed, "report"),
        patch("custom_components.ghostbed.coordinator._STATUS_TIMEOUT", 0),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert _state(hass) == "unknown"
    bed.report()
    await hass.async_block_till_done()
    assert _state(hass) == "off"


async def test_lost_while_setting_up(
    hass: HomeAssistant, bed: SimulatedBed, entry: MockConfigEntry
) -> None:
    """Losing the connection before the status arrives does not hang."""
    advertise(hass, bed)
    with patch.object(bed, "report", bed.drop_connection):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_brief_loss(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """The bed is reconnected straight away."""
    bed.drop_connection()
    assert _state(hass) == STATE_UNAVAILABLE
    await hass.async_block_till_done(wait_background_tasks=True)
    assert bed.connected
    assert _state(hass) == "off"


async def test_long_loss(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Connecting is retried until the bed is back."""
    bed.available = False
    bed.drop_connection()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass) == STATE_UNAVAILABLE

    bed.available = True
    # Home Assistant forgets the bed if it is not seen again in this time.
    freezer.tick(timedelta(seconds=70))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass) == STATE_UNAVAILABLE

    with patch(
        "homeassistant.components.bluetooth.async_ble_device_from_address",
        return_value=bed.device,
    ):
        freezer.tick(timedelta(seconds=70))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass) == "off"


async def test_reconnects_when_seen(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Seeing the bed again reconnects it before the next retry is due."""
    bed.available = False
    bed.drop_connection()
    await hass.async_block_till_done(wait_background_tasks=True)
    freezer.tick(timedelta(seconds=11))  # Past the limit on repeated refreshes.
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not bed.connected

    bed.available = True
    advertise(hass, bed, ["0000180a-0000-1000-8000-00805f9b34fb"])
    await hass.async_block_till_done(wait_background_tasks=True)
    assert bed.connected


async def test_unload_while_out_of_range(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Unloading stops any attempts to reconnect."""
    bed.available = False
    bed.drop_connection()
    assert await hass.config_entries.async_unload(setup.entry_id)
    bed.available = True
    advertise(hass, bed, ["0000180a-0000-1000-8000-00805f9b34fb"])
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not bed.connected


async def test_stop(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """The bed is released when Home Assistant stops."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert not bed.connected


async def test_clock(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The clock is set in Home Assistant's time zone, and again each night."""
    await hass.config.async_set_time_zone("America/Denver")
    freezer.move_to("2027-03-14 08:30:00+00:00")
    with patch(
        "homeassistant.components.bluetooth.async_ble_device_from_address",
        return_value=bed.device,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert bed.clock == datetime(2027, 3, 14, 1, 30)

    # The clocks go forward at 2:00, so 4:00 is an hour and a half later.
    freezer.move_to("2027-03-14 10:00:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert bed.clock == datetime(2027, 3, 14, 4, 0)

    # A failure is not a problem, as it is tried again the next night.
    bed.fail_writes = True
    freezer.move_to("2027-03-15 10:00:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert bed.clock == datetime(2027, 3, 14, 4, 0)


async def test_single_zone(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Single-zone models have no left and right entities."""
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "local_name": "GB_B3"}
    )
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ids = [
        e.entity_id
        for e in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    ]
    assert "climate.bed_climate" in ids
    assert not [i for i in ids if "left" in i or "right" in i]
