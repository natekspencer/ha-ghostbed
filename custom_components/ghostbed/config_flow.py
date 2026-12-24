"""Config flow for the GhostBed integration."""

import logging
import re
from collections.abc import Awaitable, Mapping
from typing import Any, override

import probatio
from bluetooth_data_tools import human_readable_name
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    FlowType,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_CODE,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONNECTION,
    CONF_LOCAL_NAME,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    ConnectionPreference,
)
from .pyghostbed import (
    LOCAL_NAME_PREFIX,
    SERVICE_UUID,
    BedClient,
    GhostBedAuthError,
    GhostBedClient,
    GhostBedConnectionError,
    GhostBedError,
)
from .pyghostbed.cloud import CloudBed, GhostBedCloud
from .pyghostbed.cloud_client import GhostBedCloudClient

_LOGGER = logging.getLogger(__name__)

_MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
# Names end in a part that differs by bed, such as GB_B2_1A2B3C.
_UNIQUE_NAME = re.compile(r"GB_B\d+_\w{4,}", re.IGNORECASE)

_EMAIL = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="email")
)
_PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)


def _is_bed(info: BluetoothServiceInfoBleak) -> bool:
    return info.name.startswith(LOCAL_NAME_PREFIX) or SERVICE_UUID in info.service_uuids


def _title(info: BluetoothServiceInfoBleak) -> str:
    return human_readable_name("Climate Pro", info.name, info.address)


def _cloud_address(bed: CloudBed) -> str:
    """Return what identifies a bed, which is its Bluetooth address if known.

    The app gives the cloud the address it sees, so this should be the same as when
    the bed is set up over Bluetooth. Beds are also matched by name in case not.
    """
    mac = (bed.mac or "").strip().upper()
    return mac if _MAC.fullmatch(mac) else bed.id


def _is_same_bed(
    entry: ConfigEntry, address: str, name: str | None, bed_id: str | None = None
) -> bool:
    return (
        entry.unique_id == address
        or (bed_id is not None and entry.data.get(CONF_DEVICE_ID) == bed_id)
        or (
            name is not None
            and _UNIQUE_NAME.fullmatch(name) is not None
            and entry.data.get(CONF_LOCAL_NAME) == name
        )
    )


def _cloud_title(bed: CloudBed) -> str:
    return bed.name or human_readable_name(
        "Climate Pro", bed.bluetooth_name or "", _cloud_address(bed)
    )


def _has_both(entry: ConfigEntry) -> bool:
    """Return whether a bed can use both Bluetooth and Wi-Fi."""
    address = entry.data[CONF_ADDRESS]
    return CONF_REFRESH_TOKEN in entry.data and address != entry.data[CONF_DEVICE_ID]


def _connection_schema(current: str) -> probatio.Schema:
    """Return a form's field for which connections to use."""
    selector = SelectSelector(
        SelectSelectorConfig(
            options=list(ConnectionPreference), translation_key="connection"
        )
    )
    return probatio.Schema(
        {probatio.Required(CONF_CONNECTION, default=current): selector}
    )


class GhostBedConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a bed."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        self._selected: BluetoothServiceInfoBleak | None = None
        self._cloud: GhostBedCloud | None = None
        self._cloud_beds: dict[str, CloudBed] = {}
        self._new_account: CloudBed | None = None
        self._sign_in_next = False
        self._email = ""
        self._password = ""

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> GhostBedOptionsFlow:
        """Return the options flow."""
        return GhostBedOptionsFlow()

    @classmethod
    @callback
    @override
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Return whether there is a connection to choose."""
        return _has_both(config_entry)

    def _is_configured(
        self, address: str, name: str | None, bed_id: str | None = None
    ) -> bool:
        """Return whether a bed is set up, over Bluetooth or Wi-Fi."""
        return any(
            _is_same_bed(entry, address, name, bed_id)
            for entry in self._async_current_entries(include_ignore=False)
        )

    @override
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a bed found by Home Assistant."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if self._is_configured(discovery_info.address, discovery_info.name):
            return self.async_abort(reason="already_configured")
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
                return await self.async_step_add_account()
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
        """Let the user choose how to connect."""
        return self.async_show_menu(
            step_id="user", menu_options=["bluetooth_pick", "cloud"]
        )

    async def async_step_bluetooth_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a bed that is in range."""
        errors: dict[str, str] = {}
        if user_input is not None:
            info = self._discovered[user_input[CONF_ADDRESS]]
            await self.async_set_unique_id(info.address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if not (errors := await self._async_try_connect(info)):
                self._selected = info
                return await self.async_step_add_account()

        self._discovered |= {
            info.address: info
            for info in async_discovered_service_info(self.hass, connectable=True)
            if _is_bed(info) and not self._is_configured(info.address, info.name)
        }
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        beds = {address: _title(info) for address, info in self._discovered.items()}
        return self.async_show_form(
            step_id="bluetooth_pick",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(beds)}
            ),
            errors=errors,
        )

    async def async_step_add_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer what an account adds to a bed on Bluetooth."""
        assert self._selected
        return self.async_show_menu(
            step_id="add_account",
            menu_options=["sign_in", "skip"],
            description_placeholders={"name": _title(self._selected)},
        )

    async def async_step_sign_in(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the bed, then continue with signing in.

        The bed is added first so that it is there even if signing in fails.
        """
        self._sign_in_next = True
        return await self.async_step_skip()

    async def async_step_skip(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the bed."""
        assert self._selected
        return self._async_create_bed(self._selected)

    @override
    async def async_on_create_entry(self, result: ConfigFlowResult) -> ConfigFlowResult:
        """Continue with signing in if the user chose to."""
        if self._sign_in_next:
            flow = await self.hass.config_entries.flow.async_init(
                DOMAIN,
                context={
                    "source": SOURCE_RECONFIGURE,
                    "entry_id": result["result"].entry_id,
                },
            )
            result["next_flow"] = (FlowType.CONFIG_FLOW, flow["flow_id"])
        return result

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the account, and have a code emailed."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip()
            self._password = user_input[CONF_PASSWORD]
            if not (errors := await self._async_request_code()):
                return await self.async_step_code()
        return self._async_show_cloud_form(errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add Wi-Fi to a bed on Bluetooth, or change or remove it."""
        entry = self._get_reconfigure_entry()
        self._email = entry.data.get(CONF_EMAIL, "")
        if CONF_REFRESH_TOKEN not in entry.data:
            return await self.async_step_cloud()
        options = ["cloud", *(["remove_account"] if _has_both(entry) else [])]
        return self.async_show_menu(step_id="reconfigure", menu_options=options)

    async def async_step_remove_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Go back to only using Bluetooth."""
        if user_input is None:
            return self.async_show_form(step_id="remove_account")
        entry = self._get_reconfigure_entry()
        account = {CONF_DEVICE_ID, CONF_EMAIL, CONF_REFRESH_TOKEN}
        return self.async_update_reload_and_abort(
            entry,
            data={k: v for k, v in entry.data.items() if k not in account},
            options={k: v for k, v in entry.options.items() if k != CONF_CONNECTION},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle an account that has been signed out."""
        self._email = entry_data[CONF_EMAIL]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again, and have a code emailed."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            if not (errors := await self._async_request_code()):
                return await self.async_step_code()
        return self._async_show_cloud_form(errors)

    def _async_show_cloud_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        fields: dict[Any, Any] = {probatio.Required(CONF_PASSWORD): _PASSWORD}
        if self.source == SOURCE_REAUTH:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=probatio.Schema(fields),
                description_placeholders={"email": self._email},
                errors=errors,
            )
        email = probatio.Required(CONF_EMAIL, default=self._email or probatio.UNDEFINED)
        return self.async_show_form(
            step_id="cloud",
            data_schema=probatio.Schema({email: _EMAIL, **fields}),
            errors=errors,
        )

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in with the emailed code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            code = user_input[CONF_CODE].strip()
            assert self._cloud
            errors = await self._async_try_cloud(
                self._cloud.sign_in(self._email, self._password, code)
            )
            if not errors:
                return await self.async_step_find_beds()
            if errors["base"] == "invalid_auth":
                # The cloud does not say whether it was the password or the code.
                return self._async_show_cloud_form(errors)
        return self.async_show_form(
            step_id="code",
            data_schema=probatio.Schema({probatio.Required(CONF_CODE): str}),
            description_placeholders={"email": self._email},
            errors=errors,
        )

    async def async_step_find_beds(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """List the account's beds. This is a form only to try again."""
        assert self._cloud
        self._password = ""
        try:
            beds = await self._cloud.beds()
        except GhostBedError as err:
            _LOGGER.debug("Could not list the beds: %s", err)
            return self.async_show_form(
                step_id="find_beds", errors={"base": "cannot_reach_cloud"}
            )
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if entry.data[CONF_DEVICE_ID] not in {bed.id for bed in beds}:
                return self.async_abort(reason="wrong_account")
            return self.async_update_reload_and_abort(
                entry, data_updates={CONF_REFRESH_TOKEN: self._cloud.refresh_token}
            )
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            for bed in beds:
                if _is_same_bed(entry, _cloud_address(bed), bed.bluetooth_name, bed.id):
                    if CONF_REFRESH_TOKEN not in entry.data:
                        self._new_account = bed
                        return await self.async_step_connection()
                    return self.async_update_reload_and_abort(
                        entry, data_updates=self._account_data(bed)
                    )
            return self.async_abort(reason="wrong_account")
        if not beds:
            return self.async_abort(reason="no_beds_on_account")
        self._cloud_beds = {
            bed.id: bed
            for bed in beds
            if not self._is_configured(_cloud_address(bed), bed.bluetooth_name, bed.id)
        }
        if not self._cloud_beds:
            return self.async_abort(reason="already_configured")
        if len(self._cloud_beds) == 1:
            return await self.async_step_cloud_pick(
                {CONF_DEVICE_ID: next(iter(self._cloud_beds))}
            )
        return await self.async_step_cloud_pick()

    async def async_step_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how to use a new account, which some only want for sleep reports."""
        assert self._new_account
        if user_input is None:
            return self.async_show_form(
                step_id="connection",
                data_schema=_connection_schema(ConnectionPreference.PREFER_BLUETOOTH),
            )
        entry = self._get_reconfigure_entry()
        return self.async_update_reload_and_abort(
            entry,
            data_updates=self._account_data(self._new_account),
            options={**entry.options, **user_input},
        )

    async def async_step_cloud_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick one of the account's beds, and connect to it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            assert self._cloud
            bed = self._cloud_beds[user_input[CONF_DEVICE_ID]]
            address = _cloud_address(bed)
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            client = GhostBedCloudClient(self._cloud, bed.id, now=dt_util.now)
            if not (errors := await self._async_try_client(client, address)):
                # It could have been added in another way since it was listed.
                if self._is_configured(address, bed.bluetooth_name, bed.id):
                    return self.async_abort(reason="already_configured")
                return self.async_create_entry(
                    title=_cloud_title(bed),
                    data={
                        CONF_ADDRESS: address,
                        CONF_LOCAL_NAME: bed.bluetooth_name or "",
                        **self._account_data(bed),
                    },
                )
        names = {bed.id: _cloud_title(bed) for bed in self._cloud_beds.values()}
        picked = user_input[CONF_DEVICE_ID] if user_input else next(iter(names))
        return self.async_show_form(
            step_id="cloud_pick",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_DEVICE_ID, default=picked): probatio.In(names)}
            ),
            errors=errors,
        )

    def _account_data(self, bed: CloudBed) -> dict[str, Any]:
        assert self._cloud
        return {
            CONF_DEVICE_ID: bed.id,
            CONF_EMAIL: self._email,
            CONF_REFRESH_TOKEN: self._cloud.refresh_token,
        }

    async def _async_request_code(self) -> dict[str, str]:
        self._cloud = GhostBedCloud(async_get_clientsession(self.hass))
        return await self._async_try_cloud(self._cloud.request_code(self._email))

    async def _async_try_cloud(self, call: Awaitable[None]) -> dict[str, str]:
        """Wait for a call to the cloud and return any errors."""
        try:
            await call
        except GhostBedAuthError as err:
            _LOGGER.debug("Could not sign in: %s", err)
            return {"base": "invalid_auth"}
        except GhostBedConnectionError as err:
            _LOGGER.debug("Could not reach the cloud: %s", err)
            return {"base": "cannot_reach_cloud"}
        except GhostBedError as err:
            _LOGGER.debug("The cloud refused: %s", err)
            return {"base": "refused"}
        except Exception:
            _LOGGER.exception("Unexpected error while signing in")
            return {"base": "unknown"}
        return {}

    async def _async_try_connect(
        self, info: BluetoothServiceInfoBleak
    ) -> dict[str, str]:
        client = GhostBedClient(info.device, now=dt_util.now)
        return await self._async_try_client(client, info.address)

    async def _async_try_client(
        self, client: BedClient, address: str
    ) -> dict[str, str]:
        """Connect to a bed and return any errors."""
        try:
            await client.connect()
        except GhostBedError as err:
            _LOGGER.debug("Could not connect to %s: %s", address, err)
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error while connecting")
            return {"base": "unknown"}
        await client.disconnect()
        return {}

    def _async_create_bed(self, info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        # It could have been added over Wi-Fi since it was found.
        if self._is_configured(info.address, info.name):
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=_title(info),
            data={CONF_ADDRESS: info.address, CONF_LOCAL_NAME: info.name},
        )


class GhostBedOptionsFlow(OptionsFlowWithReload):
    """Choose which connections to use, also while the bed is not connected."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(
            CONF_CONNECTION, ConnectionPreference.PREFER_BLUETOOTH
        )
        return self.async_show_form(
            step_id="init", data_schema=_connection_schema(current)
        )
