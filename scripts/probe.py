"""Find a bed, connect to it and record what it sends, without Home Assistant.

With --scan-only it only listens for beds. With --nudge it raises one side's
target by a degree, then puts it back. With --switch-unit it switches the bed
to the other unit, then back. Otherwise it connects, and only asks
the bed for its status, as the official app does on
opening. Nothing is changed on the bed unless --set-clock is given.

    PYTHONPATH=. uv run python scripts/probe.py
    PYTHONPATH=. uv run python scripts/probe.py --seconds 120 --record bed.jsonl
"""

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from custom_components.ghostbed.pyghostbed import (
    LOCAL_NAME_PREFIX,
    NOTIFY_UUID,
    SERVICE_UUID,
    WRITE_UUID,
    BedState,
    FrameDecoder,
    RawMessage,
    Side,
    TemperatureUnit,
    commands,
    encode_frame,
    is_single_zone,
    parse_message,
)
from custom_components.ghostbed.pyghostbed.const import Code

_WAIT_SECONDS = 15
_HOLD_SECONDS = 5
_SETTLE_SECONDS = 4  # For side effects to show.


class Recorder:
    """Print events, and write them to a file if asked."""

    def __init__(self, file: TextIO | None) -> None:
        """Initialize the recorder."""
        self._file = file
        self._start = time.monotonic()

    def log(self, kind: str, text: str, **data: Any) -> None:
        """Record an event."""
        elapsed = time.monotonic() - self._start
        print(f"{elapsed:7.2f}  {kind:<9} {text}", flush=True)
        if self._file:
            entry = {"t": round(elapsed, 3), "kind": kind, **data}
            self._file.write(json.dumps(entry, default=_jsonable) + "\n")
            self._file.flush()


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, frozenset | set):
        return sorted(value)
    return str(value)


def _is_bed(device: BLEDevice, advertisement: AdvertisementData) -> bool:
    name = advertisement.local_name or device.name or ""
    return name.startswith(LOCAL_NAME_PREFIX) or (
        SERVICE_UUID in advertisement.service_uuids
    )


async def _find(
    recorder: Recorder, address: str | None, seconds: float
) -> BLEDevice | None:
    recorder.log("scan", f"Scanning for {seconds:g} seconds")
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    beds = [
        (device, advertisement)
        for device, advertisement in found.values()
        if (address and device.address.upper() == address.upper())
        or (not address and _is_bed(device, advertisement))
    ]
    for device, advertisement in beds:
        name = advertisement.local_name or device.name or ""
        recorder.log(
            "advert",
            f"{device.address} {name!r} RSSI {advertisement.rssi}",
            address=device.address,
            name=name,
            single_zone=is_single_zone(name),
            rssi=advertisement.rssi,
            service_uuids=advertisement.service_uuids,
            manufacturer_data={
                str(k): v.hex() for k, v in advertisement.manufacturer_data.items()
            },
            service_data={k: v.hex() for k, v in advertisement.service_data.items()},
            tx_power=advertisement.tx_power,
        )
    if not beds:
        recorder.log("scan", "No bed found. Is it on, in range and not connected?")
        return None
    if len(beds) > 1:
        recorder.log("scan", "More than one bed found, using the strongest signal")
    return max(beds, key=lambda bed: bed[1].rssi)[0]


