"""Test the config flow."""

from unittest.mock import patch

from bleak.backends.device import BLEDevice
from homeassistant.config_entries import (
    SOURCE_BLUETOOTH,
    SOURCE_USER,
    ConfigFlowResult,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ghostbed.const import CONF_LOCAL_NAME, DOMAIN
from custom_components.ghostbed.pyghostbed import SERVICE_UUID
from tests.common import MockConfigEntry
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise, service_info

TITLE = "Climate Pro (5301)"


async def _start(hass: HomeAssistant, choice: str) -> ConfigFlowResult:
    """Start adding a bed, and choose how to connect."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["bluetooth_pick", "cloud"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": choice}
    )


async def _skip_account(
    hass: HomeAssistant, result: ConfigFlowResult
) -> ConfigFlowResult:
    """Continue without an account."""
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "add_account"
    assert result["menu_options"] == ["sign_in", "skip"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "skip"}
    )
    await hass.async_block_till_done()
    return result


async def test_discovery(hass: HomeAssistant, bed: SimulatedBed) -> None:
    """A bed that Home Assistant sees can be added."""
    advertise(hass, bed)
    await hass.async_block_till_done(wait_background_tasks=True)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_BLUETOOTH
    assert flow["step_id"] == "bluetooth_confirm"

    bed.available = False
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    bed.available = True
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    result = await _skip_account(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "next_flow" not in result
    assert result["title"] == TITLE
    assert result["result"].unique_id == bed.device.address
    assert result["data"] == {
        CONF_ADDRESS: bed.device.address,
        CONF_LOCAL_NAME: bed.device.name,
    }


async def test_discovery_by_service(hass: HomeAssistant, bed: SimulatedBed) -> None:
    """A bed with another name is found by its service."""
    bed.device = BLEDevice(bed.device.address, "Other", None)
    advertise(hass, bed, [SERVICE_UUID])
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_already_configured(
    hass: HomeAssistant, bed: SimulatedBed, entry: MockConfigEntry
) -> None:
    """The same bed is not offered twice."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info(bed.device)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

    advertise(hass, bed)
    result = await _start(hass, "bluetooth_pick")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_added_meanwhile(hass: HomeAssistant, bed: SimulatedBed) -> None:
    """A bed is not added again if it was over Wi-Fi, with another address."""
    advertise(hass, bed)
    await hass.async_block_till_done(wait_background_tasks=True)
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    MockConfigEntry(
        domain=DOMAIN, unique_id="other", data={CONF_LOCAL_NAME: bed.device.name}
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    result = await _skip_account(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user(hass: HomeAssistant, bed: SimulatedBed) -> None:
    """A bed can be picked, including one whose name is not discovered."""
    bed.device = BLEDevice(bed.device.address, "GB-1234", None)
    advertise(hass, bed)
    other = SimulatedBed(device=BLEDevice("00:00:5E:00:53:02", "Lamp", None))
    advertise(hass, other)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    result = await _start(hass, "bluetooth_pick")
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]
    [field] = result["data_schema"].schema.values()
    assert field.container == {bed.device.address: TITLE}

    choice = {CONF_ADDRESS: bed.device.address}
    with patch(
        "custom_components.ghostbed.config_flow.GhostBedClient.connect",
        side_effect=RuntimeError,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], choice
        )
    assert result["errors"] == {"base": "unknown"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], choice)
    result = await _skip_account(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
