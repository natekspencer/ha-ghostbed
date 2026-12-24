"""Test choosing between Bluetooth and Wi-Fi, and changing from one to the other."""

import asyncio
from collections.abc import Generator
from contextlib import suppress
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_CODE,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.ghostbed.const import (
    CONF_CONNECTION,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    ConnectionPreference,
)
from custom_components.ghostbed.coordinator import GhostBedCoordinator
from custom_components.ghostbed.repairs import async_create_fix_flow
from tests.common import MockConfigEntry, async_fire_time_changed
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise
from .fake_cloud import BED, CODE, EMAIL, PASSWORD, FakeCloud

CLIMATE = "climate.bed_left_side"
PREFERENCE = "select.bed_connection_preference"
TYPE = "sensor.bed_connection_type"


@pytest.fixture(autouse=True)
def remember(hass: HomeAssistant, bed: SimulatedBed) -> Generator[None]:
    """Keep a bed in range once it is seen, as it is forgotten if time jumps."""

    def find(*_: object, **__: object) -> BLEDevice | None:
        seen = bluetooth.async_last_service_info(
            hass, bed.device.address, connectable=False
        )
        return bed.device if seen else None

    with patch(
        "homeassistant.components.bluetooth.async_ble_device_from_address", find
    ):
        yield


@pytest.fixture
def both(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, entry: MockConfigEntry
) -> MockConfigEntry:
    """Return a config entry for the bed over Bluetooth and Wi-Fi."""
    cloud.beds[0]["mac"] = bed.device.address
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_DEVICE_ID: BED["devId"],
            CONF_EMAIL: EMAIL,
            CONF_REFRESH_TOKEN: cloud.issue(),
        },
    )
    return entry


async def _settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await _settle(hass)
    assert entry.state is ConfigEntryState.LOADED


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, **time: int
) -> None:
    freezer.tick(timedelta(**time))
    async_fire_time_changed(hass)
    await _settle(hass)


def _state(hass: HomeAssistant, entity_id: str = TYPE) -> str:
    state = hass.states.get(entity_id)
    assert state
    return state.state


async def _prefer(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": PREFERENCE, "option": option},
        blocking=True,
    )
    await _settle(hass)
    assert _state(hass, PREFERENCE) == option


def _issues(hass: HomeAssistant) -> list[ir.IssueEntry]:
    return [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN]


async def test_bluetooth_first(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """Bluetooth is used if the bed is in range, and commands go over it."""
    advertise(hass, bed)
    await _set_up(hass, both)
    assert _state(hass) == "bluetooth"
    assert _state(hass, PREFERENCE) == "prefer_bluetooth"
    assert cloud.open == 0
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": CLIMATE}, blocking=True
    )
    assert not cloud.sent


