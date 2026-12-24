"""Try the Wi-Fi client's commands on a real bed, putting each one back.

This signs in to a GhostBed account with an emailed code, connects to the bed with
GhostBedCloudClient, then tries these on the left side, one at a time: sounds,
power, target (three times), climate response, timer and boost. The left side runs
for a minute or two, or longer if commands are slow. Both sides must be off at the
start, and are off again at the end.

It also records when the bed reports and when it acknowledges a command, to tell
commands that were lost from those that were slow or ignored.

Hygiene cycles are left out as they heat the mattress, and schedules as it is not
known whether one can be fully cleared.

It asks for the email and password, or takes them from GHOSTBED_EMAIL and
GHOSTBED_PASSWORD. Neither is printed or recorded, and nor are tokens or IDs.

    PYTHONPATH=. uv run python scripts/cloud_check.py --record check.jsonl
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from getpass import getpass
from pathlib import Path
from typing import Any

import aiohttp

from custom_components.ghostbed.pyghostbed import (
    BedClient,
    BedState,
    ClimateResponse,
    GhostBedError,
    Side,
    commands,
)
from custom_components.ghostbed.pyghostbed.cloud import BrokerLogin, GhostBedCloud
from custom_components.ghostbed.pyghostbed.cloud_client import (
    GhostBedCloudClient,
    Subscriber,
    Subscription,
    paho_subscriber,
    status_messages,
)
from scripts.cloud_probe import Recorder

# Seconds to wait for a change, between commands, and for side effects to show.
WAIT = 45
PAUSE = 1
SETTLE = 6
TARGET_TRIES = 3
TIMER_MINUTES = 30
BOOST_MINUTES = 60
# Health data, which this has no use for.
_HIDDEN = {"heart_rate", "breathing_rate"}

type Test = Callable[[BedState], bool]


@dataclass(frozen=True, slots=True)
class Step:
    """A command to try, and how to undo it."""

    name: str
    do: Callable[[], Awaitable[None]]
    done: Test
    undo: Callable[[], Awaitable[None]]
    # What it changes, as named in a snapshot.
    value: str


def describe_payload(payload: bytes) -> str:
    """Describe a message from the broker, without values that could be private."""
    if messages := status_messages(payload):
        return f"report, {len(messages)} messages"
    try:
        content = json.loads(payload)
    except ValueError:
        return "not JSON"
    if not isinstance(content, dict):
        return "not an object"
    command = content.get("cmd")
    return f"acknowledged {command!r}" if command == "setting" else f"cmd {command!r}"


def recording(subscriber: Subscriber, recorder: Recorder) -> Subscriber:
    """Return a subscriber that also records what arrives, and when."""

    async def subscribe(
        login: BrokerLogin,
        topic: str,
        received: Callable[[bytes], None],
        lost: Callable[[], None],
    ) -> Subscription:
        def record(payload: bytes) -> None:
            recorder.log("arrived", describe_payload(payload))
            received(payload)

        return await subscriber(login, topic, record, lost)

    return subscribe


def snapshot(state: BedState) -> dict[str, Any]:
    """Return everything the check could change."""
    values: dict[str, Any] = {"muted": state.muted}
    for name, side in (("left", state.left), ("right", state.right)):
        values |= {
            f"{name} power": side.power,
            f"{name} target": side.target_temperature,
            f"{name} response": side.climate_response,
            f"{name} timer": bool(side.timer_remaining),
            # This is 0 in its last minute.
            f"{name} boost": side.boost_remaining is not None,
            f"{name} hygiene": side.hygiene_running,
        }
    return values


def differences(old: BedState, new: BedState) -> list[str]:
    """Return a line for each value that changed, apart from health data."""
    lines = []
    for item in fields(old):
        before, after = getattr(old, item.name), getattr(new, item.name)
        if before == after:
            continue
        if item.name not in ("left", "right"):
            lines.append(f"{item.name}: {before!r} -> {after!r}")
            continue
        for part in fields(before):
            values = getattr(before, part.name), getattr(after, part.name)
            if part.name not in _HIDDEN and values[0] != values[1]:
                lines.append(f"{item.name} {part.name}: {values[0]!r} -> {values[1]!r}")
    return lines


class RecordingCloud(GhostBedCloud):
    """A cloud that records each command, as the client can send one twice."""

    recorder: Recorder

    async def set_parameters(self, bed_id: str, fields: dict[str, str]) -> None:
        """Send a command to a bed."""
        self.recorder.log("cloud", f"sending {', '.join(fields)}")
        await super().set_parameters(bed_id, fields)
        self.recorder.log("cloud", "accepted")


class Check:
    """Tries commands on a connected bed."""

    def __init__(self, client: BedClient, recorder: Recorder) -> None:
        """Initialize the check."""
        self._client = client
        self._recorder = recorder
        self._last = client.state
        self.results: dict[str, bool] = {}
        client.subscribe(self._updated)

    def _updated(self) -> None:
        for line in differences(self._last, self._client.state):
            self._recorder.log("bed", line)
        self._last = self._client.state
        if not self._client.connected:
            self._recorder.log("bed", "not connected")

    async def _wait(self, what: str, test: Test) -> bool:
        start = time.monotonic()
        while not test(self._client.state):
            if time.monotonic() - start > WAIT:
                self._recorder.log("check", f"FAILED: {what}, not seen in {WAIT}s")
                return False
            await asyncio.sleep(0.05)
        took = time.monotonic() - start
        self._recorder.log("check", f"OK: {what}, after {took:.1f}s")
        return True

    async def _send(self, what: str, send: Callable[[], Awaitable[None]]) -> bool:
        self._recorder.log("send", what)
        try:
            await send()
        except Exception as err:  # Whatever it is, the rest has to be undone.
            self._recorder.log("check", f"FAILED: {what}: {type(err).__name__}")
            return False
        self._recorder.log("send", "done")
        return True

    def _steps(self, before: BedState) -> list[Step]:
        client, left = self._client, Side.LEFT
        target, unit = before.left.target_temperature, before.unit
        response, muted = before.left.climate_response, before.muted
        assert target is not None and unit is not None
        assert response is not None and muted is not None
        new_target = target + 1 if target < unit.max_temperature else target - 1
        new_response = (
            ClimateResponse.GENTLE
            if response != ClimateResponse.GENTLE
            else ClimateResponse.STANDARD
        )

        async def undo_target() -> None:
            await client.set_temperature(left, target)

        return [
            Step(
                f"sounds {'on' if muted else 'off'}",
                lambda: client.send(commands.set_muted(not muted)),
                lambda s: s.muted is not muted,
                lambda: client.send(commands.set_muted(muted)),
                "muted",
            ),
            # Power stays on for the rest, and goes off after them.
            Step(
                "left on",
                lambda: client.send(commands.set_power(left=True)),
                lambda s: s.left.power is True,
                lambda: client.send(commands.set_power(left=False)),
                "left power",
            ),
            *(
                Step(
                    f"left target {new_target}, try {number}",
                    lambda: client.set_temperature(left, new_target),
                    lambda s: s.left.target_temperature == new_target,
                    undo_target,
                    "left target",
                )
                for number in range(1, TARGET_TRIES + 1)
            ),
            Step(
                f"left response {new_response.name}",
                lambda: client.set_climate_response(left, new_response),
                lambda s: s.left.climate_response == new_response,
                lambda: client.set_climate_response(left, ClimateResponse(response)),
                "left response",
            ),
            Step(
                f"left timer {TIMER_MINUTES} minutes",
                lambda: client.send(commands.set_timer(left, TIMER_MINUTES)),
                # It may already have counted down a little.
                lambda s: (
                    TIMER_MINUTES - 2 <= (s.left.timer_remaining or 0) <= TIMER_MINUTES
                ),
                lambda: client.send(commands.set_timer(left, 0)),
                "left timer",
            ),
            Step(
                f"left boost {BOOST_MINUTES} minutes",
                lambda: client.set_boost(left, BOOST_MINUTES),
                lambda s: (
                    BOOST_MINUTES - 2 <= (s.left.boost_remaining or 0) <= BOOST_MINUTES
                ),
                lambda: client.set_boost(left, 0),
                "left boost",
            ),
        ]

    async def run(self) -> bool:
        """Try every command, then make sure that everything is as it was."""
        before = self._client.state
        start = snapshot(before)
        self._recorder.log("check", f"before: {start}")
        if before.unit is None or None in start.values():
            self._recorder.log("check", "FAILED: the bed has not reported everything")
            return False
        busy = [
            name
            for name, value in start.items()
            if value and name.endswith(("power", "timer", "boost", "hygiene"))
        ]
        if busy:
            self._recorder.log("check", f"FAILED: turn these off first: {busy}")
            return False
        # These could not be put back.
        target, response = before.left.target_temperature, before.left.climate_response
        assert target is not None
        if (
            not before.unit.min_temperature <= target <= before.unit.max_temperature
            or response not in list(ClimateResponse)
        ):
            self._recorder.log("check", "FAILED: the left target or response is odd")
            return False
        steps = self._steps(before)
        tried: list[Step] = []
        restored = False
        try:
            for step in steps:
                tried.append(step)
                await self._try(step, start)
        finally:
            restoring = asyncio.create_task(self._restore(tried, start))
            try:
                restored = await asyncio.shield(restoring)
            except asyncio.CancelledError:
                try:
                    await restoring  # Finish, even if interrupted while restoring.
                except asyncio.CancelledError:
                    self._recorder.log("check", f"CHECK THE BED: it was {start}")
                raise
        self.results["everything as before"] = restored
        return all(self.results.values())

    async def _try(self, step: Step, start: dict[str, Any]) -> None:
        right = {k: v for k, v in start.items() if k.startswith("right")}
        seen = await self._send(step.name, step.do) and await self._wait(
            step.name, step.done
        )
        passed = seen
        await asyncio.sleep(PAUSE)
        now = snapshot(self._client.state)
        if changed := {k: now[k] for k in right if now[k] != right[k]}:
            self._recorder.log("check", f"FAILED: the right side changed: {changed}")
            passed = False
        if step.name != "left on":
            undone = await self._send(f"undo {step.name}", step.undo)
            # If it was never seen, then there is nothing to see being undone.
            if seen:
                passed &= undone and await self._wait(
                    f"undo {step.name}",
                    lambda s: snapshot(s)[step.value] == start[step.value],
                )
            await asyncio.sleep(PAUSE)
        self.results[step.name] = passed

    async def _restore(self, tried: list[Step], start: dict[str, Any]) -> bool:
        """Undo everything again, as a change may have been missed or come late."""
        for _ in range(2):
            if not self._client.connected:
                await self._send("reconnect", self._client.connect)
            await asyncio.sleep(SETTLE)
            now = snapshot(self._client.state)
            if now["right power"]:
                await self._send(
                    "undo right power",
                    lambda: self._client.send(commands.set_power(right=False)),
                )
            # Backwards, so that power goes last. Setting others can turn it on.
            # A command that was tried several times only needs undoing once.
            for step in reversed(list({step.undo: step for step in tried}.values())):
                if step.name == "left on":
                    await asyncio.sleep(SETTLE)
                await self._send(f"undo {step.name}", step.undo)
            await asyncio.sleep(SETTLE)
            # Connecting again forgets the state, so that only new reports count.
            await self._send("disconnect", self._client.disconnect)
            await self._send("reconnect", self._client.connect)
            if self._client.connected and await self._wait(
                "everything as before", lambda s: snapshot(s) == start
            ):
                return True
        now = snapshot(self._client.state)
        wrong = {k: (v, now[k]) for k, v in start.items() if now[k] != v}
        self._recorder.log("check", f"CHECK THE BED: (before, now): {wrong}")
        return False


async def _main(args: argparse.Namespace, recorder: Recorder) -> int:
    email = os.environ.get("GHOSTBED_EMAIL") or input("GhostBed email: ")
    password = os.environ.get("GHOSTBED_PASSWORD") or getpass("GhostBed password: ")
    async with aiohttp.ClientSession() as session:
        cloud = RecordingCloud(session)
        cloud.recorder = recorder
        await cloud.request_code(email.strip())
        code = await asyncio.to_thread(input, "Code from the email: ")
        await cloud.sign_in(email.strip(), password, code.strip())
        recorder.log("cloud", "signed in")
        beds = await cloud.beds()
        if len(beds) != 1:
            recorder.log("cloud", f"This needs one bed, not {len(beds)}")
            return 1
        client = GhostBedCloudClient(
            cloud, beds[0].id, subscriber=recording(paho_subscriber(), recorder)
        )
        await client.connect()
        recorder.log("cloud", "connected, and the bed is reporting")
        try:
            check = Check(client, recorder)
            passed = await check.run()
        finally:
            await client.disconnect()
        recorder.log("cloud", "disconnected")
        for name, result in check.results.items():
            recorder.log("result", f"{'passed' if result else 'FAILED'}: {name}")
        return 0 if passed else 1


def main() -> int:
    """Run the check."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--record", type=Path, help="Also write events to this file")
    args = parser.parse_args()
    with args.record.open("a") if args.record else open(os.devnull, "w") as file:
        recorder = Recorder(file if args.record else None)
        try:
            return asyncio.run(_main(args, recorder))
        except GhostBedError as err:
            # The message is not recorded, as the server could name the account.
            print(f"\n{err}\n")
            recorder.log("error", type(err).__name__)
        except KeyboardInterrupt:
            recorder.log("error", "Stopped")
        return 1


if __name__ == "__main__":
    sys.exit(main())
