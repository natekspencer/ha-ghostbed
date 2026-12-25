"""A stand-in for GhostBed's cloud, with a bed on an account."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

from custom_components.ghostbed.pyghostbed import (
    GhostBedConnectionError,
    RawMessage,
    encode_frame,
)
from custom_components.ghostbed.pyghostbed.cloud import BrokerLogin

EMAIL = "sleeper@example.com"
PASSWORD = "correct"
CODE = "123456"
BED = {
    "devId": "device000001",
    "customName": "Bed",
    "bluetoothName": "GB_B2_005301",
    "mac": "00:00:5e:00:53:01",
}


class FakeCloud:
    """Replies to calls, and sends the bed's status.

    As on the real one, a refresh token works only once.
    """

    def __init__(self) -> None:
        """Initialize the cloud."""
        self.beds: list[dict[str, Any]] = [dict(BED)]
        self.email = EMAIL
        self.online = True
        self.reporting = True
        self.codes_sent = 0
        self.valid: set[str] = set()
        self.sent: list[dict[str, str]] = []
        self.open = 0
        self.topics: list[str] = []
        self.renewing: asyncio.Event | None = None
        self.power = 0
        self.target = 80
        # Sleep reports by side (1 or 2) and date.
        self.reports: dict[tuple[int, str], dict[str, Any]] = {}
        self.reports_fail = False
        self.window: dict[str, str] | None = {
            **{"lInBed": "22:00", "lUpBed": "07:00"},
            **{"rInBed": "23:15", "rUpBed": "08:00"},
        }
        self._issued = 0
        self.refused = 0
        self._received: Callable[[bytes], None] | None = None
        self._lost: Callable[[], None] | None = None

    def issue(self) -> str:
        """Return a new refresh token."""
        self._issued += 1
        token = f"refresh{self._issued}"
        self.valid.add(token)
        return token

    def sign_out(self) -> None:
        """End every sign-in, with the tokens in use."""
        self.valid.clear()
        self._issued += 1

    async def post(
        self, path: str, body: dict[str, Any] | None = None, token: str | None = None
    ) -> tuple[int, str, Any]:
        """Return the code, message and data for a call."""
        if not self.online:
            raise GhostBedConnectionError("Could not reach the cloud")
        body = body or {}
        match path.removeprefix("ghost/"):
            case "login/sendVerifyCode":
                if body["email"] != self.email:
                    return 400, "Unknown email", None
                self.codes_sent += 1
                return 200, "", None
            case "login/login":
                given = (body["emailName"], body["password"], body["verifyCode"])
                if given != (self.email, PASSWORD, CODE):
                    return 400, "Invalid parameters", None
                return 200, "", self._tokens()
            case "login/refresh":
                if body["refreshToken"] not in self.valid:
                    # This also ends the other sign-ins, once they have to be renewed.
                    self.valid.clear()
                    self.refused += 1
                    return 401, "Unauthorized", None
                self.valid.remove(body["refreshToken"])
                if self.renewing:
                    await self.renewing.wait()
                return 200, "", self._tokens()
        if token != f"token{self._issued}":
            return 401, "Unauthorized", None
        match path.removeprefix("ghost/"):
            case "deviceBinding/getBinding":
                return 200, "", self.beds
            case "mqtt/credentials":
                login = {"clientId": "c", "username": "u", "password": "p"}
                return 200, "", {"brokerUrl": "ssl://broker.example:8883", **login}
            case "macReport/getMacReport":
                assert body["macId"] == BED["devId"]
                if self.reports_fail:
                    return 400, "Not now", None
                return 200, "", self.reports.get((body["type"], body["reportTime"]))
            case "sleepWindow/getSleepWindow":
                assert body == {"macId": BED["devId"]}
                return 200, "", self.window
            case "sleepWindow/updateSleepWindow":
                assert body.pop("macId") == BED["devId"]
                if self.reports_fail:
                    return 400, "Not now", None
                self.window = body
                return 200, "", body
            case "ghostBedParameters/setParameters":
                assert body.pop("devId") == BED["devId"]
                assert body.pop("deviceTime")
                self.sent.append(body)
                self.power = int(body.get("lEnable", self.power))
                self.target = int(body.get("lTemp", self.target))
                self._send(b'{"cmd": "setting"}')
                self.report()
                return 200, "", None
        raise AssertionError(path)

    def _tokens(self) -> dict[str, Any]:
        refresh_token = self.issue()
        return {
            "token": f"token{self._issued}",
            "refreshToken": refresh_token,
            "expiresIn": 3600,
        }

    async def subscribe(
        self,
        _: BrokerLogin,
        topic: str,
        received: Callable[[bytes], None],
        lost: Callable[[], None],
    ) -> FakeCloud:
        """Subscribe to the bed."""
        assert topic in {f"device/ghost/{bed['devId']}" for bed in self.beds}
        self.topics.append(topic)
        self._received, self._lost = received, lost
        self.open += 1
        if self.reporting:
            asyncio.get_running_loop().call_soon(self.report)
        return self

    async def close(self) -> None:
        """End the subscription."""
        self.open -= 1

    def report(self) -> None:
        """Send the bed's status."""
        climate = (self.power, 0, 70, self.target, 71, 65, 0, 0, 0, 0, 1, 1)
        frame = encode_frame(
            RawMessage(0x93, bytes((1, 1, 1, 1))), RawMessage(0xE7, bytes(climate))
        )
        self._send(json.dumps({"params": {"Ble": frame.hex()}}).encode())

    def drop_connection(self) -> None:
        """Lose the connection to the broker."""
        assert self._lost
        self._lost()

    def _send(self, payload: bytes) -> None:
        assert self._received
        self._received(payload)