async def _probe(args: argparse.Namespace, recorder: Recorder) -> int:
    device = await _find(recorder, args.address, args.scan)
    if device is None:
        return 1
    if args.scan_only:
        return 0
    decoder = FrameDecoder()
    state = BedState()
    last: dict[int, bytes] = {}
    received_count: Counter[int] = Counter()
    changed = asyncio.Event()

    def received(_: BleakGATTCharacteristic, data: bytearray) -> None:
        nonlocal state
        if not args.changes_only:
            recorder.log("notify", data.hex(" "), data=data.hex())
        for raw in decoder.feed(bytes(data)):
            received_count[raw.code] += 1
            message = parse_message(raw)
            if message:
                state = state.apply(message)
                changed.set()
            if args.changes_only and last.get(raw.code) == raw.payload:
                continue
            last[raw.code] = raw.payload
            recorder.log(
                "message",
                f"{raw.code:02X} {raw.payload.hex(' ')}  {message!r}",
                code=f"{raw.code:02X}",
                payload=raw.payload.hex(),
                parsed=message,
            )

    def disconnected(_: BleakClient) -> None:
        recorder.log("connect", "Disconnected")

    recorder.log("connect", f"Connecting to {device.address}")
    async with BleakClient(device, disconnected_callback=disconnected) as client:
        recorder.log(
            "connect", f"Connected, MTU {client.mtu_size}", mtu=client.mtu_size
        )
        for service in client.services:
            for char in service.characteristics:
                recorder.log(
                    "gatt",
                    f"{service.uuid} {char.uuid} {','.join(char.properties)}",
                    service=service.uuid,
                    characteristic=char.uuid,
                    properties=char.properties,
                    max_write_without_response=char.max_write_without_response_size,
                )
        notify = client.services.get_characteristic(NOTIFY_UUID)
        write = client.services.get_characteristic(WRITE_UUID)
        if notify is None or write is None:
            recorder.log("connect", "The bed's characteristics are missing")
            return 1
        await client.start_notify(notify, received)
        recorder.log("connect", "Subscribed")

        response = "write" in write.properties

        async def send(message: RawMessage) -> None:
            frame = encode_frame(message)
            recorder.log(
                "send",
                f"{message.code:02X} {message.payload.hex(' ')} as {frame.hex(' ')}",
                code=f"{message.code:02X}",
                payload=message.payload.hex(),
                frame=frame.hex(),
                response=response,
            )
            await client.write_gatt_char(write, frame, response)

        async def wait_for(what: str, test: Callable[[BedState], bool]) -> bool:
            start = time.monotonic()
            try:
                async with asyncio.timeout(_WAIT_SECONDS):
                    while not test(state):
                        changed.clear()
                        await changed.wait()
            except TimeoutError:
                recorder.log("check", f"FAILED: {what} not seen in {_WAIT_SECONDS}s")
                return False
            took = time.monotonic() - start
            recorder.log("check", f"OK: {what}, after {took:.2f}s", seconds=took)
            return True

        if args.set_clock:
            await send(commands.sync_time(datetime.now().astimezone()))
        await send(commands.request_status())
        if args.nudge and not await _nudge(
            args.nudge, send, wait_for, lambda: state, received_count.__getitem__
        ):
            return 1
        if args.switch_unit and not await _switch_unit(
            send, wait_for, lambda: state, received_count.__getitem__
        ):
            return 1

        recorder.log("listen", f"Listening for {args.seconds:g} seconds")
        await asyncio.sleep(args.seconds)
    return 0


type Send = Callable[[RawMessage], Awaitable[None]]
type WaitFor = Callable[[str, Callable[[BedState], bool]], Awaitable[bool]]
# How many messages with a code have been received, to tell new reports from old.
type Count = Callable[[Code], int]


async def _nudge(
    side_name: str,
    send: Send,
    wait_for: WaitFor,
    get_state: Callable[[], BedState],
    count: Count,
) -> bool:
    """Raise a side's target by a degree, then put it back."""
    side = Side[side_name.upper()]
    if not await wait_for(
        "status received",
        lambda s: s.unit is not None and _is_known(s, side),
    ):
        return False
    unit = get_state().unit
    original = get_state().side(side).target_temperature
    assert unit is not None and original is not None
    new = original + 1 if original < unit.max_temperature else original - 1
    before = get_state()
    power = "on" if before.side(side).power else "off"
    print(
        f"\n{side.name} is {power} with target {original} {unit.name},"
        f" changing it to {new} and back\n"
    )
    restored = False

    async def restore() -> bool:
        # Sent even if the change was not seen, as it could come late.
        await _try_send(send, commands.set_temperature(side, original, unit))
        return await _put_back(before, (side,), send, wait_for, get_state, count)

    try:
        await send(commands.set_temperature(side, new, unit))
        if not await wait_for(
            f"{side.name} target {new}",
            lambda s: s.side(side).target_temperature == new,
        ):
            return False
        await asyncio.sleep(_HOLD_SECONDS)
    finally:
        restored = await _finish(restore())
    return restored


async def _finish(restore: Coroutine[Any, Any, bool]) -> bool:
    """Restore the bed, also if interrupted while doing so."""
    task = asyncio.create_task(restore)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        except asyncio.CancelledError:
            print("\nCHECK THE BED: stopped before it was as shown at the start\n")
        raise


def _is_known(state: BedState, side: Side) -> bool:
    """Return whether a side has reported all that has to be put back."""
    values = state.side(side)
    return values.target_temperature is not None and values.power is not None


async def _try_send(send: Send, message: RawMessage) -> None:
    """Send a message, carrying on with the rest of a restore if it fails."""
    try:
        await send(message)
    except Exception as err:  # Bleak can also raise those of its backends.
        print(f"\nFAILED to send {message.code:02X}: {err!r}\n")


