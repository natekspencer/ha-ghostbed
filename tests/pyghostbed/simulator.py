"""A simulated bed, for developing and testing without the real thing.

Pass its device and connect method to GhostBedClient. The message formats come
from the official app. Like a real bed with firmware 4.1.87, it reports mode FE
when no hygiene cycle is running, and zeros for a schedule that was never set
up. A real bed also sends its full status every 1.5 seconds; call report() for
that. The rest is guesswork: how fast temperatures change, and what turning a
side off or changing the unit does. It stores schedules but does not run them.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.service import BleakGATTService, BleakGATTServiceCollection
from bleak.exc import BleakError

from custom_components.ghostbed.pyghostbed.const import (
    NOTIFY_UUID,
    SERVICE_UUID,
    WRITE_UUID,
    Code,
    ErrorCode,
    Mode,
    Side,
    TemperatureUnit,
)
from custom_components.ghostbed.pyghostbed.frame import (
    FrameDecoder,
    RawMessage,
    encode_frame,
)

_NO_VALUE = 0xFF
_IDLE_MODE = 0xFE
_SCHEDULE_SIZE = 51
_MAX_WRITE = 509
_AMBIENT = {TemperatureUnit.CELSIUS: 21, TemperatureUnit.FAHRENHEIT: 70}
_HYGIENE_MINUTES = {Mode.HYGIENE: 4 * 60, Mode.DAILY_HYGIENE: 60}
_SCHEDULE_TEMPERATURES = (6, 9, 12)

# Shorter commands are ignored.
_MINIMUM_SIZES: dict[int, int] = {
    Code.SYNC_TIME: 4,
    Code.SETTINGS: 4,
    Code.POWER: 2,
    Code.TEMPERATURE: 2,
    Code.MODE: 2,
    Code.TIMER: 11,
    Code.DAILY_HYGIENE: 7,
    Code.SCHEDULE_LEFT: 17,
    Code.SCHEDULE_RIGHT: 17,
    Code.RESPONSE: 2,
    Code.RUN_SELF_TEST: 1,
    Code.BOOST: 6,
}


@dataclass(slots=True)
class SimulatedSide:
    """One side of a simulated bed. Call SimulatedBed.report() after changes."""

    power: bool = False
    current_temperature: int = 75
    target_temperature: int = 70
    mode: int = Mode.NORMAL
    heart_rate: int = 0
    breathing_rate: int = 0
    timer_remaining: int = 0
    timer_total: int = 0
    boost_remaining: int = 0
    climate_response: int = 0
    schedule: bytes | None = None
    hygiene_remaining: int = 0

    def turn_off(self) -> None:
        """Turn the side off, ending whatever was running."""
        self.power = False
        self.mode = Mode.NORMAL
        self.timer_remaining = self.timer_total = 0
        self.boost_remaining = self.hygiene_remaining = 0

    def goal(self, unit: TemperatureUnit) -> int:
        """Return the temperature the side is moving toward."""
        if not self.power:
            return _AMBIENT[unit]
        if self.mode in _HYGIENE_MINUTES:
            return unit.max_temperature
        return self.target_temperature


class SimulatedConnection:
    """A connection to a simulated bed, used in place of a BleakClient."""

    def __init__(self, bed: SimulatedBed, disconnected: Callable[[Any], None]):
        """Initialize the connection."""
        self._bed = bed
        self._disconnected = disconnected
        self._decoder = FrameDecoder()
        self._callback: Callable[[BleakGATTCharacteristic, bytearray], None] | None = (
            None
        )
        self._connected = True
        self._services = BleakGATTServiceCollection()
        service = BleakGATTService(None, 1, SERVICE_UUID)
        self._services.add_service(service)
        self._notify = BleakGATTCharacteristic(
            None, 2, NOTIFY_UUID, ["notify"], lambda: _MAX_WRITE, service
        )
        self._write = BleakGATTCharacteristic(
            None,
            4,
            WRITE_UUID,
            ["write" if bed.write_with_response else "write-without-response"],
            lambda: _MAX_WRITE,
            service,
        )
        for characteristic in (self._notify, self._write):
            self._services.add_characteristic(characteristic)

    @property
    def is_connected(self) -> bool:
        """Return whether the bed is connected."""
        return self._connected

    @property
    def services(self) -> BleakGATTServiceCollection:
        """Return the bed's services."""
        return self._services

    async def start_notify(
        self,
        char_specifier: BleakGATTCharacteristic,
        callback: Callable[[BleakGATTCharacteristic, bytearray], None],
    ) -> None:
        """Subscribe to the bed's reports."""
        self._check(char_specifier, self._notify)
        self._callback = callback

    async def write_gatt_char(
        self, char_specifier: BleakGATTCharacteristic, data: bytes, response: bool
    ) -> None:
        """Send data to the bed."""
        self._check(char_specifier, self._write)
        if response != self._bed.write_with_response:
            raise BleakError("Write type not supported")
        if self._bed.fail_writes:
            raise BleakError("Simulated write failure")
        for message in self._decoder.feed(data):
            self._bed.handle(message)

    async def disconnect(self) -> None:
        """Disconnect from the bed."""
        self.drop()

    def drop(self) -> None:
        """Close the connection and report that it was lost."""
        if self._connected:
            self._connected = False
            self._disconnected(self)

    def notify(self, frame: bytes) -> None:
        """Send a frame to the subscriber, split to the bed's chunk size."""
        size = self._bed.chunk_size
        loop = asyncio.get_running_loop()
        for start in range(0, len(frame), size):
            loop.call_soon(self._deliver, bytearray(frame[start : start + size]))

    def _deliver(self, data: bytearray) -> None:
        if self._connected and self._callback:
            self._callback(self._notify, data)

    def _check(
        self, actual: BleakGATTCharacteristic, expected: BleakGATTCharacteristic
    ) -> None:
        if not self._connected:
            raise BleakError("Not connected")
        if actual is not expected:
            raise BleakError(f"Operation not supported on {actual.uuid}")


