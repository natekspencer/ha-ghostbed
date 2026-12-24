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
from collections.abc import Awaitable, Callable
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
        if args.nudge and not await _nudge(args.nudge, send, wait_for, lambda: state):
            return 1
        if args.switch_unit and not await _switch_unit(
            send, wait_for, lambda: state, lambda: received_count[Code.SETTINGS]
        ):
            return 1

        recorder.log("listen", f"Listening for {args.seconds:g} seconds")
        await asyncio.sleep(args.seconds)
    return 0


type Send = Callable[[RawMessage], Awaitable[None]]
type WaitFor = Callable[[str, Callable[[BedState], bool]], Awaitable[bool]]


async def _nudge(
    side_name: str, send: Send, wait_for: WaitFor, get_state: Callable[[], BedState]
) -> bool:
    """Raise a side's target by a degree, then put it back."""
    side = Side[side_name.upper()]
    if not await wait_for(
        "status received",
        lambda s: s.unit is not None and s.side(side).target_temperature is not None,
    ):
        return False
    unit = get_state().unit
    original = get_state().side(side).target_temperature
    assert unit is not None and original is not None
    new = original + 1 if original < unit.max_temperature else original - 1
    print(f"\n{side.name} target is {original}, changing it to {new} and back\n")
    try:
        await send(commands.set_temperature(side, new, unit))
        if not await wait_for(
            f"{side.name} target {new}",
            lambda s: s.side(side).target_temperature == new,
        ):
            return False
        await asyncio.sleep(_HOLD_SECONDS)
    finally:
        await send(commands.set_temperature(side, original, unit))
        restored = await wait_for(
            f"{side.name} target back to {original}",
            lambda s: s.side(side).target_temperature == original,
        )
        if not restored:
            print(f"\nCHECK THE BED: {side.name} target may not be {original}\n")
    return restored


async def _switch_unit(
    send: Send,
    wait_for: WaitFor,
    get_state: Callable[[], BedState],
    settings_reports: Callable[[], int],
) -> bool:
    """Switch the bed to the other unit, see what it reports, then switch back.

    settings_reports counts the settings messages received, so the restore is
    only confirmed by one that arrives after it.
    """

    def targets(state: BedState) -> tuple[int | None, int | None]:
        return state.left.target_temperature, state.right.target_temperature

    if not await wait_for(
        "status received",
        lambda s: s.unit is not None and None not in targets(s),
    ):
        return False
    original_unit = get_state().unit
    original = targets(get_state())
    assert original_unit is not None
    other = (
        TemperatureUnit.CELSIUS
        if original_unit is TemperatureUnit.FAHRENHEIT
        else TemperatureUnit.FAHRENHEIT
    )
    print(f"\n{original_unit.name}, targets {original}. Switching to {other.name}\n")
    try:
        await send(commands.set_temperature_unit(other))
        if not await wait_for(f"unit {other.name}", lambda s: s.unit is other):
            return False
        if not await wait_for("targets changed", lambda s: targets(s) != original):
            return False
        await asyncio.sleep(_HOLD_SECONDS)
        print(f"\nIn {other.name} the targets are {targets(get_state())}\n")
    finally:
        reports = settings_reports()
        await send(commands.set_temperature_unit(original_unit))
        restored = await wait_for(
            f"unit back to {original_unit.name}",
            lambda s: settings_reports() > reports and s.unit is original_unit,
        )
        if restored:
            # Give the targets a moment to come back in the original unit.
            await wait_for("targets back", lambda s: targets(s) == original)
            for side, value in zip((Side.LEFT, Side.RIGHT), original, strict=True):
                if get_state().side(side).target_temperature != value:
                    assert value is not None
                    print(f"\n{side.name} target drifted, setting it back to {value}\n")
                    await send(commands.set_temperature(side, value, original_unit))
            restored = await wait_for(
                f"targets back to {original}", lambda s: targets(s) == original
            )
        if not restored:
            print(f"\nCHECK THE BED: unit {original_unit.name}, targets {original}\n")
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