async def _put_back(
    before: BedState,
    sides: tuple[Side, ...],
    send: Send,
    wait_for: WaitFor,
    get_state: Callable[[], BedState],
    count: Count,
) -> bool:
    """Put back the targets and power of sides, once the unit is right."""
    assert before.unit is not None

    def values(state: BedState) -> list[tuple[int | None, bool | None]]:
        states = [state.side(side) for side in sides]
        return [(side.target_temperature, side.power) for side in states]

    await asyncio.sleep(_SETTLE_SECONDS)
    for side in sides:
        target = before.side(side).target_temperature
        if target is not None and get_state().side(side).target_temperature != target:
            print(f"\nSetting the {side.name} target back to {target}\n")
            await _try_send(send, commands.set_temperature(side, target, before.unit))
    # Setting a target turns its side on, so power goes last.
    await asyncio.sleep(_SETTLE_SECONDS)
    for side in sides:
        power = before.side(side).power
        # Off is always sent, as the report of it turning on could be missing.
        if power is False or get_state().side(side).power != power:
            print(f"\nTurning {side.name} {'on' if power else 'off'} again\n")
            left, right = (power, None) if side is Side.LEFT else (None, power)
            await _try_send(send, commands.set_power(left=left, right=right))
    # Only a new report confirms it, as an earlier one could have been missed.
    reports = count(Code.CLIMATE)
    await _try_send(send, commands.request_status())
    restored = await wait_for(
        "targets and power back",
        lambda s: count(Code.CLIMATE) > reports and values(s) == values(before),
    )
    if not restored:
        print(
            f"\nCHECK THE BED: it was in {before.unit.name}, with these targets"
            f" and power for {', '.join(side.name for side in sides)}:"
            f" {values(before)}\n"
        )
    return restored


async def _switch_unit(
    send: Send,
    wait_for: WaitFor,
    get_state: Callable[[], BedState],
    count: Count,
) -> bool:
    """Switch the bed to the other unit, see what it reports, then switch back."""

    def targets(state: BedState) -> tuple[int | None, int | None]:
        return state.left.target_temperature, state.right.target_temperature

    if not await wait_for(
        "status received",
        lambda s: s.unit is not None and all(_is_known(s, side) for side in Side),
    ):
        return False
    before = get_state()
    original_unit = before.unit
    original = targets(before)
    assert original_unit is not None
    other = (
        TemperatureUnit.CELSIUS
        if original_unit is TemperatureUnit.FAHRENHEIT
        else TemperatureUnit.FAHRENHEIT
    )
    power = [before.side(side).power for side in Side]
    print(
        f"\n{original_unit.name}, targets {original}, power {power}."
        f" Switching to {other.name}\n"
    )
    restored = False

    async def restore() -> bool:
        reports = count(Code.SETTINGS)
        await _try_send(send, commands.set_temperature_unit(original_unit))
        if await wait_for(
            f"unit back to {original_unit.name}",
            lambda s: count(Code.SETTINGS) > reports and s.unit is original_unit,
        ):
            return await _put_back(
                before, tuple(Side), send, wait_for, get_state, count
            )
        print(f"\nCHECK THE BED: unit {original_unit.name}, targets {original}\n")
        return False

    try:
        await send(commands.set_temperature_unit(other))
        if not await wait_for(f"unit {other.name}", lambda s: s.unit is other):
            return False
        if not await wait_for(
            "both targets changed",
            lambda s: all(
                new != old for new, old in zip(targets(s), original, strict=True)
            ),
        ):
            return False
        await asyncio.sleep(_HOLD_SECONDS)
        print(f"\nIn {other.name} the targets are {targets(get_state())}\n")
    finally:
        restored = await _finish(restore())
    return restored


def main() -> int:
    """Run the probe."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--address", help="Connect to this address only")
    parser.add_argument("--scan", type=float, default=10, help="Seconds to scan")
    parser.add_argument("--seconds", type=float, default=60, help="Seconds to listen")
    parser.add_argument(
        "--scan-only", action="store_true", help="Only list beds, without connecting"
    )
    parser.add_argument(
        "--changes-only",
        action="store_true",
        help="Only show messages whose content changed",
    )
    parser.add_argument(
        "--nudge",
        choices=["left", "right"],
        help="Raise a side's target by a degree, then put it back",
    )
    parser.add_argument(
        "--switch-unit",
        action="store_true",
        help="Switch the bed to the other temperature unit, then back",
    )
    parser.add_argument("--record", type=Path, help="Also write events to this file")
    parser.add_argument(
        "--set-clock",
        action="store_true",
        help="Set the bed's clock first, as the official app does",
    )
    args = parser.parse_args()
    with args.record.open("a") if args.record else open("/dev/null", "w") as file:
        recorder = Recorder(file if args.record else None)
        try:
            return asyncio.run(_probe(args, recorder))
        except Exception as err:  # Report anything, as this is for finding out.
            recorder.log("error", f"{type(err).__name__}: {err}", error=repr(err))
            return 1


if __name__ == "__main__":
    sys.exit(main())
