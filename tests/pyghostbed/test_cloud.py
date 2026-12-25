"""Test the cloud account against a fake session."""

import asyncio
from typing import Any, cast

import aiohttp
import pytest

from custom_components.ghostbed.pyghostbed import (
    GhostBedAuthError,
    GhostBedConnectionError,
    GhostBedError,
)
from custom_components.ghostbed.pyghostbed.cloud import (
    API_URL,
    BrokerLogin,
    CloudBed,
    GhostBedCloud,
)

BEDS = "ghost/deviceBinding/getBinding"
REFRESH = "ghost/login/refresh"
LOGIN = "ghost/login/login"
BROKER = {
    "brokerUrl": "ssl://broker.example:8883",
    "clientId": "client",
    "username": "user",
    "password": "broker-password",
}


class FakeSession:
    """A cloud whose tokens and refresh tokens are numbered."""

    def __init__(self) -> None:
        """Initialize the session."""
        self.calls: list[tuple[str, Any, str | None]] = []
        self.valid = 0
        self.replies: dict[str, Any] = {}
        self.gate: asyncio.Event | None = None

    def post(
        self, url: str, *, json: Any, headers: dict[str, str], **_: Any
    ) -> _Response:
        """Return the reply to a call."""
        path = url.removeprefix(API_URL)
        token = headers.get("Authorization")
        self.calls.append((path, json, token))
        return _Response(self, path, json, token)

    def reply(self, path: str, body: Any, token: str | None) -> Any:
        """Handle a call."""
        if path in self.replies:
            return self.replies[path]
        if path == REFRESH and body != {"refreshToken": f"refresh{self.valid}"}:
            return {"code": 401, "message": "Expired"}
        if path in (REFRESH, LOGIN):
            self.valid += 1
            return _ok(
                {
                    "token": f"token{self.valid}",
                    "refreshToken": f"refresh{self.valid}",
                    "expiresIn": 3600,
                }
            )
        if path == "ghost/login/sendVerifyCode":
            return _ok(None)
        if token != f"token{self.valid}":
            return {"code": 401, "message": "Expired"}
        if path == BEDS:
            return _ok(
                [
                    {
                        "devId": "bed1",
                        "customName": "Bed",
                        "bluetoothName": "GB_B2_1",
                        "mac": "00:00:5E:00:53:01",
                    }
                ]
            )
        if path == "ghost/mqtt/credentials":
            return _ok(BROKER)
        return _ok("")

    def paths(self) -> list[str]:
        """Return the paths called."""
        return [path for path, _, _ in self.calls]


class _Response:
    def __init__(
        self, session: FakeSession, path: str, body: Any, token: str | None
    ) -> None:
        self._args = (path, body, token)
        self._session = session
        self._reply: Any = None
        self.status = 200

    async def __aenter__(self) -> _Response:
        self._reply = self._session.reply(*self._args)
        if self._session.gate and self._args[0] == REFRESH:
            await self._session.gate.wait()
        if isinstance(self._reply, Exception):
            raise self._reply
        if isinstance(self._reply, int):
            self.status, self._reply = self._reply, ValueError()
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def json(self, **_: Any) -> Any:
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply


def _ok(data: Any) -> dict[str, Any]:
    return {"code": 200, "message": "Operation successful", "data": data}


@pytest.fixture
def session() -> FakeSession:
    """Return a fake session."""
    return FakeSession()


def _cloud(session: FakeSession, **options: Any) -> GhostBedCloud:
    return GhostBedCloud(cast(aiohttp.ClientSession, session), **options)


async def test_sign_in(session: FakeSession) -> None:
    """Signing in takes an emailed code, and gives a token to keep."""
    kept: list[str] = []
    cloud = _cloud(session, on_refresh_token=kept.append)
    await cloud.request_code("me@example.com")
    await cloud.sign_in("me@example.com", "password", "123456")
    assert await cloud.beds() == [
        CloudBed("bed1", "Bed", "GB_B2_1", "00:00:5E:00:53:01")
    ]
    assert kept == ["refresh1"]
    assert cloud.refresh_token == "refresh1"
    assert session.calls == [
        (
            "ghost/login/sendVerifyCode",
            {"email": "me@example.com", "isNewUser": False},
            None,
        ),
        (
            LOGIN,
            {
                "emailName": "me@example.com",
                "password": "password",
                "verifyCode": "123456",
            },
            None,
        ),
        (BEDS, None, "token1"),
    ]


async def test_sign_in_refused(session: FakeSession) -> None:
    """A wrong password or code is not a connection problem."""
    session.replies[LOGIN] = {"code": 400, "message": "Invalid parameters"}
    with pytest.raises(GhostBedAuthError, match="Invalid parameters"):
        await _cloud(session).sign_in("me@example.com", "password", "0")


async def test_sent_values_are_hidden(session: FakeSession) -> None:
    """An error does not repeat the email, password or code."""
    message = "me@example.com, 6hunter6 and 6 are wrong"
    session.replies[LOGIN] = {"code": 400, "message": message}
    hidden = "<hidden>, <hidden> and <hidden> are wrong"
    with pytest.raises(GhostBedAuthError, match=hidden):
        await _cloud(session).sign_in("me@example.com", "6hunter6", "6")


