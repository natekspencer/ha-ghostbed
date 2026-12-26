"""Coordinator that keeps a bed connected, over Bluetooth or Wi-Fi."""

import asyncio
import logging
from collections import deque
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any, override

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
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_CONNECTION,
    CONF_LOCAL_NAME,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    ConnectionPreference,
    ConnectionType,
)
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
from .pyghostbed.changes import describe_changes
from .pyghostbed.cloud import GhostBedCloud
from .pyghostbed.cloud_client import GhostBedCloudClient
from .sleep import GhostBedSleepCoordinator
from .stays import StayTracker

_LOGGER = logging.getLogger(__name__)

# Over Bluetooth, beds are also reconnected as soon as they are seen.
_RECONNECT_INTERVAL = timedelta(minutes=1)
_STATUS_TIMEOUT = 5

# How long to leave a connection that failed while there is another, doubling each
# time. A connection that lasted for the longest of these starts over.
_FIRST_PAUSE = timedelta(minutes=5)
_LONGEST_PAUSE = timedelta(hours=1)

# When to suggest Wi-Fi to somebody who only uses Bluetooth.
_MANY_LOSSES = 5
_LOSSES_WITHIN = timedelta(days=1)
_LONG_LOSS = timedelta(minutes=15)

_PROBLEMS_KEPT = 20

# With the water near the limit, the bed changes its mind every few seconds.
_WATER_SETTLES = timedelta(minutes=5)

# How often to store how long somebody has been in bed.
_SAVE_INTERVAL = timedelta(minutes=5)

# How long somebody who changes the preference waits to hear that it does not work.
_PREFERENCE_TIMEOUT = 15
_NAMES = {ConnectionType.BLUETOOTH: "Bluetooth", ConnectionType.WIFI: "Wi-Fi"}
_SIGNED_OUT = "Signed out of GhostBed"

type GhostBedConfigEntry = ConfigEntry[GhostBedCoordinator]


@dataclass(frozen=True, slots=True)
class ConnectionProblem:
    """Something that went wrong with a connection."""

    time: datetime
    connection: ConnectionType
    problem: str


@dataclass(slots=True)
class ConnectionTroubles:
    """The recent problems of a bed's connections, mostly of Bluetooth."""

    losses: deque[datetime] = field(
        default_factory=lambda: deque[datetime](maxlen=_MANY_LOSSES)
    )
    unreachable_since: datetime | None = None
    problems: deque[ConnectionProblem] = field(
        default_factory=lambda: deque[ConnectionProblem](maxlen=_PROBLEMS_KEPT)
    )
    """What went wrong lately with either connection, for diagnostics."""

    def are_bad(self, now: datetime) -> bool:
        """Return whether another connection would help."""
        often = len(self.losses) == _MANY_LOSSES and (
            now - self.losses[0] < _LOSSES_WITHIN
        )
        since = self.unreachable_since
        return often or (since is not None and now - since >= _LONG_LOSS)


# Kept outside the coordinator, as each attempt to set up an entry has a new one.
_TROUBLES: HassKey[dict[str, ConnectionTroubles]] = HassKey(f"{DOMAIN}_troubles")


def _issue_id(entry_id: str) -> str:
    return f"unreliable_bluetooth_{entry_id}"


@callback
def async_get_problems(hass: HomeAssistant, entry_id: str) -> list[ConnectionProblem]:
    """Return what went wrong lately, also for an entry that is not loaded."""
    troubles = hass.data.get(_TROUBLES, {}).get(entry_id)
    return list(troubles.problems) if troubles else []


@callback
def async_forget_bluetooth_troubles(hass: HomeAssistant, entry_id: str) -> None:
    """Forget the Bluetooth problems of an entry, and its repair issue."""
    hass.data.get(_TROUBLES, {}).pop(entry_id, None)
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry_id))


def _stays_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    # These are vital signs, so only the user who runs Home Assistant can read them.
    return Store(hass, 1, f"{DOMAIN}.{entry_id}", private=True)


