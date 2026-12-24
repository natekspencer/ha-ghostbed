"""Record what a bed sends through GhostBed's cloud, without changing anything.

This signs in to a GhostBed account, lists its beds, asks for a broker login and
listens to the beds' status. It never publishes to the broker or calls the API
that changes settings.

It asks for the email and password, or takes them from GHOSTBED_EMAIL and
GHOSTBED_PASSWORD. Neither is printed or recorded, and nor are tokens, broker
logins or IDs. Recordings do include heart and breathing rates.

    PYTHONPATH=. uv run python scripts/cloud_probe.py
    PYTHONPATH=. uv run python scripts/cloud_probe.py --record cloud.jsonl
"""

import argparse
import asyncio
import json
import os
import ssl
import sys
import time
from getpass import getpass
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import aiohttp
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from custom_components.ghostbed.pyghostbed import (
    GhostBedError,
    decode_frame,
    parse_message,
)

API_URL = "https://climate-pro-api.ghostbed.technology/"
BROKER_PORT = 8883
OK = 200

# The only calls this makes.
LOGIN = "ghost/login/login"
SEND_CODE = "ghost/login/sendVerifyCode"
BEDS = "ghost/deviceBinding/getBinding"
BROKER_LOGIN = "ghost/mqtt/credentials"

# The bed's own broker login.
PRIVATE_CODES = {0x50}
# Fields whose values are safe to show. Others only show their type and length.
_SIDE_FIELDS = {
    *("Enable", "Type", "Temp", "Mode", "WorkTime", "Timer", "Date", "DayRepeat"),
    *("PreType", "PreTemp", "CustomM1", "CustomM2", "CustomM3", "Run", "BoostLeft"),
    *("BoostEn", "CurrTemp", "Water", "TimeLeft"),
}
PUBLIC_FIELDS = {
    *("deviceTime", "quiet", "dryEn", "dryTime", "dryType", "shiftSide", "factory"),
    *("requestFactory", "updateUi", "tempUint", "enMultiTemp", "selfTest"),
    *("selfTestStep", "selfTestRes", "envTemp", "devTemp", "createdAt", "updatedAt"),
    *(side + field for side in "lr" for field in _SIDE_FIELDS),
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
        """Record an event."""
        elapsed = time.monotonic() - self._start
        print(f"{elapsed:7.2f}  {kind:<8} {text}", flush=True)
        if self._file:
            entry = {"t": round(elapsed, 3), "kind": kind, "text": text}
            self._file.write(json.dumps(entry) + "\n")
            self._file.flush()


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
        lines.append(f"around params: {describe({**content, 'params': None})}")
        content = params
    for key, value in content.items():
        if key == "Ble" and isinstance(value, str) and value:
            lines += [f"Ble {line}" for line in _describe_hex(value)]
        elif key in PUBLIC_FIELDS and not isinstance(value, dict | list):
            lines.append(f"{key} = {value!r}")
        else:
            lines.append(f"{key} = {describe(value)}")
    return lines


def _describe_hex(text: str) -> list[str]:
    try:
        return describe_frame(bytes.fromhex(text))
    except (ValueError, GhostBedError) as err:
        return [f"not a frame, {len(text)} characters: {type(err).__name__}"]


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

    async def _post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        # The app sends the token as it is, without "Bearer".
        headers = {"Authorization": self._token} if self._token else {}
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


async def _listen(
    login: dict[str, Any], topics: list[str], seconds: float, recorder: Recorder
) -> int:
    """Listen to topics, returning how many messages arrived."""
    host = broker_host(str(login["brokerUrl"]))
    count = 0

    def connected(
        client: mqtt.Client, _: Any, __: Any, reason: Any, ___: Any = None
    ) -> None:
        recorder.log("mqtt", f"connected: {reason}")
        if not reason.is_failure:
            client.subscribe([(topic, 0) for topic in topics])

    def subscribed(
        _: mqtt.Client, __: Any, ___: int, reasons: Any, ____: Any = None
    ) -> None:
        recorder.log("mqtt", f"subscribed: {', '.join(map(str, reasons))}")

    def disconnected(
        _: mqtt.Client, __: Any, ___: Any, reason: Any, ____: Any = None
    ) -> None:
        recorder.log("mqtt", f"disconnected: {reason}")

    def received(_: mqtt.Client, __: Any, message: mqtt.MQTTMessage) -> None:
        nonlocal count
        count += 1
        bed = topics.index(message.topic) + 1 if message.topic in topics else "?"
        recorder.log(
            "status",
            f"bed {bed}, {len(message.payload)} bytes, retained {message.retain}",
        )
        for line in describe_status(message.payload):
            recorder.log("status", f"  {line}")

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
    recorder.log("mqtt", f"connecting, then listening for {seconds:g} seconds")
    await asyncio.to_thread(client.connect, host, BROKER_PORT, 30)
    client.loop_start()
    try:
        await asyncio.sleep(seconds)
    finally:
        client.disconnect()
        client.loop_stop()
    return count


async def _probe(args: argparse.Namespace, recorder: Recorder) -> int:
    email = os.environ.get("GHOSTBED_EMAIL") or input("GhostBed email: ")
    password = os.environ.get("GHOSTBED_PASSWORD") or getpass("GhostBed password: ")
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        api = Api(session, recorder, email.strip())
        await _sign_in(api, recorder, password)
        beds = await api.beds()
        if not beds:
            recorder.log("bed", "This account has no beds")
            return 1
        login = await api.broker_login()
    topics = [status_topic(str(bed.get("devId") or "")) for bed in beds]
    offered = login.get("subscribeTopics") or []
    recorder.log("mqtt", f"topics match the login's: {set(topics) <= set(offered)}")
    count = await _listen(login, topics, args.seconds, recorder)
    recorder.log("mqtt", f"{count} messages received")
    return 0 if count else 1


def main() -> int:
    """Run the probe."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seconds", type=float, default=60, help="Seconds to listen")
    parser.add_argument("--record", type=Path, help="Also write events to this file")
    args = parser.parse_args()
    with args.record.open("a") if args.record else open(os.devnull, "w") as file:
        recorder = Recorder(file if args.record else None)
        try:
            return asyncio.run(_probe(args, recorder))
        except CloudError as err:
            recorder.log("error", str(err))
        except (aiohttp.ClientError, OSError, KeyError) as err:
            # Only the type, as the text could hold something private.
            recorder.log("error", type(err).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
