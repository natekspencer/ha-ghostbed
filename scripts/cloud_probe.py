"""Record what a bed sends through GhostBed's cloud, without Home Assistant.

This signs in to a GhostBed account, lists its beds, asks for a broker login and
listens to the beds' status. It never publishes to the broker. Nothing is changed
on the bed unless --nudge-left is given, which raises the left side's target by a
degree, then puts it back and turns off any side that was off. --renew renews the
sign-in twice, to see that it can be kept.

It asks for the email and password, or takes them from GHOSTBED_EMAIL and
GHOSTBED_PASSWORD. Neither is printed or recorded, and nor are tokens, broker
logins or IDs. Recordings do include heart and breathing rates.

    PYTHONPATH=. uv run python scripts/cloud_probe.py
    PYTHONPATH=. uv run python scripts/cloud_probe.py --renew --nudge-left
"""

import argparse
import asyncio
import json
import os
import ssl
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime
from getpass import getpass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import aiohttp
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from custom_components.ghostbed.pyghostbed import (
    BedState,
    GhostBedError,
    Side,
    decode_frame,
    parse_message,
)
from custom_components.ghostbed.pyghostbed.messages import ClimateMessage

API_URL = "https://climate-pro-api.ghostbed.technology/"
BROKER_PORT = 8883
OK = 200

# The only calls this makes.
LOGIN = "ghost/login/login"
SEND_CODE = "ghost/login/sendVerifyCode"
BEDS = "ghost/deviceBinding/getBinding"
BROKER_LOGIN = "ghost/mqtt/credentials"
RENEW = "ghost/login/refresh"
SET = "ghost/ghostBedParameters/setParameters"

# Seconds to wait for a change, to hold it, and for side effects to show.
WAIT = 30
HOLD = 5
SETTLE = 8

# The bed's own broker login.
PRIVATE_CODES = {0x50}
# Fields whose values are safe to show. Others only show their type and length.
_SIDE_FIELDS = {
    *("Enable", "Type", "Temp", "Mode", "WorkTime", "Timer", "Date", "DayRepeat"),
    *("Pre_Type", "Pre_Temp", "Custom_M1", "Custom_M2", "Custom_M3", "Curr_Temp"),
    *("Water", "Time_Left", "BoostLeft", "BoostEn"),
}
PUBLIC_FIELDS = {
    *(f"{side}_{field}" for side in "LR" for field in _SIDE_FIELDS),
    *("cmd", "TIME", "Quiet", "Dry_En", "Dry_Time", "Dry_Type", "Temp_Uint"),
    *("Env_Temp", "Dev_Msg", "Dev_Temp", "BLE", "WIFI"),
    # Hardware details.
    *("SETP", "FAN", "MODE", "ENV", "FAN-TEMP", "CURR-TEMP", "SET-TEMP", "C/H"),
    *("WORK-TIME-SUM", "WORK-TIME", "TIMER-START", "AUTO_OFF", "LZ-SLEEP", "SW-VER"),
    *("IFBOARD-VER", "LZ-VER", "errcode", "EN_Multi_Temp", "SYSDATE"),
    # Probably rates by the minute.
    *("TM", "RL", "HL", "SL", "RR", "HR", "SR", "MIN", "SSL", "STL", "SSR", "STR"),
    *("RT", "min_data"),
}


class CloudError(Exception):
    """The cloud refused a request or sent something unexpected."""


class Recorder:
    """Print events, and write them to a file if asked."""

    def __init__(self, file: TextIO | None) -> None:
        """Initialize the recorder."""
        self._file = file
        self._start = time.monotonic()

    def log(self, kind: str, text: str) -> None:
        """Record an event. A failure must not stop a bed being put back."""
        elapsed = time.monotonic() - self._start
        with suppress(OSError):
            print(f"{elapsed:7.2f}  {kind:<8} {text}", flush=True)
        if self._file:
            entry = {"t": round(elapsed, 3), "kind": kind, "text": text}
            try:
                self._file.write(json.dumps(entry) + "\n")
                self._file.flush()
            except OSError as err:
                self._file = None
                self.log("error", f"Recording stopped: {type(err).__name__}")