async def test_refresh_token_is_enough(session: FakeSession) -> None:
    """A stored token is renewed once, however many calls need it."""
    kept: list[str] = []
    cloud = _cloud(session, refresh_token="refresh0", on_refresh_token=kept.append)
    await asyncio.gather(cloud.beds(), cloud.beds(), cloud.broker_login())
    assert session.paths().count(REFRESH) == 1
    assert kept == ["refresh1"]


async def test_renewed_before_it_expires(
    session: FakeSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A token is renewed a little early, not when it is refused."""
    now = 1000.0
    monkeypatch.setattr(
        "custom_components.ghostbed.pyghostbed.cloud.time.monotonic", lambda: now
    )
    cloud = _cloud(session, refresh_token="refresh0")
    await cloud.beds()
    now += 3500
    await cloud.beds()
    assert session.paths() == [REFRESH, BEDS, BEDS]
    now += 60
    await cloud.beds()
    assert session.paths()[3:] == [REFRESH, BEDS]


async def test_renewed_when_refused(session: FakeSession) -> None:
    """A token that stops working early is renewed, and the call repeated."""
    cloud = _cloud(session, refresh_token="refresh0")
    await cloud.beds()
    session.replies[BEDS] = {"code": 401, "message": "Expired"}
    with pytest.raises(GhostBedAuthError):
        await cloud.beds()
    assert session.paths() == [REFRESH, BEDS, BEDS, REFRESH, BEDS]


async def test_nothing_sent_once_signed_out(session: FakeSession) -> None:
    """After a refused renewal, the token that was in use is not tried either."""
    cloud = _cloud(session, refresh_token="refresh0")
    await cloud.beds()
    session.replies[BEDS] = session.replies[REFRESH] = {"code": 401, "message": "no"}
    for _ in range(2):
        with pytest.raises(GhostBedAuthError):
            await cloud.beds()
    assert session.paths() == [REFRESH, BEDS, BEDS, REFRESH]


async def test_renewal_survives_cancelling(session: FakeSession) -> None:
    """A new refresh token is kept even if nobody waits for it any more."""
    kept: list[str] = []
    cloud = _cloud(session, refresh_token="refresh0", on_refresh_token=kept.append)
    session.gate = asyncio.Event()
    task = asyncio.create_task(cloud.beds())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    session.gate.set()
    assert await cloud.beds()
    assert kept == ["refresh1"]


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ({"code": 401, "message": "no"}, GhostBedAuthError),
        ({"code": 400, "message": "no"}, GhostBedAuthError),
        (401, GhostBedAuthError),
        (
            {
                "code": 500,
                "message": "Refresh token is invalid, expired, or already used",
            },
            GhostBedAuthError,
        ),
        ({"code": 500, "message": "no"}, GhostBedConnectionError),
        (502, GhostBedConnectionError),
        (aiohttp.ClientConnectionError(), GhostBedConnectionError),
        (TimeoutError(), GhostBedConnectionError),
        (_ok(None), GhostBedError),
        (_ok({"token": "", "refreshToken": "a"}), GhostBedError),
    ],
)
async def test_renewal_problems(
    session: FakeSession, reply: Any, error: type[GhostBedError]
) -> None:
    """Only a refusal means signing in again. Others can be tried again."""
    kept: list[str | None] = []
    cloud = _cloud(session, refresh_token="refresh0", on_refresh_token=kept.append)
    session.replies[REFRESH] = reply
    with pytest.raises(GhostBedError) as caught:
        await cloud.beds()
    assert type(caught.value) is error
    del session.replies[REFRESH]
    if error is GhostBedAuthError:
        # Sending it again would end every sign-in on the account.
        with pytest.raises(GhostBedAuthError):
            await cloud.beds()
        assert session.paths() == [REFRESH]
        assert kept == [None]
    else:
        assert await cloud.beds()
        assert kept == ["refresh1"]


async def test_not_signed_in(session: FakeSession) -> None:
    """Nothing is sent without a refresh token."""
    with pytest.raises(GhostBedAuthError):
        await _cloud(session).beds()
    assert not session.calls


async def test_command(session: FakeSession) -> None:
    """Commands name the bed."""
    cloud = _cloud(session, refresh_token="refresh0")
    await cloud.set_parameters("bed1", {"lTemp": "80"})
    assert session.calls[-1] == (
        "ghost/ghostBedParameters/setParameters",
        {"devId": "bed1", "lTemp": "80"},
        "token1",
    )


async def test_broker_login(session: FakeSession) -> None:
    """A broker login does not show in logs."""
    login = await _cloud(session, refresh_token="refresh0").broker_login()
    assert login == BrokerLogin("broker.example", "client", "user", "broker-password")
    assert repr(login) == "BrokerLogin(host='broker.example')"


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {**BROKER, "brokerUrl": None},
        {**BROKER, "brokerUrl": "tcp://broker.example:1883"},
        {**BROKER, "brokerUrl": "ssl://broker.example:1883"},
        {**BROKER, "brokerUrl": "ssl://"},
        {**BROKER, "brokerUrl": "ssl://broker.example:bad"},
    ],
)
def test_bad_broker_login(data: Any) -> None:
    """Only TLS brokers on the usual port are used."""
    with pytest.raises(GhostBedError):
        BrokerLogin.from_reply(data)
