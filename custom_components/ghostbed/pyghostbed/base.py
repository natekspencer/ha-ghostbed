"""What the Bluetooth and Wi-Fi clients share."""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime, time

from . import commands
from .const import ClimateResponse, Side, TemperatureUnit
from .exceptions import GhostBedError
from .frame import RawMessage
from .messages import parse_message
from .schedule import Schedule
from .state import BedState

# Every message, as it was sent. The bed repeats all of them every 1.5 seconds, so this
# is not below the integration's logger, and has to be turned on by itself.
_RAW_LOGGER = logging.getLogger("pyghostbed.raw")

# The bed's MQTT server and login. Logs are often shared, so it is left out.
_PRIVATE_CODES = frozenset({0x50})


def describe(message: RawMessage) -> str:
    """Return a message for the log, without anything private."""
    if message.code in _PRIVATE_CODES:
        return f"{message.code:02X} ({len(message.payload)} bytes not shown)"
    return f"{message.code:02X} {message.payload.hex(' ')}".rstrip()


def log_raw(action: str, *messages: RawMessage) -> None:
    """Log messages for developers."""
    if _RAW_LOGGER.isEnabledFor(logging.DEBUG):
        _RAW_LOGGER.debug("%s %s", action, ", ".join(describe(m) for m in messages))


def local_now() -> datetime:
    """Return the time in this computer's time zone."""
    return datetime.now().astimezone()


class BedClient(ABC):
    """A connection to one bed.

    It does not reconnect by itself. Subscribe to hear when the connection is
    lost, then call connect() again.
    """

    def __init__(self, now: Callable[[], datetime]) -> None:
        """Initialize the client.

        The bed's clock is set from now, which must return a timezone-aware
        datetime in the bed's time zone.
        """
        self._now = now
        self._connect_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._state = BedState()

    @property
    @abstractmethod
    def connected(self) -> bool:
        """Return whether the bed is connected."""

    @abstractmethod
    async def connect(self) -> None:
        """Connect to the bed. Its status arrives through subscribe()."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect. This waits for a connect() in progress."""

    @abstractmethod
    async def _write(self, *messages: RawMessage) -> None:
        """Send messages together. The caller must hold the write lock."""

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

    async def wait_until_idle(self) -> None:
        """Wait for any commands that are being sent."""
        async with self._write_lock:
            pass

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

    async def _write_and_apply(self, message: RawMessage) -> None:
        """Write a command that replaces several values at once.

        The state is updated without waiting for the bed to report it.
        Otherwise, changing the values in quick succession would undo the first
        change. These commands have the same format as the bed's reports.
        """
        await self._write(message)
        self._receive(message)

    def _receive(self, *messages: RawMessage) -> None:
        """Update the state, telling listeners once if it changed."""
        state = self._state
        for raw in messages:
            message = parse_message(raw)
            if message is None:
                log_raw("Ignored", raw)
                continue
            log_raw("Received", raw)
            state = state.apply(message)
        if state != self._state:
            self._state = state
            self._notify_listeners()

    def _notify_listeners(self) -> None:
        for listener in tuple(self._listeners):
            listener()
