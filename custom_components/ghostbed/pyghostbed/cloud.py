"""GhostBed's cloud API: signing in, listing beds and sending commands."""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Self
from urllib.parse import urlsplit

import aiohttp

from .const import Side
from .exceptions import GhostBedAuthError, GhostBedConnectionError, GhostBedError
from .sleep import (
    SleepReport,
    SleepWindow,
    windows_from_reply,
    windows_to_fields,
)

_LOGGER = logging.getLogger(__name__)

API_URL = "https://climate-pro-api.ghostbed.technology/"
BROKER_PORT = 8883

_TIMEOUT = aiohttp.ClientTimeout(total=30)
_OK = 200
_UNAUTHORIZED = 401
# What the official app takes as having to sign in again.
_RENEWAL_REFUSED = {400, 401, 403}
# A refresh token that has ended gets the same code as a problem with the server, 500,
# with "Refresh token is invalid, expired, or already used".
_TOKEN_ENDED = "refresh token is invalid"
# Renew tokens this long before they expire.
_EARLY = 60


@dataclass(frozen=True, slots=True)
class CloudBed:
    """A bed on an account."""

    id: str
    name: str | None
    """The name the user gave it."""
    bluetooth_name: str | None
    """The name it advertises, which shows what model it is."""
    mac: str | None


@dataclass(frozen=True, slots=True)
class BrokerLogin:
    """A short-lived login for the MQTT broker."""

    host: str
    client_id: str = field(repr=False)
    username: str = field(repr=False)
    password: str = field(repr=False)

    @classmethod
    def from_reply(cls, data: Any) -> Self:
        """Return the login in a reply, allowing only TLS on the usual port."""
        try:
            url = urlsplit(data["brokerUrl"].strip())
            port = url.port or BROKER_PORT
            login = cls(
                url.hostname or "", data["clientId"], data["username"], data["password"]
            )
        except AttributeError, KeyError, TypeError, ValueError:
            raise GhostBedError("The cloud sent an invalid broker login") from None
        if url.scheme not in {"ssl", "tls", "mqtts"} or port != BROKER_PORT:
            raise GhostBedError("The cloud sent a broker without TLS")
        if not login.host:
            raise GhostBedError("The cloud sent an invalid broker login")
        return login


