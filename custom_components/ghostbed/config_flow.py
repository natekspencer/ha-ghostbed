"""Config flow for the GhostBed integration."""

import logging
from typing import Any, override

import probatio
from bluetooth_data_tools import human_readable_name
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.util import dt as dt_util

from .const import CONF_LOCAL_NAME, DOMAIN
from .pyghostbed import (
    LOCAL_NAME_PREFIX,
    SERVICE_UUID,
    GhostBedClient,
    GhostBedConnectionError,
)

_LOGGER = logging.getLogger(__name__)


def _is_bed(info: BluetoothServiceInfoBleak) -> bool:
    return info.name.startswith(LOCAL_NAME_PREFIX) or SERVICE_UUID in info.service_uuids


def _title(info: BluetoothServiceInfoBleak) -> str:
    return human_readable_name("Climate Pro", info.name, info.address)


class GhostBedConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a bed."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        self._selected: BluetoothServiceInfoBleak | None = None

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a bed found by Home Assistant."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._selected = discovery_info
        self.context["title_placeholders"] = {"name": _title(discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding a bed that was found."""
        assert self._selected
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (errors := await self._async_try_connect(self._selected)):
                return self._async_create_bed(self._selected)
        else:
            self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": _title(self._selected)},
            errors=errors,
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a bed."""
        errors: dict[str, str] = {}
        if user_input is not None:
            info = self._discovered[user_input[CONF_ADDRESS]]
            await self.async_set_unique_id(info.address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if not (errors := await self._async_try_connect(info)):
                return self._async_create_bed(info)

        configured = self._async_current_ids(include_ignore=False)
        self._discovered |= {
            info.address: info
            for info in async_discovered_service_info(self.hass, connectable=True)
            if info.address not in configured and _is_bed(info)
        }
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        beds = {address: _title(info) for address, info in self._discovered.items()}
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(beds)}
            ),
            errors=errors,
        )

    async def _async_try_connect(
        self, info: BluetoothServiceInfoBleak
    ) -> dict[str, str]:
        """Connect to a bed and return any errors."""
        client = GhostBedClient(info.device, now=dt_util.now)
        try:
            await client.connect()
        except GhostBedConnectionError as err:
            _LOGGER.debug("Could not connect to %s: %s", info.address, err)
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error while connecting")
            return {"base": "unknown"}
        await client.disconnect()
        return {}

    def _async_create_bed(self, info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        return self.async_create_entry(
            title=_title(info),
            data={CONF_ADDRESS: info.address, CONF_LOCAL_NAME: info.name},
        )
