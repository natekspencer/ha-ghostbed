"""Record what GhostBed's cloud knows about sleep, to see what its values mean.

This signs in with an emailed code and only reads: the reports of the last nights,
this week and this month for each side, the sleep window, and for a minute the
sleep messages that the bed sends. Nothing on the bed is changed.

The recording holds your sleep data. Emails, passwords, tokens and IDs are left out.

It asks for the email and password, or takes them from GHOSTBED_EMAIL and
GHOSTBED_PASSWORD.

    PYTHONPATH=. .venv/bin/python scripts/sleep_probe.py --record sleep.jsonl
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import date, timedelta
from getpass import getpass
from pathlib import Path
from typing import Any

import aiohttp

from custom_components.ghostbed.pyghostbed import GhostBedError
from custom_components.ghostbed.pyghostbed.cloud import GhostBedCloud
from custom_components.ghostbed.pyghostbed.cloud_client import paho_subscriber
from scripts.cloud_probe import Recorder

SIDES = {"left": 1, "right": 2}
# Lists are long, and a few items show what they hold.
MAX_ITEMS = 6
_PRIVATE = {"macid", "devid", "id", "userid", "mac", "email", "token"}


def tidy(value: Any, hidden: list[str], key: str = "") -> Any:
    """Return a value without IDs, and with long lists cut short."""
    if key.lower() in _PRIVATE:
        return f"<{type(value).__name__}>"
    if isinstance(value, dict):
        return {k: tidy(v, hidden, k) for k, v in value.items()}
    if isinstance(value, list):
        items = [tidy(item, hidden) for item in value[:MAX_ITEMS]]
        return [*items, f"<{len(value)} in all>"] if len(value) > MAX_ITEMS else items
    if isinstance(value, str):
        for text in hidden:
            value = value.replace(text, "<hidden>")
        return value if len(value) <= 60 else f"<{len(value)} characters>"
    return value


def sleep_message(payload: bytes, hidden: list[str]) -> tuple[str, str] | None:
    """Return the kind and content of a sleep message."""
    try:
        content = json.loads(payload)
        kind = str(content["cmd"])
    except KeyError, TypeError, ValueError:
        return None
    if not kind.startswith("lz_"):
        return None
    return kind, json.dumps(tidy(content, hidden))


async def _probe(args: argparse.Namespace, recorder: Recorder) -> int:
    email = os.environ.get("GHOSTBED_EMAIL") or input("GhostBed email: ")
    password = os.environ.get("GHOSTBED_PASSWORD") or getpass("GhostBed password: ")
    async with aiohttp.ClientSession() as session:
        cloud = GhostBedCloud(session)
        await cloud.request_code(email.strip())
        code = await asyncio.to_thread(input, "Code from the email: ")
        await cloud.sign_in(email.strip(), password, code.strip())
        [bed, *_] = await cloud.beds()
        hidden = [text for text in (bed.id, bed.mac, email.strip()) if text]

        async def show(what: str, path: str, body: dict[str, Any]) -> None:
            try:
                data = await cloud._call(path, {"macId": bed.id, **body})
            except GhostBedError as err:
                recorder.log("failed", f"{what}: {tidy(str(err), hidden)}")
            else:
                recorder.log("report", f"{what}: {json.dumps(tidy(data, hidden))}")

        today = date.today()
        monday = today - timedelta(days=today.weekday())
        await show("sleep window", "ghost/sleepWindow/getSleepWindow", {})
        for name, side in SIDES.items():
            for days in range(args.nights):
                day = (today - timedelta(days=days)).isoformat()
                await show(
                    f"{name} {day}",
                    "ghost/macReport/getMacReport",
                    {"type": side, "reportTime": day, "lang": "en"},
                )
            week = {
                "beginTime": f"{monday}",
                "endTime": f"{monday + timedelta(days=6)}",
            }
            await show(
                f"{name} week",
                "ghost/macReport/getMacWeekReport",
                {"type": side, **week},
            )
            await show(
                f"{name} month",
                "ghost/macReport/getMacMoonReport",
                {"type": side, "moonTime": f"{today}"},
            )

        seen: dict[str, int] = {}

        def received(payload: bytes) -> None:
            if message := sleep_message(payload, hidden):
                kind, text = message
                seen[kind] = seen.get(kind, 0) + 1
                if seen[kind] <= 3:
                    recorder.log("message", text)

        print(f"\nListening to the bed for {args.seconds:g} seconds\n")
        subscription = await paho_subscriber()(
            await cloud.broker_login(),
            f"device/ghost/{bed.id}",
            received,
            lambda: recorder.log("failed", "The connection was lost"),
        )
        try:
            await asyncio.sleep(args.seconds)
        finally:
            await subscription.close()
        recorder.log("message", f"received: {seen}")
    return 0


def main() -> int:
    """Run the probe."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--nights", type=int, default=4, help="Nights to read")
    parser.add_argument("--seconds", type=float, default=60, help="Seconds to listen")
    parser.add_argument("--record", type=Path, help="Also write events to this file")
    args = parser.parse_args()
    with args.record.open("a") if args.record else open(os.devnull, "w") as file:
        recorder = Recorder(file if args.record else None)
        try:
            return asyncio.run(_probe(args, recorder))
        except GhostBedError as err:
            # The message is not recorded, as the server could name the account.
            print(f"\n{err}\n")
            recorder.log("error", type(err).__name__)
        except KeyboardInterrupt:
            recorder.log("error", "Stopped")
        return 1


if __name__ == "__main__":
    sys.exit(main())