async def async_forget_stays(hass: HomeAssistant, entry_id: str) -> None:
    """Forget how long somebody was in bed."""
    await _stays_store(hass, entry_id).async_remove()


class GhostBedCoordinator(DataUpdateCoordinator[BedState]):
    """Keep a bed connected and share its state.

    The bed sends its state by itself, so refreshing only connects if needed. A bed
    that can use both connections uses one at a time. It changes to the other when
    that is lost, and back when the one the user prefers works again.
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
        self.device_id = ""
        """The bed in the device registry, set before any entity is added."""
        self.client: BedClient | None = None
        """The client in use, which may have lost its connection."""
        self._client_type: ConnectionType | None = None
        self._clients: dict[ConnectionType, BedClient] = {}
        # Those being connected, to wait for the bed's first report.
        self._reported: dict[ConnectionType, asyncio.Event] = {}
        self._connect_lock = asyncio.Lock()
        self._improving: asyncio.Task[None] | None = None
        self._connected_at = dt_util.utcnow()
        self._failures: dict[ConnectionType, int] = {}
        self._paused_until: dict[ConnectionType, datetime] = {}
        self._troubles = hass.data.setdefault(_TROUBLES, {}).setdefault(
            entry.entry_id, ConnectionTroubles()
        )
        self._cloud: GhostBedCloud | None = None
        self._refresh_token: str | None = entry.data.get(CONF_REFRESH_TOKEN)
        self.sleep: GhostBedSleepCoordinator | None = None
        """The sleep reports, if there is an account to get them from."""
        # It is None after the account was signed out, until the user signs in again.
        if CONF_REFRESH_TOKEN in entry.data:
            self._cloud = GhostBedCloud(
                async_get_clientsession(hass),
                refresh_token=self._refresh_token,
                on_refresh_token=self._async_store_token,
            )
            self.sleep = GhostBedSleepCoordinator(hass, entry, self._cloud, self.sides)
            if self._troubles.unreachable_since:
                # Such as when the account was added because of that. Failing to
                # connect can take a while, so use Wi-Fi first.
                self._pause(ConnectionType.BLUETOOTH)
        # The last problem that was logged for each, to not repeat it every minute.
        self._last_problem: dict[ConnectionType, str] = {}
        self._logged_state = BedState()
        self.water_low: bool | None = None
        """Whether the water is low, or was in the last few minutes."""
        self._water_fine_since: datetime | None = None
        self.stays = {side: StayTracker() for side in self.sides}
        """How long somebody is in bed on each side."""
        self._stays_store = _stays_store(hass, entry.entry_id)
        self._stays_saved = dt_util.utcnow()
        self._shut_down = False

    @property
    def has_both(self) -> bool:
        """Return whether the bed can use either connection."""
        # Without a Bluetooth address, a bed has its ID in the cloud instead.
        address_known = self.address != self.config_entry.data.get(CONF_DEVICE_ID)
        return self._cloud is not None and address_known

    @property
    def preference(self) -> ConnectionPreference:
        """Return which connections the user wants."""
        return ConnectionPreference(
            self.config_entry.options.get(
                CONF_CONNECTION, ConnectionPreference.PREFER_BLUETOOTH
            )
        )

    @property
    def connections(self) -> tuple[ConnectionType, ...]:
        """Return the connections to use, best first."""
        if self.has_both:
            return self.preference.order
        return (ConnectionType.WIFI if self._cloud else ConnectionType.BLUETOOTH,)

    @property
    def paused_until(self) -> dict[ConnectionType, datetime]:
        """Return the connections that failed, and until when the other goes first."""
        return {c: t for c, t in self._paused_until.items() if self._is_paused(c)}

    @property
    def connection(self) -> ConnectionType | None:
        """Return the connection in use, or None if the bed is not connected."""
        return self._client_type if self.client and self.client.connected else None

    async def async_set_preference(self, preference: ConnectionPreference) -> None:
        """Change which connections to use, and change to the best one.

        This raises HomeAssistantError if that one soon turns out not to work. The
        preference stays, and connecting is tried again as usual.
        """
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            options={**self.config_entry.options, CONF_CONNECTION: preference},
        )
        self._failures.clear()
        self._paused_until.clear()
        self._last_problem.clear()
        self.async_update_listeners()
        applying = self._async_run(self._async_apply_preference(), "preference")
        await asyncio.wait({applying}, timeout=_PREFERENCE_TIMEOUT)
        wanted = preference.order[0]
        problem = self._last_problem.get(wanted)
        if problem is None or self.connection is wanted:
            return
        if problem == _SIGNED_OUT:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="signed_out"
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="preference_not_working",
            translation_placeholders={
                "connection": _NAMES[wanted],
                "error": problem,
            },
        )

    async def async_load_stays(self) -> None:
        """Continue with how long somebody has been in bed, before a restart."""
        stored = await self._stays_store.async_load() or {}
        for side in self.sides:
            if data := stored.get(side.name.lower()):
                self.stays[side] = StayTracker.from_dict(data)

    def _stays_as_dict(self) -> dict[str, Any]:
        return {side.name.lower(): stay.as_dict() for side, stay in self.stays.items()}

    @callback
    def _async_update_stays(self, state: BedState | None) -> None:
        """Measure the time in bed. The state is None if the bed is not connected."""
        now = dt_util.utcnow()
        for side, stay in self.stays.items():
            stay.update(now, state.side(side) if state else None)
        if now - self._stays_saved >= _SAVE_INTERVAL:
            self._stays_saved = now
            self._stays_store.async_delay_save(self._stays_as_dict)

    @callback
    def async_start(self) -> None:
        """Start watching for the bed and keeping it connected."""
        entry = self.config_entry
        if self.address != entry.data.get(CONF_DEVICE_ID):
            entry.async_on_unload(
                bluetooth.async_register_callback(
                    self.hass,
                    self._async_seen,
                    BluetoothCallbackMatcher(address=self.address, connectable=True),
                    BluetoothScanningMode.PASSIVE,
                )
            )
        entry.async_on_unload(
            async_track_time_interval(self.hass, self._async_check, _RECONNECT_INTERVAL)
        )
        # The clock is also set on connecting or with each command, but there may
        # be neither after a daylight saving change. This is after they happen.
        entry.async_on_unload(
            async_track_time_change(
                self.hass, self._async_nightly, hour=4, minute=0, second=0
            )
        )

    @override
    async def async_shutdown(self) -> None:
        """Stop refreshing and disconnect."""
        save_stays = not self._shut_down and self.client
        self._shut_down = True
        try:
            if save_stays:
                self._async_update_stays(None)
                await self._stays_store.async_save(self._stays_as_dict())
        finally:
            await super().async_shutdown()
            for client in self._clients.values():
                await client.disconnect()
            if self._cloud:
                # Its token is stored for the next coordinator.
                await self._cloud.wait_until_renewed()

    @override
    async def _async_update_data(self) -> BedState:
        """Connect if needed, and return the state."""
        async with self._connect_lock:
            if self.client and self.client.connected:
                return self.client.state
            errors: dict[ConnectionType, Exception] = {}
            # Those that failed a short while ago go last.
            for connection in sorted(self.connections, key=self._is_paused):
                try:
                    client = await self._async_connect(connection)
                except GhostBedAuthError as err:
                    signed_out = ConfigEntryAuthFailed(
                        translation_domain=DOMAIN, translation_key="signed_out"
                    )
                    if len(self.connections) == 1:
                        raise signed_out from err
                    self.config_entry.async_start_reauth(self.hass)
                    errors[connection] = signed_out
                except (GhostBedError, UpdateFailed) as err:
                    errors[connection] = err
                else:
                    await self._async_use(connection, client)
                    return client.state
            self._async_check_troubles()
            if len(errors) == 1:
                [error] = errors.values()
                if isinstance(error, UpdateFailed):
                    raise error
                text = str(error)
            else:
                text = "; ".join(f"{key}: {error}" for key, error in errors.items())
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": text},
            )

    async def _async_connect(self, connection: ConnectionType) -> BedClient:
        """Connect in one way, and wait for the bed's status.

        The caller must hold the lock.
        """
        if self._shut_down:
            raise GhostBedError("The integration is stopping")
        started = self.hass.loop.time()
        try:
            client = self._async_prepare_client(connection)
            reported = self._reported[connection] = asyncio.Event()
            try:
                await client.connect()
                # Carry on without it, as a bed may only report when values change.
                with suppress(TimeoutError):
                    async with asyncio.timeout(_STATUS_TIMEOUT):
                        await reported.wait()
                if not client.connected:
                    raise GhostBedError("The connection was lost")
            except GhostBedError:
                self._pause(connection)
                raise
            finally:
                del self._reported[connection]
        except (GhostBedError, UpdateFailed) as err:
            self._async_add_problem(connection, err, self.hass.loop.time() - started)
            if connection is ConnectionType.BLUETOOTH:
                self._troubles.unreachable_since = (
                    self._troubles.unreachable_since or dt_util.utcnow()
                )
            raise
        if connection is ConnectionType.BLUETOOTH:
            self._troubles.unreachable_since = None
        self._last_problem.pop(connection, None)
        _LOGGER.debug(
            "%s: connected over %s in %.1f seconds",
            self.name,
            connection,
            self.hass.loop.time() - started,
        )
        return client

    @callback
    def _async_add_problem(
        self, connection: ConnectionType, error: Exception, seconds: float
    ) -> None:
        """Log and keep why a connection failed, unless it is the same as before."""
        problem, then = str(error), ""
        if isinstance(error, UpdateFailed):
            # The full text says how long ago the bed was seen, so it always differs.
            problem = "The bed is not in range"
        elif isinstance(error, GhostBedAuthError):
            problem = _SIGNED_OUT
        elif len(self.connections) > 1 and self._is_paused(connection):
            until = dt_util.as_local(self._paused_until[connection])
            then = f". The other connection goes first until {until:%H:%M:%S}"
        if self._last_problem.get(connection) == problem and not then:
            return
        self._last_problem[connection] = problem
        _LOGGER.debug(
            "%s: could not connect over %s after %.1f seconds: %s%s",
            self.name,
            connection,
            seconds,
            error,
            then,
        )
        self._async_keep_problem(connection, problem)

    @callback
    def _async_keep_problem(self, connection: ConnectionType, problem: str) -> None:
        self._troubles.problems.append(
            ConnectionProblem(dt_util.utcnow(), connection, problem)
        )

    @callback
    def _async_prepare_client(self, connection: ConnectionType) -> BedClient:
        client = self._clients.get(connection)
        if connection is ConnectionType.BLUETOOTH:
            device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if device is None:
                reason = bluetooth.async_address_reachability_diagnostics(
                    self.hass, self.address, BluetoothReachabilityIntent.CONNECTION
                )
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="device_not_found",
                    translation_placeholders={"reason": reason},
                )
            if isinstance(client, GhostBedClient):
                client.device = device
            else:
                client = GhostBedClient(device, now=dt_util.now)
        elif client is None:
            assert self._cloud
            client = GhostBedCloudClient(
                self._cloud, self.config_entry.data[CONF_DEVICE_ID], now=dt_util.now
            )
        if connection not in self._clients:
            self._clients[connection] = client
            client.subscribe(partial(self._async_client_updated, connection))
        return client

    async def _async_use(self, connection: ConnectionType, client: BedClient) -> None:
        """Use a client that has connected, and disconnect the one before it."""
        old, self.client = self.client, client
        if self._client_type not in (None, connection):
            _LOGGER.debug(
                "%s: now uses %s instead of %s",
                self.name,
                connection,
                self._client_type,
            )
        self._client_type = connection
        self._async_handle_state(client.state)
        self._connected_at = dt_util.utcnow()
        self._paused_until.pop(connection, None)
        # A lost connection may still have something to close.
        if old and old is not client:
            self.async_update_listeners()  # Waiting for a command can take a while.
            await old.wait_until_idle()
            await old.disconnect()

    async def _async_improve(self) -> None:
        """Change to a better connection than the one in use, if one works."""
        async with self._connect_lock:
            if self.connection is None:
                return  # Refreshing looks for any connection.
            for connection in self.connections:
                if connection is self.connection:
                    return
                if self._is_paused(connection):
                    continue
                try:
                    client = await self._async_connect(connection)
                except GhostBedAuthError:
                    self.config_entry.async_start_reauth(self.hass)
                except GhostBedError, UpdateFailed:
                    pass  # Already logged.
                else:
                    await self._async_use(connection, client)
                    self.async_set_updated_data(client.state)
                    return

    async def _async_apply_preference(self) -> None:
        await self._async_improve()
        if self.connection is None:
            await self.async_refresh()  # Without the delay between requests.
        elif self.connection not in self.connections:
            # The user turned this one off, even though the other does not work.
            client = self.client
            assert client
            await client.wait_until_idle()
            # By now, another may be in use or the user may have changed it back.
            if self.client is client and self.connection not in self.connections:
                await client.disconnect()

    def _is_paused(self, connection: ConnectionType) -> bool:
        until = self._paused_until.get(connection)
        return until is not None and dt_util.utcnow() < until

    def _pause(self, connection: ConnectionType) -> None:
        """Leave a connection that failed for a while, if there is another."""
        failures = self._failures.get(connection, 0)
        self._failures[connection] = failures + 1
        # The limit on the exponent only avoids huge numbers.
        pause = min(_FIRST_PAUSE * 2 ** min(failures, 10), _LONGEST_PAUSE)
        self._paused_until[connection] = dt_util.utcnow() + pause

    @callback
    def _async_client_updated(self, connection: ConnectionType) -> None:
        """Handle a change of a client's state or connection."""
        if self._shut_down:
            return
        client = self._clients[connection]
        if reported := self._reported.get(connection):
            state = client.state
            loaded = state.unit is not None and state.left.power is not None
            if loaded or not client.connected:
                reported.set()
        elif client is not self.client:
            return  # It was replaced.
        elif client.connected:
            self._async_handle_state(client.state)
            self.async_set_updated_data(client.state)
        else:
            self._async_lost(connection)

    @callback
    def _async_lost(self, connection: ConnectionType) -> None:
        now = dt_util.utcnow()
        lasted = timedelta(seconds=int((now - self._connected_at).total_seconds()))
        _LOGGER.info(
            "Lost the %s connection to %s after %s", connection, self.name, lasted
        )
        if connection in self.connections:  # If not, the user turned it off.
            self._async_keep_problem(connection, f"Lost after {lasted}")
            if now - self._connected_at >= _LONGEST_PAUSE:
                self._failures.pop(connection, None)
            self._pause(connection)
            if connection is ConnectionType.BLUETOOTH:
                self._troubles.losses.append(now)
                self._troubles.unreachable_since = now
                self._async_check_troubles()
        self._water_fine_since = None
        self._async_update_stays(None)
        self.last_update_success = False
        self.async_update_listeners()
        self._async_reconnect()

    @callback
    def _async_handle_state(self, state: BedState) -> None:
        self._async_log_changes(state)
        self._async_update_stays(state)
        if state.water_low or not self.water_low:
            self.water_low = state.water_low
            self._water_fine_since = None
        elif state.water_low is None:  # Not known yet after connecting.
            self._water_fine_since = None
        elif self._water_fine_since is None:
            self._water_fine_since = dt_util.utcnow()

    @callback
    def _async_check_water(self) -> None:
        """Stop reporting low water once it has been fine for a while."""
        since = self._water_fine_since
        if since and dt_util.utcnow() - since >= _WATER_SETTLES:
            self.water_low = False
            self._water_fine_since = None
            self.async_update_listeners()

    @callback
    def _async_log_changes(self, state: BedState) -> None:
        """Log what changed in words. The library can log the messages themselves."""
        if not _LOGGER.isEnabledFor(logging.DEBUG):
            return
        changes = describe_changes(self._logged_state, state)
        self._logged_state = state
        if changes:
            _LOGGER.debug("%s: %s", self.name, ", ".join(changes))

    @callback
    def _async_check_troubles(self) -> None:
        """Suggest adding Wi-Fi if Bluetooth keeps failing."""
        entry_id = self.config_entry.entry_id
        if self._cloud or not self._troubles.are_bad(dt_util.utcnow()):
            ir.async_delete_issue(self.hass, DOMAIN, _issue_id(entry_id))
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            _issue_id(entry_id),
            data={"entry_id": entry_id},
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="unreliable_bluetooth",
            translation_placeholders={"name": self.config_entry.title},
        )

    @callback
    def _async_check(self, _: datetime | None = None) -> None:
        """Look for a better connection, and at how Bluetooth is doing."""
        self._async_check_troubles()
        self._async_check_water()
        if self.client and self.client.connected:
            self._async_update_stays(self.client.state)
        if (
            self.connection is not None
            and self.connection is not self.connections[0]
            and not self._is_paused(self.connections[0])
            and (self._improving is None or self._improving.done())
        ):
            self._improving = self._async_run(self._async_improve(), "improve")

    @callback
    def _async_seen(self, _: BluetoothServiceInfoBleak, __: BluetoothChange) -> None:
        """Use Bluetooth when the bed comes into range."""
        if ConnectionType.BLUETOOTH not in self.connections or self._reported:
            return
        if self.connection is None:
            self._async_reconnect()
        else:
            self._async_check()

    @callback
    def _async_reconnect(self) -> None:
        self._async_run(self.async_request_refresh(), "reconnect")

    @callback
    def _async_run(
        self, target: Coroutine[Any, Any, None], name: str
    ) -> asyncio.Task[None]:
        return self.config_entry.async_create_background_task(
            self.hass, target, f"{self.name} {name}"
        )

    async def _async_nightly(self, now: datetime) -> None:
        """Set the bed's clock, and keep the account signed in."""
        if self.client and self.client.connected:
            try:
                await self.client.send(commands.sync_time(now))
            except GhostBedAuthError:
                self.config_entry.async_start_reauth(self.hass)
            except GhostBedError as err:
                _LOGGER.debug("Could not set the clock of %s: %s", self.name, err)
        if self._cloud and self.connection is not ConnectionType.WIFI:
            # How long an unused sign-in lasts is not known, and it is no use to find
            # out that it has ended when Bluetooth fails.
            try:
                await self._cloud.beds()
            except GhostBedAuthError:
                self.config_entry.async_start_reauth(self.hass)
            except GhostBedError as err:
                _LOGGER.debug("Could not check the account: %s", err)

    @callback
    def _async_store_token(self, token: str | None) -> None:
        """Keep the newest token, or none once it is refused.

        Each one works only once. Trying one again, such as after a restart, would
        sign out everything else that uses the account.
        """
        entries = self.hass.config_entries
        replaced, self._refresh_token = self._refresh_token, token
        # In the meantime, the entry could be removed or the user sign in again.
        if (
            entries.async_get_entry(self.config_entry.entry_id)
            and self.config_entry.data.get(CONF_REFRESH_TOKEN) == replaced
        ):
            entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_REFRESH_TOKEN: token},
            )
