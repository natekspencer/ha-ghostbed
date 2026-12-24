"""Coordinators that keep a bed connected."""

import asyncio
import logging
from abc import abstractmethod
from contextlib import suppress
from datetime import datetime, timedelta
from typing import override

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothReachabilityIntent,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_LOCAL_NAME, CONF_REFRESH_TOKEN, DOMAIN
from .pyghostbed import (
    BedClient,
    BedState,
    GhostBedAuthError,
    GhostBedClient,
    GhostBedError,
    Side,
    commands,
    is_single_zone,
)
from .pyghostbed.cloud import GhostBedCloud
from .pyghostbed.cloud_client import GhostBedCloudClient

_LOGGER = logging.getLogger(__name__)

# Over Bluetooth, beds are also reconnected as soon as they are seen.
_RECONNECT_INTERVAL = timedelta(minutes=1)
_STATUS_TIMEOUT = 5

type GhostBedConfigEntry = ConfigEntry[GhostBedCoordinator]


class GhostBedCoordinator(DataUpdateCoordinator[BedState]):
    """Keep a bed connected and share its state.

    The bed sends its state by itself, so refreshing only connects if needed.
    """

    config_entry: GhostBedConfigEntry

    def __init__(self, hass: HomeAssistant, entry: GhostBedConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=_RECONNECT_INTERVAL,
        )
        self.address: str = entry.data[CONF_ADDRESS]
        single_zone = is_single_zone(entry.data[CONF_LOCAL_NAME])
        self.sides = (Side.LEFT,) if single_zone else tuple(Side)
        self.client: BedClient | None = None
        # Set while connecting, to wait for the bed's first report.
        self._reported: asyncio.Event | None = None
        self._shut_down = False

    @abstractmethod
    def _async_prepare_client(self) -> BedClient:
        """Return the client, ready to connect. Raises UpdateFailed if it cannot."""

    @callback
    def async_start(self) -> None:
        """Start keeping the bed's clock right."""
        # The clock is also set on connecting or with each command, but there may
        # be neither after a daylight saving change. This is after they happen.
        self.config_entry.async_on_unload(
            async_track_time_change(
                self.hass, self._async_sync_time, hour=4, minute=0, second=0
            )
        )

    @override
    async def async_shutdown(self) -> None:
        """Stop refreshing and disconnect."""
        self._shut_down = True
        await super().async_shutdown()
        if self.client:
            await self.client.disconnect()

    @override
    async def _async_update_data(self) -> BedState:
        """Connect if needed, and return the state."""
        if self.client and self.client.connected:
            return self.client.state
        client = self._async_prepare_client()
        if self.client is None:
            self.client = client
            client.subscribe(self._async_client_updated)

        self._reported = asyncio.Event()
        try:
            await client.connect()
            # Carry on without it, as a bed may only report when values change.
            with suppress(TimeoutError):
                async with asyncio.timeout(_STATUS_TIMEOUT):
                    await self._reported.wait()
            if not client.connected:
                raise GhostBedError("The connection was lost")
        except GhostBedAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="signed_out"
            ) from err
        except GhostBedError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        finally:
            self._reported = None
        return client.state

    @callback
    def _async_client_updated(self) -> None:
        """Handle a change of the state or the connection."""
        assert self.client
        if self._shut_down:
            return
        state = self.client.state
        if self._reported:
            loaded = state.unit is not None and state.left.power is not None
            if loaded or not self.client.connected:
                self._reported.set()
        elif self.client.connected:
            self.async_set_updated_data(state)
        else:
            _LOGGER.info("Lost the connection to %s", self.name)
            self.last_update_success = False
            self.async_update_listeners()
            self._async_reconnect()

    @callback
    def _async_reconnect(self) -> None:
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{self.name} reconnect"
        )

    async def _async_sync_time(self, now: datetime) -> None:
        if self.client and self.client.connected:
            try:
                await self.client.send(commands.sync_time(now))
            except GhostBedAuthError:
                self.config_entry.async_start_reauth(self.hass)
            except GhostBedError as err:
                _LOGGER.debug("Could not set the clock of %s: %s", self.name, err)


class GhostBedBluetoothCoordinator(GhostBedCoordinator):
    """Keep a bed connected over Bluetooth."""

    client: GhostBedClient | None

    @override
    @callback
    def async_start(self) -> None:
        """Also start watching for the bed."""
        super().async_start()
        self.config_entry.async_on_unload(
            bluetooth.async_register_callback(
                self.hass,
                self._async_seen,
                BluetoothCallbackMatcher(address=self.address, connectable=True),
                BluetoothScanningMode.PASSIVE,
            )
        )

    @override
    def _async_prepare_client(self) -> GhostBedClient:
        device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if device is None:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="device_not_found",
                translation_placeholders={
                    "reason": bluetooth.async_address_reachability_diagnostics(
                        self.hass, self.address, BluetoothReachabilityIntent.CONNECTION
                    )
                },
            )
        if self.client is None:
            return GhostBedClient(device, now=dt_util.now)
        self.client.device = device
        return self.client

    @callback
    def _async_seen(self, _: BluetoothServiceInfoBleak, __: BluetoothChange) -> None:
        """Reconnect when the bed comes back into range."""
        if not self._reported and not (self.client and self.client.connected):
            self._async_reconnect()


class GhostBedCloudCoordinator(GhostBedCoordinator):
    """Keep a bed connected over Wi-Fi, through GhostBed's cloud."""

    _cloud: GhostBedCloud | None = None
    _refresh_token = ""

    @override
    async def async_shutdown(self) -> None:
        """Also store a token that is on its way, for the next coordinator."""
        await super().async_shutdown()
        if self._cloud:
            await self._cloud.wait_until_renewed()

    @override
    def _async_prepare_client(self) -> BedClient:
        if self.client:
            return self.client
        data = self.config_entry.data
        self._refresh_token = data[CONF_REFRESH_TOKEN]
        self._cloud = GhostBedCloud(
            async_get_clientsession(self.hass),
            refresh_token=self._refresh_token,
            on_refresh_token=self._async_store_token,
        )
        return GhostBedCloudClient(self._cloud, data[CONF_DEVICE_ID], now=dt_util.now)

    @callback
    def _async_store_token(self, token: str) -> None:
        """Keep the newest token, as each one works only once."""
        entries = self.hass.config_entries
        replaced, self._refresh_token = self._refresh_token, token
        # In the meantime, the entry could be removed or the user sign in again.
        if (
            entries.async_get_entry(self.config_entry.entry_id)
            and self.config_entry.data[CONF_REFRESH_TOKEN] == replaced
        ):
            entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_REFRESH_TOKEN: token},
            )