class GhostBedCloud:
    """An account on GhostBed's cloud.

    Signing in needs a code that is emailed each time. After that, only the
    refresh token is needed. It is replaced whenever it is used, which happens
    about every hour, so on_refresh_token must store each new one.

    Trying one that was used before, or whose sign-in has ended, ends every sign-in
    on the account, also those of the app. So a refused one is forgotten, and
    on_refresh_token gets None to do the same.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        refresh_token: str | None = None,
        on_refresh_token: Callable[[str | None], None] | None = None,
    ) -> None:
        """Initialize the account."""
        self._session = session
        self._refresh_token = refresh_token
        self._on_refresh_token = on_refresh_token
        self._token: str | None = None
        self._expires = 0.0
        self._renewal: asyncio.Task[str] | None = None

    @property
    def refresh_token(self) -> str | None:
        """Return the token to keep for the next time."""
        return self._refresh_token

    async def request_code(self, email: str) -> None:
        """Have a sign-in code emailed."""
        self._check(
            *await self._post(
                "ghost/login/sendVerifyCode", {"email": email, "isNewUser": False}
            )
        )

    async def sign_in(self, email: str, password: str, code: str) -> None:
        """Sign in with an emailed code. Neither the password nor code is kept."""
        reply_code, message, data = await self._post(
            "ghost/login/login",
            {"emailName": email, "password": password, "verifyCode": code},
        )
        # A wrong password or code gives a general error, such as 400.
        if 400 <= reply_code < 500:
            raise GhostBedAuthError(f"The sign-in was refused: {message}")
        self._store(self._check(reply_code, message, data))
        _LOGGER.debug("Signed in")

    async def beds(self) -> list[CloudBed]:
        """Return the account's beds."""
        beds = await self._call("ghost/deviceBinding/getBinding")
        try:
            return [
                CloudBed(
                    id=str(bed["devId"]),
                    name=bed.get("customName"),
                    bluetooth_name=bed.get("bluetoothName"),
                    mac=bed.get("mac"),
                )
                for bed in beds or []
                if bed.get("devId")
            ]
        except AttributeError, TypeError:
            raise GhostBedError("The cloud sent an invalid list of beds") from None

    async def broker_login(self) -> BrokerLogin:
        """Return a new login for the MQTT broker."""
        return BrokerLogin.from_reply(await self._call("ghost/mqtt/credentials"))

    async def set_parameters(self, bed_id: str, fields: dict[str, str]) -> None:
        """Send a command to a bed.

        Use the fields from the cloud_commands module. Others can reset the bed.
        """
        await self._call(
            "ghost/ghostBedParameters/setParameters", {"devId": bed_id, **fields}
        )

    async def sleep_report(
        self, bed_id: str, side: Side, night: date
    ) -> SleepReport | None:
        """Return a side's report for the night that starts on a date.

        It can change until its sleep window ends, or when the window is changed.
        """
        return SleepReport.from_reply(
            await self._call(
                "ghost/macReport/getMacReport",
                {
                    "macId": bed_id,
                    "type": 1 if side is Side.LEFT else 2,
                    "reportTime": night.isoformat(),
                    "lang": "en",
                },
            )
        )

    async def sleep_windows(self, bed_id: str) -> dict[Side, SleepWindow]:
        """Return the part of the day that each side's reports cover."""
        return windows_from_reply(
            await self._call("ghost/sleepWindow/getSleepWindow", {"macId": bed_id})
        )

    async def set_sleep_windows(
        self, bed_id: str, windows: dict[Side, SleepWindow]
    ) -> None:
        """Set the windows, which can only be done for both sides at once.

        The cloud then makes new reports, also for nights that have ended.
        """
        await self._call(
            "ghost/sleepWindow/updateSleepWindow",
            {"macId": bed_id, **windows_to_fields(windows)},
        )

    async def _call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        """Make a call that needs a token, renewing it if needed."""
        token = self._token
        if token is None or time.monotonic() >= self._expires:
            token = await self._renew(token)
        reply = await self._post(path, body, token)
        if reply[0] == _UNAUTHORIZED:
            reply = await self._post(path, body, await self._renew(token))
            if reply[0] == _UNAUTHORIZED:
                raise GhostBedAuthError("The cloud refused a new token")
        return self._check(*reply)

    async def _renew(self, used: str | None) -> str:
        """Return a token newer than the one that was used."""
        # Each refresh token works once, so calls share one renewal, which goes on
        # if they are cancelled. Otherwise its new refresh token would be lost.
        if self._renewal is None or self._renewal.done():
            if self._token is not None and self._token != used:
                return self._token
            self._renewal = asyncio.create_task(self._request_renewal())
        return await asyncio.shield(self._renewal)

    async def wait_until_renewed(self) -> None:
        """Wait for a renewal in progress, if any, before the token is used elsewhere.

        Otherwise, whoever uses it next could have the one that was just used up.
        """
        if self._renewal:
            await asyncio.wait({self._renewal})

    async def _request_renewal(self) -> str:
        if not self._refresh_token:
            raise GhostBedAuthError("Not signed in")
        code, message, data = await self._post(
            "ghost/login/refresh", {"refreshToken": self._refresh_token}
        )
        if code in _RENEWAL_REFUSED:
            self._token = None
            self._keep(None)
            raise GhostBedAuthError(f"The sign-in was not renewed: {message}")
        token = self._store(self._check(code, message, data))
        _LOGGER.debug("Renewed the sign-in")
        return token

    def _store(self, data: Any) -> str:
        try:
            token, refresh_token = data["token"], data["refreshToken"]
            lifetime = float(data.get("expiresIn") or 0)
        except AttributeError, KeyError, TypeError, ValueError:
            raise GhostBedError("The cloud sent an invalid token") from None
        if not (isinstance(token, str) and token and refresh_token):
            raise GhostBedError("The cloud sent an invalid token")
        self._token = token
        # Without a lifetime, use it until it is refused.
        self._expires = (
            time.monotonic() + max(lifetime - _EARLY, _EARLY)
            if lifetime
            else float("inf")
        )
        self._keep(str(refresh_token))
        return token

    def _keep(self, refresh_token: str | None) -> None:
        self._refresh_token = refresh_token
        if self._on_refresh_token:
            self._on_refresh_token(refresh_token)

    @staticmethod
    def _check(code: int, message: str, data: Any) -> Any:
        if code != _OK:
            raise GhostBedError(f"The cloud refused the request: {message} ({code})")
        return data

    async def _post(
        self, path: str, body: dict[str, Any] | None = None, token: str | None = None
    ) -> tuple[int, str, Any]:
        """Return the code, message and data of a reply."""
        _LOGGER.debug("Calling %s", path)
        try:
            async with self._session.post(
                API_URL + path,
                json=body,
                # The token goes in as it is, without "Bearer".
                headers={"Authorization": token} if token else {},
                timeout=_TIMEOUT,
                allow_redirects=False,
            ) as response:
                status = response.status
                reply = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise GhostBedConnectionError(
                f"Could not reach the cloud: {type(err).__name__}"
            ) from err
        except ValueError:
            reply = None
        # The status is 200 even for errors, which have a code of their own.
        if status == _UNAUTHORIZED:
            return status, "Unauthorized", None
        if not isinstance(reply, dict) or not isinstance(reply.get("code"), int):
            raise GhostBedConnectionError(f"The cloud sent HTTP {status} and no reply")
        code: int = reply["code"]
        # Hide anything private, in case the cloud repeats what it was sent.
        message = str(reply.get("message"))
        values = [
            v for v in (*(body or {}).values(), token) if v and isinstance(v, str)
        ]
        # Longest first, as one could contain another.
        for value in sorted(values, key=len, reverse=True):
            message = message.replace(value, "<hidden>")
        if code >= 500:
            if _TOKEN_ENDED in message.lower():
                return _UNAUTHORIZED, message, None
            raise GhostBedConnectionError(
                f"The cloud had a problem: {message} ({code})"
            )
        return code, message, reply.get("data")
