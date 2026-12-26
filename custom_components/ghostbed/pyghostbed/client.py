"""Bluetooth connection to a bed."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.service import BleakGATTServiceCollection
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from . import commands
from .base import BedClient, local_now, log_raw
from .const import NOTIFY_UUID, WRITE_UUID
from .exceptions import GhostBedConnectionError
from .frame import FrameDecoder, RawMessage, encode_frame
from .state import BedState

_LOGGER = logging.getLogger(__name__)

# EOFError and OSError happen when the connection to BlueZ itself is lost.
_BLUETOOTH_ERRORS = (BleakError, EOFError, OSError, TimeoutError)

# A real bed repeats its whole status every 1.5 seconds, but has been seen to go silent
# for hours while connected, with somebody's last heart rate. So ask after this many
# seconds, as another version may only report changes, and then wait for the reply.
_SILENT_AFTER = 60
_REPLY_TIMEOUT = 10


class Connection(Protocol):
    """The parts of BleakClient that GhostBedClient uses."""

    @property
    def is_connected(self) -> bool:
        """Return whether the device is connected."""

    @property
    def services(self) -> BleakGATTServiceCollection:
        """Return the device's services."""

    async def start_notify(
        self,
        char_specifier: BleakGATTCharacteristic,
        callback: Callable[[BleakGATTCharacteristic, bytearray], None],
        /,
    ) -> None:
        """Subscribe to a characteristic."""

    async def write_gatt_char(
        self, char_specifier: BleakGATTCharacteristic, data: bytes, response: bool, /
    ) -> None:
        """Write to a characteristic."""

    async def disconnect(self) -> None:
        """Disconnect from the device."""


type Connector = Callable[[BLEDevice, Callable[[Any], None]], Awaitable[Connection]]
"""Connects to a device. The callback takes the connection when it is lost."""


async def _connect_with_bleak(
    device: BLEDevice, disconnected: Callable[[BleakClient], None]
) -> Connection:
    return await establish_connection(
        BleakClientWithServiceCache,
        device,
        device.name or device.address,
        disconnected,
    )


class GhostBedClient(BedClient):
    """A Bluetooth connection to one bed.

    It does not reconnect by itself. Subscribe to hear when the connection is
    lost, then call connect() again. A bed that goes silent is disconnected.
    """

    def __init__(
        self,
        device: BLEDevice,
        *,
        connector: Connector = _connect_with_bleak,
        now: Callable[[], datetime] = local_now,
    ) -> None:
        """Initialize the client.

        The bed's clock is set from now, which must return a timezone-aware
        datetime in the bed's time zone.
        """
        super().__init__(now)
        self.device = device
        """The device to use the next time connect() is called."""
        self._connector = connector
        self._connection: Connection | None = None
        self._decoder = FrameDecoder()
        self._watchdog: asyncio.Task[None] | None = None
        self._heard = asyncio.Event()

    @property
    def connected(self) -> bool:
        """Return whether the bed is connected."""
        return self._connection is not None and self._connection.is_connected

    async def connect(self) -> None:
        """Connect, set the bed's clock and ask for its status.

        The status arrives later, through subscribe().
        """
        async with self._connect_lock:
            if self.connected:
                return
            try:
                connection = await self._connector(self.device, self._on_disconnect)
            except _BLUETOOTH_ERRORS as err:
                raise GhostBedConnectionError(f"Could not connect: {err}") from err
            self._decoder.reset()
            self._state = BedState()
            self._connection = connection
            try:
                await self._start(connection)
            except BaseException:
                await self._close()
                raise
            self._watchdog = asyncio.create_task(self._watch(connection))
        self._notify_listeners()

    async def disconnect(self) -> None:
        """Disconnect. This waits for a connect() in progress."""
        async with self._connect_lock:
            await self._close()

    async def _start(self, connection: Connection) -> None:
        try:
            notify = connection.services.get_characteristic(NOTIFY_UUID)
            if notify is None:
                raise GhostBedConnectionError("This device is not a Climate Pro")
            await connection.start_notify(notify, self._on_notification)
        except _BLUETOOTH_ERRORS as err:
            raise GhostBedConnectionError(f"Could not subscribe: {err}") from err
        await self.send(commands.sync_time(self._now()))
        await self.send(commands.request_status())

    async def _close(self) -> None:
        connection, self._connection = self._connection, None
        self._stop_watching()
        if connection is None:
            return
        try:
            await connection.disconnect()
        except _BLUETOOTH_ERRORS as err:
            _LOGGER.debug("Error while disconnecting: %s", err)
        finally:
            self._notify_listeners()

    async def _watch(self, connection: Connection) -> None:
        """Disconnect if the bed goes silent."""
        while await self._hears(_SILENT_AFTER) or await self._replies():
            pass
        async with self._connect_lock:
            if connection is self._connection:
                _LOGGER.debug("The bed is silent, so it is disconnected")
                self._watchdog = None  # Closing would cancel this.
                await self._close()

    async def _hears(self, seconds: float) -> bool:
        self._heard.clear()
        try:
            async with asyncio.timeout(seconds):
                await self._heard.wait()
        except TimeoutError:
            return False
        return True

    async def _replies(self) -> bool:
        self._heard.clear()
        try:
            async with asyncio.timeout(_REPLY_TIMEOUT):
                await self.send(commands.request_status())
                await self._heard.wait()
        except GhostBedConnectionError, TimeoutError:
            return False
        return True

    def _stop_watching(self) -> None:
        watchdog, self._watchdog = self._watchdog, None
        if watchdog:
            watchdog.cancel()

    async def _write(self, *messages: RawMessage) -> None:
        """Write a frame. The caller must hold the write lock."""
        frame = encode_frame(*messages)
        log_raw("Sending", *messages)
        connection = self._connection
        if connection is None or not connection.is_connected:
            raise GhostBedConnectionError("The bed is not connected")
        try:
            write = connection.services.get_characteristic(WRITE_UUID)
            if write is None:
                raise GhostBedConnectionError("This device is not a Climate Pro")
            await connection.write_gatt_char(write, frame, "write" in write.properties)
        except _BLUETOOTH_ERRORS as err:
            raise GhostBedConnectionError(f"Could not send: {err}") from err

    def _on_notification(self, _: BleakGATTCharacteristic, data: bytearray) -> None:
        self._heard.set()
        self._receive(*self._decoder.feed(bytes(data)))

    def _on_disconnect(self, connection: Any) -> None:
        # Ignore connections that were closed on purpose or already replaced.
        if connection is self._connection:
            self._connection = None
            self._stop_watching()
            self._notify_listeners()