@dataclass(kw_only=True)
class SimulatedBed:
    """A simulated bed, which accepts one connection at a time.

    Change its attributes to set up a situation, then call report() to send
    them to the client.
    """

    device: BLEDevice = field(
        default_factory=lambda: BLEDevice("00:00:5E:00:53:01", "GB_B1_SIMULATED", None)
    )
    left: SimulatedSide = field(default_factory=SimulatedSide)
    right: SimulatedSide = field(default_factory=SimulatedSide)
    unit: TemperatureUnit = TemperatureUnit.FAHRENHEIT
    error: int = ErrorCode.NONE
    muted: bool = False
    double_bed: bool = False
    daily_hygiene: bytes = b"\x00\x0c\x00"
    """Whether daily hygiene is enabled, then its start hour and minute."""
    clock: datetime | None = None
    """The local time the client last set, without a time zone."""

    available: bool = True
    """Whether connecting succeeds."""
    fail_writes: bool = False
    """Whether writing to the bed fails."""
    write_with_response: bool = True
    """Which of the two write types the bed supports."""
    chunk_size: int = 244
    """The most bytes to send in one notification."""
    received: list[RawMessage] = field(default_factory=list)
    """Every message the bed has been sent."""

    _connection: SimulatedConnection | None = field(default=None, init=False)

    @property
    def connected(self) -> bool:
        """Return whether a client is connected."""
        return self._connection is not None and self._connection.is_connected

    def side(self, side: Side) -> SimulatedSide:
        """Return one side of the bed."""
        return self.left if side is Side.LEFT else self.right

    async def connect(
        self, device: BLEDevice, disconnected: Callable[[Any], None]
    ) -> SimulatedConnection:
        """Connect to the bed. Pass this method to GhostBedClient."""
        if not self.available or device.address != self.device.address:
            raise BleakError("Device not found")
        if self.connected:
            raise BleakError("The bed already has a connection")
        self._connection = SimulatedConnection(self, disconnected)
        return self._connection

    def drop_connection(self) -> None:
        """Lose the connection, as when the bed goes out of range."""
        if self._connection:
            self._connection.drop()

    def send(self, *messages: RawMessage) -> None:
        """Send messages to the client in one frame, if one is connected."""
        if self._connection and self._connection.is_connected:
            self._connection.notify(encode_frame(*messages))

    def report(self) -> None:
        """Send everything about the bed to the client."""
        self.send(
            self._settings(),
            self._climate(),
            self._fault(),
            self._vitals(),
            *self._timers(),
            self._boost(),
            self._climate_response(),
            self._daily_hygiene(),
            RawMessage(Code.AMBIENT, bytes((_AMBIENT[self.unit],))),
            RawMessage(Code.DOUBLE_BED, bytes((self.double_bed,))),
            RawMessage(Code.FIRMWARE_VERSION, b"1.0.0"),
            RawMessage(Code.BLUETOOTH_VERSION, b"1.0.0"),
        )
        # Both schedules do not fit in the frame above.
        for side in Side:
            self._report_schedule(side)

    def advance(self, minutes: int) -> None:
        """Let time pass, then send the values that change with it."""
        for _ in range(minutes):
            for side in (self.left, self.right):
                self._advance_side(side)
            if self.clock:
                self.clock += timedelta(minutes=1)
        self.send(self._climate(), self._vitals(), *self._timers(), self._boost())

    def _advance_side(self, side: SimulatedSide) -> None:
        step = 2 if side.boost_remaining else 1
        difference = side.goal(self.unit) - side.current_temperature
        side.current_temperature += max(-step, min(step, difference))
        side.boost_remaining = max(0, side.boost_remaining - 1)
        if side.hygiene_remaining:
            side.hygiene_remaining -= 1
            if not side.hygiene_remaining:
                side.mode = Mode.NORMAL
        if side.timer_remaining:
            side.timer_remaining -= 1
            if not side.timer_remaining:
                side.turn_off()

    def handle(self, message: RawMessage) -> None:
        """Act on a message from the client."""
        self.received.append(message)
        payload = message.payload
        if len(payload) < _MINIMUM_SIZES.get(message.code, 0):
            return
        match message.code:
            case Code.SYNC_TIME:
                # The clock arrives as local time in a UTC+8 time zone.
                utc = datetime.fromtimestamp(int.from_bytes(payload[:4]), UTC)
                self.clock = utc.replace(tzinfo=None) + timedelta(hours=8)
            case Code.SETTINGS:
                self._handle_settings(payload)
            case Code.POWER:
                for side, power in zip((self.left, self.right), payload, strict=False):
                    if power == 1:
                        side.power = True
                    elif power == 0:
                        side.turn_off()
                self.send(self._climate(), *self._timers(), self._boost())
            case Code.TEMPERATURE if payload[0] in (0, 1):
                self.side(Side(payload[0])).target_temperature = payload[1]
                self.send(self._climate())
            case Code.MODE if payload[0] in (0, 1):
                side = self.side(Side(payload[0]))
                side.mode = payload[1]
                side.hygiene_remaining = next(
                    (m for mode, m in _HYGIENE_MINUTES.items() if mode == side.mode), 0
                )
                if side.hygiene_remaining:
                    side.power = True
                self.send(self._climate())
            case Code.TIMER if payload[0] in (0, 1):
                side = self.side(Side(payload[0]))
                minutes = int.from_bytes(payload[9:11]) if payload[1] == 1 else 0
                side.timer_total = side.timer_remaining = minutes
                self.send(*self._timers())
            case Code.BOOST:
                for side, start in ((self.left, 0), (self.right, 3)):
                    minutes = int.from_bytes(payload[start + 1 : start + 3])
                    side.boost_remaining = minutes if payload[start] == 1 else 0
                self.send(self._boost())
            case Code.RESPONSE:
                self.left.climate_response, self.right.climate_response = payload[:2]
                self.send(self._climate_response())
            case Code.SCHEDULE_LEFT:
                self.left.schedule = payload
                self._report_schedule(Side.LEFT)
            case Code.SCHEDULE_RIGHT:
                self.right.schedule = payload
                self._report_schedule(Side.RIGHT)
            case Code.DAILY_HYGIENE:
                self.daily_hygiene = payload[:3]
                self.send(self._daily_hygiene())
            case Code.RUN_SELF_TEST:
                # One step in progress, then complete with no faults.
                for step in (1, 254):
                    self.send(RawMessage(Code.SELF_TEST, bytes((step, *(0,) * 10))))

    def _handle_settings(self, payload: bytes) -> None:
        if payload[:4] == b"\xff" * 4:
            self.report()
            return
        if payload[0] in (0, 1):
            self.muted = payload[0] == 0
        if payload[1] in (0, 1):
            self._set_unit(TemperatureUnit(payload[1]))
        self.send(self._settings(), self._climate())

    def _set_unit(self, unit: TemperatureUnit) -> None:
        if unit is self.unit:
            return
        self.unit = unit

        def convert(value: int) -> int:
            if unit is TemperatureUnit.CELSIUS:
                return round((value - 32) * 5 / 9)
            return round(value * 9 / 5 + 32)

        for index, side in zip(Side, (self.left, self.right), strict=True):
            side.current_temperature = convert(side.current_temperature)
            side.target_temperature = convert(side.target_temperature)
            if side.schedule is not None:
                schedule = bytearray(side.schedule)
                for offset in _SCHEDULE_TEMPERATURES:
                    schedule[offset] = convert(schedule[offset])
                side.schedule = bytes(schedule)
                self._report_schedule(index)

    def _climate(self) -> RawMessage:
        left, right = self.left, self.right
        water_low = self.error == ErrorCode.WATER_LOW
        return RawMessage(
            Code.CLIMATE,
            bytes(
                (
                    left.power,
                    right.power,
                    left.current_temperature,
                    left.target_temperature,
                    right.current_temperature,
                    right.target_temperature,
                    self._mode(left),
                    self._mode(right),
                    water_low,
                    water_low,
                    self._heating(left),
                    self._heating(right),
                )
            ),
        )

    def _heating(self, side: SimulatedSide) -> bool:
        return side.power and side.goal(self.unit) > side.current_temperature

    def _settings(self) -> RawMessage:
        # The radios are always reported as on.
        return RawMessage(Code.SETTINGS, bytes((not self.muted, self.unit, 1, 1)))

    def _fault(self) -> RawMessage:
        unit = 2 if self.unit is TemperatureUnit.FAHRENHEIT else 0
        return RawMessage(Code.FAULT, bytes((unit, self.error)))

    def _vitals(self) -> RawMessage:
        unknown = (_NO_VALUE, _NO_VALUE)
        left, right = self.left, self.right
        return RawMessage(
            Code.VITALS,
            bytes((left.heart_rate, left.breathing_rate, *unknown))
            + bytes((right.heart_rate, right.breathing_rate, *unknown)),
        )

    def _timers(self) -> tuple[RawMessage, RawMessage]:
        unknown = bytes((_NO_VALUE,) * 8)
        sides = (self.left, self.right)
        return (
            RawMessage(
                Code.TIMER_REMAINING,
                b"".join(side.timer_remaining.to_bytes(2) for side in sides),
            ),
            RawMessage(
                Code.TIMER_TOTAL,
                b"".join(unknown + side.timer_total.to_bytes(2) for side in sides),
            ),
        )

    def _boost(self) -> RawMessage:
        return RawMessage(
            Code.BOOST,
            b"".join(
                bytes((side.boost_remaining > 0,)) + side.boost_remaining.to_bytes(2)
                for side in (self.left, self.right)
            ),
        )

    def _climate_response(self) -> RawMessage:
        return RawMessage(
            Code.RESPONSE,
            bytes((self.left.climate_response, self.right.climate_response)),
        )

    def _daily_hygiene(self) -> RawMessage:
        return RawMessage(Code.DAILY_HYGIENE, self.daily_hygiene)

    @staticmethod
    def _mode(side: SimulatedSide) -> int:
        # The bed is told 00 to end a cycle, but reports FE when none is running.
        return _IDLE_MODE if side.mode == Mode.NORMAL else side.mode

    def _report_schedule(self, side: Side) -> None:
        schedule = self.side(side).schedule or bytes(_SCHEDULE_SIZE)
        code = Code.SCHEDULE_LEFT if side is Side.LEFT else Code.SCHEDULE_RIGHT
        self.send(RawMessage(code, schedule))
