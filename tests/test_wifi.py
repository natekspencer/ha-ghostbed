"""Test setting up and using a bed over Wi-Fi."""

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.config_entries import (
    SOURCE_BLUETOOTH,
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_CODE,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.ghostbed.const import (
    CONF_CONNECTION,
    CONF_LOCAL_NAME,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from tests.common import (
    ClientSessionGenerator,
    MockConfigEntry,
    get_diagnostics_for_config_entry,
)

from .conftest import service_info
from .fake_cloud import BED, CODE, EMAIL, PASSWORD, FakeCloud

ADDRESS = "00:00:5E:00:53:01"
CLIMATE = "climate.bed_left_side"
LOGIN = {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}


@pytest.fixture
def entry(hass: HomeAssistant, cloud: FakeCloud) -> MockConfigEntry:
    """Return a config entry for the bed over Wi-Fi."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bed",
        unique_id=ADDRESS,
        data={
            CONF_ADDRESS: ADDRESS,
            CONF_LOCAL_NAME: BED["bluetoothName"],
            CONF_DEVICE_ID: BED["devId"],
            CONF_EMAIL: EMAIL,
            CONF_REFRESH_TOKEN: cloud.issue(),
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    """Set up the integration."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _state(hass: HomeAssistant) -> str:
    state = hass.states.get(CLIMATE)
    assert state
    return state.state


async def _next(
    hass: HomeAssistant, result: ConfigFlowResult, data: dict[str, Any]
) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    await hass.async_block_till_done()
    return result


async def _start(hass: HomeAssistant) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await _next(hass, result, {"next_step_id": "cloud"})
    assert result["step_id"] == "cloud"
    return result


async def _sign_in(hass: HomeAssistant) -> ConfigFlowResult:
    result = await _next(hass, await _start(hass), LOGIN)
    assert result["step_id"] == "code"
    return await _next(hass, result, {CONF_CODE: f" {CODE} "})


async def test_add(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """The only bed on an account is added, without saving the password."""
    result = await _sign_in(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Bed"
    entry = result["result"]
    assert entry.unique_id == ADDRESS
    assert set(entry.data) == {
        CONF_ADDRESS,
        CONF_LOCAL_NAME,
        CONF_DEVICE_ID,
        CONF_EMAIL,
        CONF_REFRESH_TOKEN,
    }
    assert PASSWORD not in entry.data.values()
    assert entry.state is ConfigEntryState.LOADED
    assert cloud.open == 1


async def test_sign_in_errors(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """Each problem is explained, and can be recovered from."""
    result = await _next(hass, await _start(hass), {**LOGIN, CONF_EMAIL: "a@b.example"})
    assert result["errors"] == {"base": "refused"}
    cloud.online = False
    result = await _next(hass, result, LOGIN)
    assert result["errors"] == {"base": "cannot_reach_cloud"}
    cloud.online = True
    result = await _next(hass, result, {**LOGIN, CONF_PASSWORD: "wrong"})
    assert result["step_id"] == "code"
    cloud.online = False
    result = await _next(hass, result, {CONF_CODE: CODE})
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": "cannot_reach_cloud"}
    cloud.online = True

    # Which of them was wrong is not known, so both are asked for again.
    result = await _next(hass, result, {CONF_CODE: CODE})
    assert result["step_id"] == "cloud"
    assert result["errors"] == {"base": "invalid_auth"}
    result = await _next(hass, result, LOGIN)
    assert cloud.codes_sent == 2
    result = await _next(hass, result, {CONF_CODE: CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_unexpected_error(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """A bug does not end the flow."""
    result = await _start(hass)
    with patch.object(cloud, "post", side_effect=RuntimeError):
        result = await _next(hass, result, LOGIN)
    assert result["errors"] == {"base": "unknown"}


async def test_cannot_list_beds(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """Listing the beds can be tried again without another code."""
    with patch.object(cloud, "beds", "invalid"):
        result = await _sign_in(hass)
    assert result["step_id"] == "find_beds"
    assert result["errors"] == {"base": "cannot_reach_cloud"}
    result = await _next(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert cloud.codes_sent == 1


async def test_bed_offline(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """A bed that is not reporting can be tried again."""
    cloud.reporting = False
    result = await _sign_in(hass)
    assert result["step_id"] == "cloud_pick"
    assert result["errors"] == {"base": "cannot_connect"}
    cloud.reporting = True
    result = await _next(hass, result, {CONF_DEVICE_ID: BED["devId"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_several_beds(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """One of several beds is picked."""
    cloud.beds.append({"devId": "device000002"})
    result = await _sign_in(hass)
    assert result["step_id"] == "cloud_pick"
    assert not result["errors"]
    assert result["data_schema"]
    [field] = result["data_schema"].schema.values()
    assert list(field.container) == ["device000001", "device000002"]

    cloud.reporting = False
    result = await _next(hass, result, {CONF_DEVICE_ID: "device000002"})
    assert result["errors"] == {"base": "cannot_connect"}
    assert result["data_schema"] is not None
    assert result["data_schema"]({}) == {CONF_DEVICE_ID: "device000002"}

    cloud.reporting = True
    result = await _next(hass, result, {CONF_DEVICE_ID: "device000002"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_ID] == "device000002"
    assert set(cloud.topics) == {"device/ghost/device000002"}


async def test_known_by_id(
    hass: HomeAssistant, cloud: FakeCloud, setup: MockConfigEntry
) -> None:
    """A bed is not added again if the cloud has another address for it."""
    cloud.beds[0] |= {"mac": "00:00:5E:00:53:99", "bluetoothName": None}
    result = await _sign_in(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_added_meanwhile(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """A bed is not added again if that happened while connecting."""
    configured = [False, True]
    with patch(
        "custom_components.ghostbed.config_flow.GhostBedConfigFlow._is_configured",
        side_effect=configured,
    ):
        await hass.config_entries.async_remove(entry.entry_id)
        result = await _sign_in(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_no_beds(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """An account can be without beds."""
    cloud.beds = []
    result = await _sign_in(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_beds_on_account"


@pytest.mark.parametrize(
    "address",
    [
        ADDRESS,
        # The addresses could differ, so the name also has to do.
        "00:00:5E:00:53:99",
    ],
)
async def test_already_set_up_over_bluetooth(
    hass: HomeAssistant, cloud: FakeCloud, address: str
) -> None:
    """The same bed is not added over Wi-Fi as well."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=address,
        data={CONF_ADDRESS: address, CONF_LOCAL_NAME: BED["bluetoothName"]},
    ).add_to_hass(hass)
    result = await _sign_in(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("address", [ADDRESS, "00:00:5E:00:53:99"])
async def test_not_discovered_again(
    hass: HomeAssistant, entry: MockConfigEntry, address: str
) -> None:
    """A bed on Wi-Fi is not offered over Bluetooth as well."""
    device = BLEDevice(address, BED["bluetoothName"], None)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info(device)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_use(
    hass: HomeAssistant,
    cloud: FakeCloud,
    setup: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Entities work, with the same IDs as over Bluetooth."""
    entity = entity_registry.async_get(CLIMATE)
    assert entity and entity.unique_id.startswith(f"{ADDRESS}_left_")
    [device] = dr.async_entries_for_config_entry(device_registry, setup.entry_id)
    assert device.connections == {(dr.CONNECTION_BLUETOOTH, ADDRESS)}
    assert _state(hass) == "off"
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": CLIMATE}, blocking=True
    )
    await hass.async_block_till_done()
    assert cloud.sent == [{"lEnable": "1"}]
    assert _state(hass) != "off"

    assert await hass.config_entries.async_unload(setup.entry_id)
    assert cloud.open == 0


async def test_unknown_address(
    hass: HomeAssistant, cloud: FakeCloud, device_registry: dr.DeviceRegistry
) -> None:
    """A bed whose address the cloud does not know has its ID instead."""
    cloud.beds[0] |= {"mac": None, "bluetoothName": None, "customName": None}
    result = await _sign_in(hass)
    entry = result["result"]
    assert entry.unique_id == BED["devId"]
    [device] = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert device.identifiers == {(DOMAIN, BED["devId"])}
    assert not device.connections


async def test_tokens_are_kept(
    hass: HomeAssistant, cloud: FakeCloud, setup: MockConfigEntry
) -> None:
    """Each new token is saved, so that restarting still works."""
    for _ in range(3):
        assert {setup.data[CONF_REFRESH_TOKEN]} == cloud.valid
        assert await hass.config_entries.async_reload(setup.entry_id)
        assert setup.state is ConfigEntryState.LOADED


@pytest.fixture
async def renewing(
    hass: HomeAssistant, cloud: FakeCloud, setup: MockConfigEntry
) -> asyncio.Event:
    """Start to renew the token, and return what lets the cloud reply."""
    cloud.renewing = done = asyncio.Event()
    account = setup.runtime_data._cloud
    account._token = None
    setup.async_create_background_task(hass, account.beds(), "renew")
    await asyncio.sleep(0)
    assert not cloud.valid
    return done


async def test_reload_while_renewing(
    hass: HomeAssistant,
    cloud: FakeCloud,
    setup: MockConfigEntry,
    renewing: asyncio.Event,
) -> None:
    """Reloading waits for the new token, as the old one is used up."""
    reload = hass.async_create_task(hass.config_entries.async_reload(setup.entry_id))
    await asyncio.sleep(0.01)
    waiting = not reload.done()
    # Home Assistant only waits ten seconds for these, so it has to be before them.
    before_callbacks = bool(setup._on_unload)
    renewing.set()
    assert await reload
    assert waiting
    assert before_callbacks
    assert setup.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()


async def test_sign_in_while_renewing(
    hass: HomeAssistant,
    cloud: FakeCloud,
    setup: MockConfigEntry,
    renewing: asyncio.Event,
) -> None:
    """A late renewal does not replace the token of a new sign-in."""
    new = cloud.issue()
    hass.config_entries.async_update_entry(
        setup, data={**setup.data, CONF_REFRESH_TOKEN: new}
    )
    renewing.set()
    await setup.runtime_data._cloud.wait_until_renewed()
    assert setup.data[CONF_REFRESH_TOKEN] == new


async def test_reconnects(
    hass: HomeAssistant, cloud: FakeCloud, setup: MockConfigEntry
) -> None:
    """A lost connection is replaced."""
    cloud.drop_connection()
    assert _state(hass) == STATE_UNAVAILABLE
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass) == "off"
    assert cloud.open == 1


async def test_offline(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Setup is retried, without asking to sign in again."""
    cloud.online = False
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


async def _reauth(
    hass: HomeAssistant, entry: MockConfigEntry, code: str = CODE, email: str = EMAIL
) -> ConfigFlowResult:
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "reauth_confirm"
    result = await _next(hass, flow, {CONF_EMAIL: email, CONF_PASSWORD: PASSWORD})
    assert result["step_id"] == "code"
    return await _next(hass, result, {CONF_CODE: code})


async def test_signed_out(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Signing in again fixes a token that no longer works."""
    cloud.sign_out()
    # Without Bluetooth to fall back to, there is no point in trying again.
    hass.config_entries.async_update_entry(
        entry, options={CONF_CONNECTION: "wifi_only"}
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    result = await _reauth(hass, entry, "000000")
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    result = await _reauth(hass, entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert hass.config_entries.async_loaded_entries(DOMAIN) == [entry]
    assert {entry.data[CONF_REFRESH_TOKEN]} == cloud.valid


async def test_signed_out_new_email(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """The email address is filled in, and can be changed if the account's was."""
    cloud.sign_out()
    cloud.email = "rested@example.com"
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    form = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert form["data_schema"] is not None
    assert form["data_schema"]({CONF_PASSWORD: PASSWORD})[CONF_EMAIL] == EMAIL

    result = await _reauth(hass, entry, email=cloud.email)
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_EMAIL] == "rested@example.com"
    assert {entry.data[CONF_REFRESH_TOKEN]} == cloud.valid


async def test_signed_out_is_not_tried_again(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """An ended sign-in is used once, as it would end those of the app each time."""
    cloud.sign_out()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert cloud.refused == 1

    app = cloud.issue()
    for _ in range(2):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert cloud.refused == 1
    assert cloud.valid == {app}
    result = await _reauth(hass, entry)
    assert result["reason"] == "reauth_successful"
    assert cloud.valid == {app, entry.data[CONF_REFRESH_TOKEN]}


async def test_signed_out_during_command(
    hass: HomeAssistant, cloud: FakeCloud, setup: MockConfigEntry
) -> None:
    """A command that finds the account signed out asks to sign in again."""
    cloud.sign_out()
    with pytest.raises(HomeAssistantError, match="Sign in again"):
        await hass.services.async_call(
            "climate", "turn_on", {"entity_id": CLIMATE}, blocking=True
        )
    await hass.async_block_till_done()
    result = await _reauth(hass, setup)
    assert result["reason"] == "reauth_successful"


async def test_wrong_account(
    hass: HomeAssistant, cloud: FakeCloud, entry: MockConfigEntry
) -> None:
    """Signing in to an account without the bed changes nothing."""
    cloud.sign_out()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cloud.beds = [{"devId": "device000002"}]
    result = await _reauth(hass, entry)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_REFRESH_TOKEN] is None
    assert entry.data[CONF_EMAIL] == EMAIL


async def test_diagnostics(
    hass: HomeAssistant,
    cloud: FakeCloud,
    setup: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """Diagnostics have nothing that identifies the bed or account."""
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, setup)
    assert diagnostics["connection"] == "wifi"
    for value in setup.data.values():
        assert value not in str(diagnostics)