async def test_comes_into_range(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """A bed on Wi-Fi changes to Bluetooth when it is seen."""
    await _set_up(hass, both)
    assert _state(hass) == "wifi"
    advertise(hass, bed)
    await _settle(hass)
    assert _state(hass) == "bluetooth"
    assert _state(hass, CLIMATE) == "off"
    assert cloud.open == 0


async def test_falls_back_and_returns(
    hass: HomeAssistant,
    bed: SimulatedBed,
    cloud: FakeCloud,
    both: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Wi-Fi takes over from Bluetooth, which gets some time to recover."""
    advertise(hass, bed)
    await _set_up(hass, both)
    bed.drop_connection()
    await _settle(hass)
    assert _state(hass) == "wifi"
    assert _state(hass, CLIMATE) == "off"

    advertise(hass, bed)
    await _settle(hass)
    assert _state(hass) == "wifi"

    await _wait(hass, freezer, minutes=6)
    assert _state(hass) == "bluetooth"
    assert cloud.open == 0


async def test_not_controllable(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """Wi-Fi stays connected if the bed is seen but refuses Bluetooth."""
    await _set_up(hass, both)
    bed.available = False
    advertise(hass, bed)
    await _settle(hass)
    assert _state(hass) == "wifi"
    assert cloud.open == 1
    assert _state(hass, CLIMATE) == "off"


async def test_preference(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """The preference takes effect at once, without reloading."""
    advertise(hass, bed)
    await _set_up(hass, both)
    coordinator = both.runtime_data
    await _prefer(hass, "prefer_wifi")
    assert _state(hass) == "wifi"
    assert not bed.connected
    await _prefer(hass, "bluetooth_only")
    assert _state(hass) == "bluetooth"
    assert cloud.open == 0
    assert both.runtime_data is coordinator
    assert both.options == {CONF_CONNECTION: "bluetooth_only"}


@pytest.mark.parametrize("option", ["prefer_wifi", "wifi_only"])
async def test_preference_while_signed_out(
    hass: HomeAssistant,
    bed: SimulatedBed,
    cloud: FakeCloud,
    both: MockConfigEntry,
    option: str,
) -> None:
    """Choosing Wi-Fi when GhostBed ended the sign-in asks to sign in again."""
    advertise(hass, bed)
    await _set_up(hass, both)
    cloud.sign_out()
    with pytest.raises(HomeAssistantError, match="Sign in again"):
        await _prefer(hass, option)
    await _settle(hass)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert _state(hass, PREFERENCE) == option


async def test_change_shown_before_old_is_idle(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """The new connection is shown while the old one finishes a command."""
    advertise(hass, bed)
    await _set_up(hass, both)
    old = both.runtime_data.client
    waiting, finished = asyncio.Event(), asyncio.Event()

    async def wait_until_idle() -> None:
        waiting.set()
        await finished.wait()

    with patch.object(old, "wait_until_idle", wait_until_idle):
        change = hass.async_create_task(_prefer(hass, "prefer_wifi"))
        await waiting.wait()
        shown, still_connected = _state(hass), old.connected
        finished.set()
        await change
    assert shown == "wifi"
    assert still_connected
    assert not old.connected


async def test_preferred_found_while_old_is_busy(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """Turning off the old connection leaves one that was made meanwhile alone."""
    await _set_up(hass, both)
    old = both.runtime_data.client
    waiting, finished = asyncio.Event(), asyncio.Event()

    async def wait_until_idle() -> None:
        waiting.set()
        await finished.wait()

    with patch.object(old, "wait_until_idle", wait_until_idle):
        change = hass.async_create_task(_prefer(hass, "bluetooth_only"))
        await waiting.wait()
        advertise(hass, bed)
        for _ in range(100):
            if both.runtime_data.client is not old:
                break
            await asyncio.sleep(0.01)
        new = both.runtime_data.client
        with patch.object(new, "disconnect", wraps=new.disconnect) as disconnect:
            finished.set()
            await change
    assert new is not old
    assert not disconnect.called
    assert _state(hass) == "bluetooth"
    assert not old.connected


async def test_preference_changed_back(
    hass: HomeAssistant, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """Changing the preference back in the meantime keeps the connection."""
    await _set_up(hass, both)
    client = both.runtime_data.client
    waiting, finished = asyncio.Event(), asyncio.Event()

    async def wait_until_idle() -> None:
        waiting.set()
        await finished.wait()

    with (
        patch.object(client, "wait_until_idle", wait_until_idle),
        patch.object(client, "disconnect", wraps=client.disconnect) as disconnect,
    ):
        change = hass.async_create_task(
            both.runtime_data.async_set_preference(ConnectionPreference.BLUETOOTH_ONLY)
        )
        await waiting.wait()
        await both.runtime_data.async_set_preference(ConnectionPreference.WIFI_ONLY)
        finished.set()
        with suppress(HomeAssistantError):
            await change
        await _settle(hass)
    assert not disconnect.called
    assert _state(hass) == "wifi"


async def test_preference_not_working(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """Choosing a connection that does not work says why, and is kept."""
    advertise(hass, bed)
    await _set_up(hass, both)
    cloud.online = False
    with pytest.raises(HomeAssistantError, match="over Wi-Fi: Could not reach"):
        await _prefer(hass, "prefer_wifi")
    assert _state(hass, PREFERENCE) == "prefer_wifi"
    assert _state(hass) == "bluetooth"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_only_one(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """A connection that is turned off is not used, even if the other fails."""
    advertise(hass, bed)
    await _set_up(hass, both)
    cloud.online = False
    with pytest.raises(HomeAssistantError, match="over Wi-Fi"):
        await _prefer(hass, "wifi_only")
    await _settle(hass)
    assert not bed.connected
    assert _state(hass) == "disconnected"
    assert _state(hass, CLIMATE) == "unavailable"
    advertise(hass, bed)
    await _settle(hass)
    assert not bed.connected

    # Choosing again is possible while disconnected.
    await _prefer(hass, "prefer_bluetooth")
    assert _state(hass) == "bluetooth"


async def test_options(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """The options can also change it, such as when setup does not work."""
    cloud.online = False
    await hass.config_entries.async_setup(both.entry_id)
    assert both.state is ConfigEntryState.SETUP_RETRY
    cloud.online = True
    result = await hass.config_entries.options.async_init(both.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_CONNECTION: "wifi_only"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _settle(hass)
    assert _state(hass, PREFERENCE) == "wifi_only"
    assert _state(hass) == "wifi"


async def test_only_bluetooth_has_no_choice(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Without an account there is nothing to choose."""
    assert hass.states.get(PREFERENCE) is None
    assert not setup.supports_options
    assert _state(hass) == "bluetooth"


def _expire_token(coordinator: GhostBedCoordinator) -> None:
    """Forget the token that getting the sleep reports has just renewed."""
    assert coordinator._cloud
    coordinator._cloud._token = None


async def test_signed_out_backup(
    hass: HomeAssistant,
    bed: SimulatedBed,
    cloud: FakeCloud,
    both: MockConfigEntry,
) -> None:
    """The nightly check asks to sign in again, and Bluetooth carries on."""
    advertise(hass, bed)
    await _set_up(hass, both)
    cloud.sign_out()
    coordinator = both.runtime_data
    _expire_token(coordinator)
    await coordinator._async_nightly(coordinator._connected_at)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert _state(hass) == "bluetooth"


async def test_nightly_renewal(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """The nightly check stores a new token, so that the sign-in stays recent."""
    advertise(hass, bed)
    await _set_up(hass, both)
    old = both.data[CONF_REFRESH_TOKEN]
    coordinator = both.runtime_data
    _expire_token(coordinator)
    await coordinator._async_nightly(coordinator._connected_at)
    assert both.data[CONF_REFRESH_TOKEN] != old
    assert {both.data[CONF_REFRESH_TOKEN]} == cloud.valid
    assert _state(hass) == "bluetooth"


async def _sign_in(hass: HomeAssistant, flow: Any) -> ConfigFlowResult:
    assert flow["step_id"] == "cloud"
    flows = hass.config_entries.flow
    result = await flows.async_configure(
        flow["flow_id"], {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
    )
    result = await flows.async_configure(result["flow_id"], {CONF_CODE: CODE})
    await _settle(hass)
    return result


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )


async def test_many_losses(
    hass: HomeAssistant,
    bed: SimulatedBed,
    cloud: FakeCloud,
    setup: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Losing Bluetooth often raises a repair, which leads to adding Wi-Fi."""
    cloud.beds[0]["mac"] = bed.device.address
    for _ in range(5):
        assert not _issues(hass)
        assert bed.connected
        bed.drop_connection()
        await _settle(hass)
        freezer.tick(timedelta(seconds=15))  # Past the limit on repeated refreshes.
        async_fire_time_changed(hass)
        advertise(hass, bed)
        await _settle(hass)
    [issue] = _issues(hass)
    assert issue.is_fixable

    fix: Any = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    fix.hass = hass
    result = await fix.async_step_init()
    assert result["step_id"] == "confirm"
    result = await fix.async_step_confirm({})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert result["next_flow"][1] == flow["flow_id"]

    done = await _sign_in(hass, flow)
    assert done["reason"] == "account_added"
    assert setup.data[CONF_DEVICE_ID] == BED["devId"]
    assert setup.data[CONF_ADDRESS] == bed.device.address
    assert _state(hass, PREFERENCE) == "prefer_bluetooth"
    assert not _issues(hass)


async def test_long_loss(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Not reaching the bed for a while also does, until it works again."""
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not _issues(hass)
    # Each attempt to set it up is a new coordinator, so this must outlast them.
    freezer.tick(timedelta(minutes=16))
    await hass.config_entries.async_reload(entry.entry_id)
    assert len(_issues(hass)) == 1
    advertise(hass, bed)
    await hass.config_entries.async_reload(entry.entry_id)
    await _wait(hass, freezer, seconds=61)
    assert hass.config_entries.async_loaded_entries(DOMAIN) == [entry]
    assert not _issues(hass)


async def test_issue_is_removed(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Removing the bed removes its repair, and a fix already open ends."""
    await hass.config_entries.async_setup(entry.entry_id)
    freezer.tick(timedelta(minutes=16))
    await hass.config_entries.async_reload(entry.entry_id)
    [issue] = _issues(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    assert not _issues(hass)
    fix: Any = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    fix.hass = hass
    result = await fix.async_step_init()
    assert result["type"] is FlowResultType.ABORT


async def _discover(hass: HomeAssistant, bed: SimulatedBed) -> ConfigFlowResult:
    """Set up a bed over Bluetooth, up to the choice to add an account."""
    advertise(hass, bed)
    await _settle(hass)
    flows = hass.config_entries.flow
    [flow] = flows.async_progress_by_handler(DOMAIN)
    result = await flows.async_configure(flow["flow_id"], {})
    assert result["step_id"] == "add_account"
    return await flows.async_configure(result["flow_id"], {"next_step_id": "cloud"})


@pytest.mark.parametrize("known_by", ["mac", "name"])
async def test_add_during_setup(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, known_by: str
) -> None:
    """Setting up a bed over Bluetooth can include the account."""
    if known_by == "mac":
        found = {"mac": bed.device.address, "bluetoothName": None}
    else:
        found = {"mac": None, "bluetoothName": bed.device.name}
    cloud.beds = [{"devId": "device000002"}, {**BED, **found}]
    result = await _sign_in(hass, await _discover(hass, bed))
    # The bed is added last, as Home Assistant then asks for its area.
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["description"] == "with_account"
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == entry.data[CONF_ADDRESS] == bed.device.address
    assert entry.data[CONF_DEVICE_ID] == BED["devId"]
    assert entry.data[CONF_REFRESH_TOKEN] in cloud.valid
    assert entry.runtime_data.preference == "prefer_bluetooth"
    assert entry.runtime_data.connection == "bluetooth"
    assert entry.runtime_data.sleep


@pytest.mark.parametrize("beds", [[], [{"devId": "device000002"}]])
async def test_not_on_account_during_setup(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, beds: list[Any]
) -> None:
    """With the wrong account, the bed can still be added."""
    cloud.beds = beds
    result = await _sign_in(hass, await _discover(hass, bed))
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "not_on_account"

    flows = hass.config_entries.flow
    result = await flows.async_configure(result["flow_id"], {"next_step_id": "cloud"})
    result = await _sign_in(hass, result)
    assert result["step_id"] == "not_on_account"
    result = await flows.async_configure(result["flow_id"], {"next_step_id": "skip"})
    await _settle(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_REFRESH_TOKEN not in result["result"].data


async def test_add_wrong_account(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, setup: MockConfigEntry
) -> None:
    """An account without this bed is not added to it."""
    cloud.beds = [{"devId": "device000002"}]
    result = await _sign_in(hass, await _reconfigure(hass, setup))
    assert result["reason"] == "wrong_account"
    assert CONF_REFRESH_TOKEN not in setup.data


async def test_change_account(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, both: MockConfigEntry
) -> None:
    """Signing in again and removing the account are both possible."""
    advertise(hass, bed)
    await _set_up(hass, both)
    await _prefer(hass, "prefer_wifi")
    flows = hass.config_entries.flow
    result = await _reconfigure(hass, both)
    assert result["type"] is FlowResultType.MENU
    result = await flows.async_configure(result["flow_id"], {"next_step_id": "cloud"})
    result = await _sign_in(hass, result)
    assert result["reason"] == "reconfigure_successful"
    assert both.data[CONF_REFRESH_TOKEN] in cloud.valid

    result = await _reconfigure(hass, both)
    result = await flows.async_configure(
        result["flow_id"], {"next_step_id": "remove_account"}
    )
    assert result["step_id"] == "remove_account"
    # The bed was on Wi-Fi, so it has to be in range again.
    advertise(hass, bed)
    with patch.object(cloud, "post", side_effect=AssertionError):
        result = await flows.async_configure(result["flow_id"], {})
        await _settle(hass)
    assert result["reason"] == "reconfigure_successful"
    assert not {CONF_DEVICE_ID, CONF_EMAIL, CONF_REFRESH_TOKEN} & set(both.data)
    assert not both.options
    assert _state(hass) == "bluetooth"


async def test_add_while_unreachable(
    hass: HomeAssistant, bed: SimulatedBed, cloud: FakeCloud, setup: MockConfigEntry
) -> None:
    """Wi-Fi is used at once if it is added while Bluetooth does not work."""
    cloud.beds[0]["mac"] = bed.device.address
    bed.available = False
    bed.drop_connection()
    await _settle(hass)
    with patch.object(bed, "connect", side_effect=AssertionError):
        result = await _sign_in(hass, await _reconfigure(hass, setup))
    assert result["reason"] == "account_added"
    assert _state(hass) == "wifi"


async def test_long_loss_after_use(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The time without a connection counts from when it was lost."""
    bed.available = False
    bed.drop_connection()
    await _settle(hass)
    await _wait(hass, freezer, minutes=14)
    assert not _issues(hass)
    await _wait(hass, freezer, minutes=1)
    assert len(_issues(hass)) == 1