def describe(value: Any) -> str:
    """Return a value's type and size, without the value."""
    if value is None or isinstance(value, bool):
        return str(value)
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {describe(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(describe(item) for item in value) + "]"
    if isinstance(value, str):
        return f"<{len(value)} characters>"
    return f"<{type(value).__name__}>"


def describe_frame(data: bytes) -> list[str]:
    """Return a line for each message in a frame."""
    lines = []
    for raw in decode_frame(data):
        if raw.code in PRIVATE_CODES:
            lines.append(f"{raw.code:02X} ({len(raw.payload)} bytes not shown)")
        else:
            parsed = parse_message(raw)
            lines.append(f"{raw.code:02X} {raw.payload.hex(' ')}  {parsed!r}")
    return lines


def _describe_field(key: str, value: Any) -> str:
    if key in PUBLIC_FIELDS and not isinstance(value, dict | list):
        return f"{key} = {value!r}"
    return f"{key} = {describe(value)}"


def describe_status(payload: bytes) -> list[str]:
    """Return lines describing a message from the broker.

    It is JSON, optionally inside "params", where "Ble" holds a frame in hex.
    The app also accepts the hex alone.
    """
    try:
        text = payload.decode()
    except UnicodeDecodeError:
        return [f"not text, {len(payload)} bytes"]
    try:
        content = json.loads(text)
    except ValueError:
        return _describe_hex(text)
    if not isinstance(content, dict):
        # Hex made only of digits is also valid JSON.
        return _describe_hex(text)
    lines = []
    if isinstance(params := content.get("params"), dict):
        lines += [
            _describe_field(key, value)
            for key, value in content.items()
            if key != "params"
        ]
        content = params
    for key, value in content.items():
        if key == "Ble" and isinstance(value, str) and value:
            lines += [f"Ble {line}" for line in _describe_hex(value)]
        else:
            lines.append(_describe_field(key, value))
    return lines


def _describe_hex(text: str) -> list[str]:
    try:
        return describe_frame(bytes.fromhex(text))
    except (ValueError, GhostBedError) as err:
        return [f"not a frame, {len(text)} characters: {type(err).__name__}"]


def status_frame(payload: bytes) -> bytes | None:
    """Return the frame in a status, or None if it has none."""
    try:
        content = json.loads(payload)
        content = content.get("params") or content
        return bytes.fromhex(content["Ble"]) or None
    except ValueError, KeyError, TypeError, AttributeError:
        return None


def command(bed_id: str, fields: dict[str, str], now: datetime) -> dict[str, str]:
    """Return the body of a command, allowing only what the nudge needs.

    The same call can reset the bed, so nothing else can be sent.
    """
    if not bed_id or not fields:
        raise CloudError("A command needs a bed and a field")
    for key, value in fields.items():
        if key in {"lTemp", "rTemp"}:
            allowed = value.isdecimal() and 16 <= int(value) <= 104
        else:
            allowed = key in {"lEnable", "rEnable"} and value == "0"
        if not allowed:
            raise CloudError(f"Refusing to send {key}")
    # The app sends local time as if it were in China, eight hours ahead of UTC.
    offset = now.utcoffset()
    assert offset is not None
    device_time = int(now.timestamp() + offset.total_seconds()) - 8 * 3600
    return {"devId": bed_id, "deviceTime": str(device_time), **fields}


def broker_host(url: str) -> str:
    """Return the broker's host, allowing only TLS on the usual port."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"ssl", "tls", "mqtts"} or not parts.hostname:
        raise CloudError("The broker address is not a TLS one")
    if (parts.port or BROKER_PORT) != BROKER_PORT:
        raise CloudError(f"The broker is not on port {BROKER_PORT}")
    return parts.hostname


def status_topic(bed_id: str) -> str:
    """Return the topic of a bed's status, refusing wildcards."""
    if not bed_id or set(bed_id) & set("+#/"):
        raise CloudError("The bed's ID cannot be used in a topic")
    return f"device/ghost/{bed_id}"


class Api:
    """The few calls needed to listen."""

    def __init__(
        self, session: aiohttp.ClientSession, recorder: Recorder, email: str
    ) -> None:
        """Initialize the API."""
        self._session = session
        self._recorder = recorder
        self._email = email
        self._token: str | None = None
        self._renewal: str | None = None

    async def _post(
        self, path: str, body: dict[str, Any] | None = None, *, signed: bool = True
    ) -> Any:
        # The app sends the token as it is, without "Bearer".
        headers = {"Authorization": self._token} if signed and self._token else {}
        async with self._session.post(
            API_URL + path, json=body, headers=headers, allow_redirects=False
        ) as response:
            status = response.status
            try:
                reply = await response.json(content_type=None)
            except ValueError:
                reply = None
        if not isinstance(reply, dict):
            raise CloudError(f"{path}: HTTP {status} without a JSON object")
        code = reply.get("code")
        message = str(reply.get("message")).replace(self._email, "<email>")
        # Hide anything else private, in case the server repeats what it was sent.
        sent = (*(body or {}).values(), self._token, self._renewal)
        values = [value for value in sent if value and isinstance(value, str)]
        # Longest first, as one could contain another.
        for value in sorted(values, key=len, reverse=True):
            message = message.replace(value, "<hidden>")
        self._recorder.log("api", f"{path}: HTTP {status}, code {code}, {message!r}")
        if code != OK:
            raise CloudError(f"{path}: {message}")
        return reply.get("data")

    async def sign_in(self, password: str, code: str | None = None) -> None:
        """Sign in, with the emailed code if there is one."""
        body = {"emailName": self._email, "password": password}
        if code:
            body["verifyCode"] = code
        data = await self._post(LOGIN, body)
        self._recorder.log("api", f"signed in: {describe(data)}")
        if not isinstance(data, dict) or not data.get("token"):
            raise CloudError("Signing in did not return a token")
        self._token = data["token"]
        self._renewal = data.get("refreshToken")

    async def renew(self) -> None:
        """Renew the sign-in."""
        if not self._renewal:
            raise CloudError("Signing in did not return a renewal token")
        body = {"refreshToken": self._renewal}
        data = await self._post(RENEW, body, signed=False)
        self._recorder.log("api", f"renewed: {describe(data)}")
        if not isinstance(data, dict) or not data.get("token"):
            raise CloudError("Renewing did not return a token")
        renewal = data.get("refreshToken")
        self._recorder.log(
            "api",
            f"new token: {data['token'] != self._token}, "
            f"new renewal token: {bool(renewal) and renewal != self._renewal}, "
            f"expiresIn {data.get('expiresIn')!r}",
        )
        self._token = data["token"]
        self._renewal = renewal or self._renewal

    async def send(self, bed_id: str, fields: dict[str, str]) -> None:
        """Send a command to a bed."""
        body = command(bed_id, fields, datetime.now().astimezone())
        self._recorder.log("send", str(fields))
        await self._post(SET, body)

    async def send_code(self) -> None:
        """Have a sign-in code emailed."""
        await self._post(SEND_CODE, {"email": self._email, "isNewUser": False})

    async def beds(self) -> list[dict[str, Any]]:
        """Return the account's beds."""
        beds = await self._post(BEDS) or []
        for bed in beds:
            self._recorder.log("bed", describe(bed))
            bed_id = str(bed.get("devId"))
            mac = str(bed.get("mac")).replace(":", "")
            self._recorder.log(
                "bed",
                f"ID is the MAC: {bed_id.upper() == mac.upper()}, "
                f"ID is the name: {bed_id == bed.get('bluetoothName')}, "
                f"connStatus {bed.get('connStatus')!r}",
            )
        return list(beds)

    async def broker_login(self) -> dict[str, Any]:
        """Return a broker login."""
        data = await self._post(BROKER_LOGIN)
        self._recorder.log("api", f"broker login: {describe(data)}")
        if not isinstance(data, dict):
            raise CloudError("There was no broker login")
        self._recorder.log("api", f"broker login expires at {data.get('expiresAt')}")
        return data


async def _sign_in(api: Api, recorder: Recorder, password: str) -> None:
    try:
        await api.sign_in(password)
    except CloudError as err:
        # The app says a code is needed on a device the account has not used.
        print(f"\nSigning in failed: {err}")
        answer = await asyncio.to_thread(input, "Have a code emailed to you? [y/N] ")
        if answer.strip().lower() != "y":
            raise
        await api.send_code()
        code = await asyncio.to_thread(input, "Code: ")
        await api.sign_in(password, code.strip())
        recorder.log("api", "signing in needed a code")


class Bed:
    """What a bed last reported."""

    def __init__(self, recorder: Recorder) -> None:
        """Initialize the bed."""
        self.state = BedState()
        self._recorder = recorder
        self._reports = 0
        self._reported = asyncio.Event()
        self._last: dict[str, str] = {}

    def received(self, payload: bytes) -> None:
        """Handle a status, recording the lines that changed."""
        kind = ""
        for line in describe_status(payload):
            name = " ".join(line.split()[: 2 if line.startswith("Ble ") else 1])
            if name == "cmd":
                kind = line
            if self._last.get(kind + name) != line:
                self._last[kind + name] = line
                self._recorder.log("status", line)
        if not (frame := status_frame(payload)):
            return
        try:
            messages = [parse_message(raw) for raw in decode_frame(frame)]
        except GhostBedError:
            return
        for message in messages:
            if message:
                self.state = self.state.apply(message)
        if any(isinstance(message, ClimateMessage) for message in messages):
            self._reports += 1
            self._reported.set()

    async def wait(self, what: str, test: Callable[[BedState], bool]) -> bool:
        """Wait for a report that passes a test, ignoring earlier ones."""
        start, reports = time.monotonic(), self._reports
        try:
            async with asyncio.timeout(WAIT):
                while self._reports == reports or not test(self.state):
                    self._reported.clear()
                    await self._reported.wait()
        except TimeoutError:
            self._recorder.log("check", f"FAILED: {what} not seen in {WAIT}s")
            return False
        took = time.monotonic() - start
        self._recorder.log("check", f"OK: {what}, after {took:.2f}s")
        return True


type Send = Callable[[dict[str, str]], Awaitable[None]]


def _settings(state: BedState) -> tuple[tuple[int | None, bool | None], ...]:
    return tuple(
        (side.target_temperature, side.power) for side in (state.left, state.right)
    )


async def nudge_left(bed: Bed, send: Send, recorder: Recorder) -> bool:
    """Raise the left target by a degree, then put everything back."""
    if not await bed.wait(
        "status",
        lambda s: (
            s.unit is not None and None not in (*_settings(s)[0], *_settings(s)[1])
        ),
    ):
        return False
    before = bed.state
    for side in (before.left, before.right):
        boosting = side.boost_remaining is not None  # 0 in its last minute.
        if side.hygiene_running or side.timer_remaining or boosting:
            recorder.log("check", "FAILED: a cycle, timer or boost is running")
            return False
    target = before.left.target_temperature
    assert before.unit is not None and target is not None
    new = target + 1 if target < before.unit.max_temperature else target - 1
    recorder.log("check", f"before, (target, power) by side: {_settings(before)}")
    seen = restored = False
    try:
        await send({"lTemp": str(new)})
        seen = await bed.wait(
            f"left target {new}", lambda s: s.left.target_temperature == new
        )
        await asyncio.sleep(HOLD)
        recorder.log("check", f"during: {_settings(bed.state)}")
    finally:
        restoring = asyncio.create_task(_restore(bed, before, send, recorder))
        try:
            restored = await asyncio.shield(restoring)
        except asyncio.CancelledError:
            try:
                await restoring  # Finish, even if interrupted while restoring.
            except asyncio.CancelledError:
                recorder.log("check", f"CHECK THE BED: it was {_settings(before)}")
            raise
    return seen and restored


async def _restore(bed: Bed, before: BedState, send: Send, recorder: Recorder) -> bool:
    async def attempt(fields: dict[str, str]) -> None:
        try:
            await send(fields)
        except Exception as err:  # Whatever it is, the rest has to be sent.
            recorder.log("check", f"FAILED: sending {fields}: {type(err).__name__}")

    for _ in range(2):
        for side, key in ((Side.LEFT, "l"), (Side.RIGHT, "r")):
            target = before.side(side).target_temperature
            # The left is always sent, as its change may not have been seen.
            if side is Side.LEFT or bed.state.side(side).target_temperature != target:
                await attempt({f"{key}Temp": str(target)})
        # Setting a target can turn a side on, so power goes last.
        await asyncio.sleep(SETTLE)
        # Also sent if a side seems off, as its last report could be missing.
        for side, key in ((Side.LEFT, "l"), (Side.RIGHT, "r")):
            if before.side(side).power is False:
                await attempt({f"{key}Enable": "0"})
        await asyncio.sleep(SETTLE)
        if await bed.wait(
            "everything as before", lambda s: _settings(s) == _settings(before)
        ):
            return True
    recorder.log("check", f"CHECK THE BED: it was {_settings(before)}")
    return False


async def _connect(
    login: dict[str, Any],
    beds: dict[str, Bed],
    recorder: Recorder,
    failed: asyncio.Event,
) -> mqtt.Client:
    """Listen to each bed's topic. Sets failed if that stops working."""
    host = broker_host(str(login["brokerUrl"]))
    loop = asyncio.get_running_loop()

    # The callbacks run in the client's own thread.
    def connected(
        client: mqtt.Client, _: Any, __: Any, reason: Any, ___: Any = None
    ) -> None:
        recorder.log("mqtt", f"connected: {reason}")
        if reason.is_failure:
            loop.call_soon_threadsafe(failed.set)
        else:
            client.subscribe([(topic, 0) for topic in beds])

    def subscribed(
        _: mqtt.Client, __: Any, ___: int, reasons: Any, ____: Any = None
    ) -> None:
        recorder.log("mqtt", f"subscribed: {', '.join(map(str, reasons))}")
        if any(reason.is_failure for reason in reasons):
            loop.call_soon_threadsafe(failed.set)

    def disconnected(
        _: mqtt.Client, __: Any, ___: Any, reason: Any, ____: Any = None
    ) -> None:
        recorder.log("mqtt", f"disconnected: {reason}")
        loop.call_soon_threadsafe(failed.set)

    def received(_: mqtt.Client, __: Any, message: mqtt.MQTTMessage) -> None:
        if bed := beds.get(message.topic):
            loop.call_soon_threadsafe(bed.received, message.payload)

    client = mqtt.Client(
        CallbackAPIVersion.VERSION2,
        client_id=str(login["clientId"]),
        protocol=mqtt.MQTTv311,
        reconnect_on_failure=False,
    )
    client.username_pw_set(str(login["username"]), str(login["password"]))
    client.tls_set_context(ssl.create_default_context())
    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_disconnect = disconnected
    client.on_message = received
    await asyncio.to_thread(client.connect, host, BROKER_PORT, 30)
    client.loop_start()
    return client


async def _probe(args: argparse.Namespace, recorder: Recorder) -> int:
    email = os.environ.get("GHOSTBED_EMAIL") or input("GhostBed email: ")
    password = os.environ.get("GHOSTBED_PASSWORD") or getpass("GhostBed password: ")
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        api = Api(session, recorder, email.strip())
        await _sign_in(api, recorder, password)
        if args.renew:
            # Twice, as the second uses what the first returned.
            await api.renew()
            await api.renew()
        ids = [str(bed.get("devId") or "") for bed in await api.beds()]
        if not ids:
            recorder.log("bed", "This account has no beds")
            return 1
        if args.nudge_left and len(ids) > 1:
            recorder.log("bed", "This account has several beds, so not changing any")
            return 1
        login = await api.broker_login()
        beds = {status_topic(bed_id): Bed(recorder) for bed_id in ids}
        failed = asyncio.Event()
        client = await _connect(login, beds, recorder, failed)
        try:
            if args.nudge_left:
                (bed,) = beds.values()
                passed = await nudge_left(
                    bed, lambda fields: api.send(ids[0], fields), recorder
                )
                recorder.log("check", f"nudge {'passed' if passed else 'FAILED'}")
                if failed.is_set():
                    recorder.log("mqtt", "FAILED: not listening any more")
                    return 1
                return 0 if passed else 1
            recorder.log("mqtt", f"listening for {args.seconds:g} seconds")
            with suppress(TimeoutError):
                async with asyncio.timeout(args.seconds):
                    await failed.wait()
                recorder.log("mqtt", "FAILED: not listening any more")
                return 1
        finally:
            client.disconnect()
            client.loop_stop()
    return 0


def main() -> int:
    """Run the probe."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seconds", type=float, default=60, help="Seconds to listen")
    parser.add_argument("--renew", action="store_true", help="Renew the sign-in twice")
    parser.add_argument(
        "--nudge-left",
        action="store_true",
        help="Raise the left side's target by a degree, then put it back",
    )
    parser.add_argument("--record", type=Path, help="Also write events to this file")
    args = parser.parse_args()
    with args.record.open("a") if args.record else open(os.devnull, "w") as file:
        recorder = Recorder(file if args.record else None)
        try:
            return asyncio.run(_probe(args, recorder))
        except CloudError as err:
            recorder.log("error", str(err))
        except KeyboardInterrupt:
            recorder.log("error", "Stopped")
        except (aiohttp.ClientError, OSError, KeyError) as err:
            # Only the type, as the text could hold something private.
            recorder.log("error", type(err).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
