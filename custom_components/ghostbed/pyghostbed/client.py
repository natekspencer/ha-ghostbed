"""Bluetooth connection to a bed."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, time
from typing import Any, Protocol

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.service import BleakGATTServiceCollection
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from . import commands
from .const import NOTIFY_UUID, WRITE_UUID, ClimateResponse, Side, TemperatureUnit
from .exceptions import GhostBedConnectionError, GhostBedError
from .frame import FrameDecoder, RawMessage, encode_frame
from .messages import parse_message
from .schedule import Schedule
from .state import BedState

_LOGGER = logging.getLogger(__name__)

# EOFError and OSError happen when the connection to BlueZ itself is lost.
_BLUETOOTH_ERRORS = (BleakError, EOFError, OSError, TimeoutError)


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


# The bed's MQTT server and login. Logs are often shared, so it is left out.
_PRIVATE_CODES = frozenset({0x50})


def _describe(message: RawMessage) -> str:
    if message.code in _PRIVATE_CODES:
        return f"{message.code:02X} ({len(message.payload)} bytes not shown)"
    return f"{message.code:02X} {message.payload.hex(' ')}".rstrip()


def _local_now() -> datetime:
    return datetime.now().astimezone()


class GhostBedClient:
    """A connection to one bed.

    It does not reconnect by itself. Subscribe to hear when the connection is
    lost, then call connect() again.
    """

    def __init__(
        self,
        device: BLEDevice,
        *,
        connector: Connector = _connect_with_bleak,
        now: Callable[[], datetime] = _local_now,
    ) -> None:
        """Initialize the client.

        The bed's clock is set from now, which must return a timezone-aware
        datetime in the bed's time zone.
        """
        self.device = device
        """The device to use the next time connect() is called."""
        self._connector = connector
        self._now = now
        self._connection: Connection | None = None
        self._connect_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._decoder = FrameDecoder()
        self._listeners: list[Callable[[], None]] = []
        self._state = BedState()

    @property
    def connected(self) -> bool:
        """Return whether the bed is connected."""
        return self._connection is not None and self._connection.is_connected

    @property
    def state(self) -> BedState:
        """Return what the bed has reported since it was last connected."""
        return self._state

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call listener when the state or connection changes.

        Returns a function that removes the listener.
        """
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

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
        self._notify_listeners()

    async def disconnect(self) -> None:
        """Disconnect. This waits for a connect() in progress."""
        async with self._connect_lock:
            await self._close()

    async def send(self, *messages: RawMessage) -> None:
        """Send messages from the commands module in one frame."""
        async with self._write_lock:
            await self._write(*messages)

    async def set_temperature(self, side: Side, temperature: int) -> None:
        """Set a side's target, in the bed's unit."""
        await self.send(commands.set_temperature(side, temperature, self._unit()))

    async def set_schedule(self, side: Side, schedule: Schedule) -> None:
        """Set a side's schedule, in the bed's unit."""
        await self.send(commands.set_schedule(side, schedule, self._unit()))

    async def set_boost(self, side: Side, minutes: int) -> None:
        """Boost one side and leave the other as it is. Zero turns it off."""
        async with self._write_lock:
            left = self._state.left.boost_remaining or 0
            right = self._state.right.boost_remaining or 0
            if side is Side.LEFT:
                left = minutes
            else:
                right = minutes
            await self._write_and_apply(
                commands.set_boost(left_minutes=left, right_minutes=right)
            )

    async def set_climate_response(self, side: Side, response: ClimateResponse) -> None:
        """Set one side's climate response and leave the other as it is.

        Like the official app, this sets the other side to standard if the bed
        has not reported it.
        """
        async with self._write_lock:
            left = self._state.left.climate_response or ClimateResponse.STANDARD
            right = self._state.right.climate_response or ClimateResponse.STANDARD
            if side is Side.LEFT:
                left = response
            else:
                right = response
            await self._write_and_apply(commands.set_climate_response(left, right))

    async def set_daily_hygiene(
        self, *, enabled: bool | None = None, start: time | None = None
    ) -> None:
        """Change the daily hygiene cycle. None leaves a value as it is."""
        async with self._write_lock:
            if enabled is None:
                enabled = self._state.daily_hygiene_enabled
            if start is None:
                start = self._state.daily_hygiene_start
            if enabled is None or start is None:
                raise GhostBedError("The bed has not reported its daily hygiene yet")
            await self._write_and_apply(
                commands.set_daily_hygiene(enabled, start, self._now())
            )

    def _unit(self) -> TemperatureUnit:
        if self._state.unit is None:
            raise GhostBedError("The bed has not reported its temperature unit yet")
        return self._state.unit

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
        if connection is None:
            return
        try:
            await connection.disconnect()
        except _BLUETOOTH_ERRORS as err:
            _LOGGER.debug("Error while disconnecting: %s", err)
        finally:
            self._notify_listeners()

    async def _write(self, *messages: RawMessage) -> None:
        """Write a frame. The caller must hold the write lock."""
        frame = encode_frame(*messages)
        _LOGGER.debug("Sending %s", ", ".join(_describe(m) for m in messages))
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

    async def _write_and_apply(self, message: RawMessage) -> None:
        """Write a command that replaces several values at once.

        The state is updated without waiting for the bed to report it.
        Otherwise, changing the values in quick succession would undo the first
        change. These commands have the same format as the bed's reports.
        """
        await self._write(message)
        self._receive(message)

    def _on_notification(self, _: BleakGATTCharacteristic, data: bytearray) -> None:
        for raw in self._decoder.feed(bytes(data)):
            self._receive(raw)

    def _receive(self, raw: RawMessage) -> None:
        message = parse_message(raw)
        if message is None:
            _LOGGER.debug("Ignored %s", _describe(raw))
            return
        _LOGGER.debug("Received %s", _describe(raw))
        state = self._state.apply(message)
        if state != self._state:
            self._state = state
            self._notify_listeners()

    def _on_disconnect(self, connection: Any) -> None:
        # Ignore connections that were closed on purpose or already replaced.
        if connection is self._connection:
            self._connection = None
            self._notify_listeners()

    def _notify_listeners(self) -> None:
        for listener in tuple(self._listeners):
            listener()
