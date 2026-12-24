"""Wi-Fi connection to a bed, through GhostBed's cloud.

This needs aiohttp and paho-mqtt, so it is not imported by the package itself.
"""

import asyncio
import json
import logging
import ssl
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime
from typing import Any, Protocol

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from . import commands
from .base import BedClient, local_now, log_raw
from .cloud import BROKER_PORT, BrokerLogin, GhostBedCloud
from .cloud_commands import to_fields
from .const import ClimateResponse, Side
from .exceptions import FrameError, GhostBedConnectionError
from .frame import RawMessage, decode_frame
from .state import BedState

_LOGGER = logging.getLogger(__name__)

_KEEPALIVE = 30
_BROKER_TIMEOUT = 20
# The bed reports about every two seconds, so these allow for a poor connection.
_FIRST_REPORT_TIMEOUT = 20
_REPORT_TIMEOUT = 60
# A real bed's acknowledgements usually took less than two seconds.
_ACKNOWLEDGE_TIMEOUT = 5
# It sends something at least every three seconds, but was once silent for twenty.
# Commands sent then can be lost, so wait for it before sending one again.
_QUIET_AFTER = 4
_QUIET_TIMEOUT = 25
# What it sends after being silent comes all at once, in any order.
_CATCH_UP = 1
# Starting these twice could do more than starting them once.
_SEND_ONCE = {"selfTest"}


class Subscription(Protocol):
    """A subscription to a bed's status."""

    async def close(self) -> None:
        """End the subscription."""


type Subscriber = Callable[
    [BrokerLogin, str, Callable[[bytes], None], Callable[[], None]],
    Awaitable[Subscription],
]
"""Subscribes to a topic. The callbacks take a message, and that it was lost."""


class _PahoSubscription:
    """A subscription with paho-mqtt, which runs in a thread."""

    def __init__(self, client: mqtt.Client) -> None:
        self._client = client

    async def close(self) -> None:
        self._client.disconnect()
        await asyncio.to_thread(self._client.loop_stop)


def paho_subscriber(context: ssl.SSLContext | None = None) -> Subscriber:
    """Return a subscriber that uses paho-mqtt, with a TLS context if given."""

    async def subscribe(
        login: BrokerLogin,
        topic: str,
        received: Callable[[bytes], None],
        lost: Callable[[], None],
    ) -> Subscription:
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[None] = loop.create_future()

        def finish(problem: str | None) -> None:
            if ready.done():
                # Only after subscribing, not when closing after a refusal.
                if problem and not ready.cancelled() and not ready.exception():
                    lost()
            elif problem:
                ready.set_exception(GhostBedConnectionError(problem))
            else:
                ready.set_result(None)

        def call(function: Callable[..., None], *args: Any) -> None:
            # The callbacks below run in paho's thread, maybe as the loop closes.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(function, *args)

        def on_connect(
            client: mqtt.Client, _: Any, __: Any, reason: Any, ___: Any
        ) -> None:
            if reason.is_failure:
                call(finish, f"The broker refused the connection: {reason}")
            else:
                client.subscribe(topic)

        def on_subscribe(
            _: mqtt.Client, __: Any, ___: int, reasons: Any, ____: Any
        ) -> None:
            refused = any(reason.is_failure for reason in reasons)
            call(finish, "The broker refused the subscription" if refused else None)

        def on_disconnect(
            _: mqtt.Client, __: Any, ___: Any, reason: Any, ____: Any
        ) -> None:
            if reason.is_failure:
                _LOGGER.debug("The broker closed the connection: %s", reason)
            call(finish, f"The broker closed the connection: {reason}")

        def on_message(_: mqtt.Client, __: Any, message: mqtt.MQTTMessage) -> None:
            call(received, message.payload)

        client = mqtt.Client(
            CallbackAPIVersion.VERSION2,
            client_id=login.client_id,
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=False,
        )
        client.username_pw_set(login.username, login.password)
        client.tls_set_context(
            context or await asyncio.to_thread(ssl.create_default_context)
        )
        client.on_connect = on_connect
        client.on_subscribe = on_subscribe
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        subscription = _PahoSubscription(client)
        try:
            async with asyncio.timeout(_BROKER_TIMEOUT):
                await asyncio.to_thread(
                    client.connect, login.host, BROKER_PORT, _KEEPALIVE
                )
                client.loop_start()
                await ready
        except (OSError, TimeoutError) as err:
            await subscription.close()
            raise GhostBedConnectionError(
                f"Could not connect to the broker: {type(err).__name__}"
            ) from err
        except BaseException:
            await subscription.close()
            raise
        return subscription

    return subscribe


def status_messages(payload: bytes) -> list[RawMessage]:
    """Return the messages in a status, or none if it is of another kind.

    A status is JSON with a whole Bluetooth frame, in hex.
    """
    try:
        content = json.loads(payload)
        params = content.get("params") or content
        return decode_frame(bytes.fromhex(params["Ble"]))
    except AttributeError, FrameError, KeyError, TypeError, ValueError:
        return []


def is_acknowledgement(payload: bytes) -> bool:
    """Return whether a message says that a command arrived."""
    try:
        return bool(json.loads(payload)["cmd"] == "setting")
    except KeyError, TypeError, ValueError:
        return False


class GhostBedCloudClient(BedClient):
    """A connection to one bed over Wi-Fi.

    Commands and state are the same as over Bluetooth. The cloud can accept a
    command that has no effect, so commands wait to be acknowledged. They are sent
    again once if they are not, and then raise GhostBedConnectionError. If the bed
    has gone silent, this first waits for it, so a command can take a minute to fail.
    """

    def __init__(
        self,
        cloud: GhostBedCloud,
        bed_id: str,
        *,
        subscriber: Subscriber | None = None,
        now: Callable[[], datetime] = local_now,
    ) -> None:
        """Initialize the client."""
        if not bed_id or set(bed_id) & set("+#/"):
            raise ValueError("The bed's ID cannot be used in a topic")
        super().__init__(now)
        self._cloud = cloud
        self._bed_id = bed_id
        self._subscriber = subscriber or paho_subscriber()
        self._subscription: Subscription | None = None
        self._attempt = 0
        self._first_report: asyncio.Future[None] | None = None
        self._watchdog: asyncio.TimerHandle | None = None
        # Set to whether the command was acknowledged, or the connection lost.
        self._acknowledged: asyncio.Future[bool] | None = None
        self._last_heard = 0.0
        self._heard = asyncio.Event()

    @property
    def connected(self) -> bool:
        """Return whether the bed is reporting."""
        return self._watchdog is not None

    async def connect(self) -> None:
        """Connect and wait for the bed's first status."""
        async with self._connect_lock:
            if self.connected:
                return
            await self._close()
            # This also gets a new broker login, as they last for a day.
            login = await self._cloud.broker_login()
            self._state = BedState()
            self._attempt += 1
            attempt = self._attempt
            loop = asyncio.get_running_loop()
            self._first_report = first_report = loop.create_future()
            try:
                self._subscription = await self._subscriber(
                    login,
                    f"device/ghost/{self._bed_id}",
                    lambda payload: self._on_message(attempt, payload),
                    lambda: self._on_lost(attempt),
                )
                async with asyncio.timeout(_FIRST_REPORT_TIMEOUT):
                    await first_report
                if not self.connected:  # Lost again right after the report.
                    raise GhostBedConnectionError("The connection was lost")
            except TimeoutError as err:
                await self._close()
                raise GhostBedConnectionError(
                    "The bed is not reporting. Is its Wi-Fi on?"
                ) from err
            except BaseException:
                await self._close()
                raise
            finally:
                self._first_report = None
        self._notify_listeners()

    async def disconnect(self) -> None:
        """Disconnect. This waits for a connect() in progress."""
        async with self._connect_lock:
            await self._close()

    async def set_boost(self, side: Side, minutes: int) -> None:
        """Boost one side. Zero turns it off."""
        # Unlike over Bluetooth, the other side can be left out. That is safer, as
        # a report from before the last command could still be on its way.
        commands.set_boost(left_minutes=minutes, right_minutes=0)  # Checks the range.
        name = "l" if side is Side.LEFT else "r"
        await self._send_fields(
            {f"{name}BoostEn": str(int(minutes > 0)), f"{name}BoostLeft": str(minutes)}
        )

    async def set_climate_response(self, side: Side, response: ClimateResponse) -> None:
        """Set one side's climate response."""
        name = "l" if side is Side.LEFT else "r"
        await self._send_fields({f"{name}Run": str(int(response))})

    async def _send_fields(self, fields: dict[str, str]) -> None:
        async with self._write_lock:
            await self._set(fields)

    async def _write(self, *messages: RawMessage) -> None:
        log_raw("Sending", *messages)
        if fields := to_fields(*messages, now=self._now()):
            await self._set(fields)

    async def _set(self, fields: dict[str, str]) -> None:
        for _ in range(1 if _SEND_ONCE & fields.keys() else 2):
            if await self._set_once(fields):
                return
            _LOGGER.debug("The bed did not acknowledge %s", ", ".join(fields))
        raise GhostBedConnectionError("The bed did not acknowledge the command")

    async def _set_once(self, fields: dict[str, str]) -> bool:
        """Send fields with the time, and return whether they were acknowledged.

        Acknowledgements do not say what they are for, so a late one can be taken
        for that of the next command.
        """
        if not self.connected:
            raise GhostBedConnectionError("The bed is not connected")
        now = self._now()
        clock = to_fields(commands.sync_time(now), now=now)
        # It can arrive before the cloud's reply, so listen before sending.
        self._acknowledged = acknowledged = asyncio.get_running_loop().create_future()
        try:
            await self._request(fields | clock, acknowledged)
            await asyncio.wait({acknowledged}, timeout=_ACKNOWLEDGE_TIMEOUT)
            if not acknowledged.done() and await self._wait_if_quiet():
                await asyncio.wait({acknowledged}, timeout=_CATCH_UP)
            if not acknowledged.done():
                return False
            if acknowledged.result():
                return True
        finally:
            self._acknowledged = None
        raise GhostBedConnectionError("The connection was lost during a command")

    async def _request(
        self, fields: dict[str, str], acknowledged: asyncio.Future[bool]
    ) -> None:
        """Send fields to the cloud, giving up if the connection is lost."""
        request = asyncio.ensure_future(
            self._cloud.set_parameters(self._bed_id, fields)
        )
        try:
            either: set[asyncio.Future[Any]] = {request, acknowledged}
            await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
            # If it was lost, this is left for the caller to report.
            if request.done() or acknowledged.result():
                await request
        finally:
            if not request.done():
                request.cancel()
                await asyncio.wait({request})

    async def _wait_if_quiet(self) -> bool:
        """If the bed is silent, wait for it. Returns whether it was heard again."""
        if asyncio.get_running_loop().time() - self._last_heard < _QUIET_AFTER:
            return False
        _LOGGER.debug("The bed is silent, so the command waits for it")
        self._heard.clear()
        try:
            async with asyncio.timeout(_QUIET_TIMEOUT):
                await self._heard.wait()
        except TimeoutError:
            return False
        return True

    def _finish_command(self, acknowledged: bool) -> None:
        if self._acknowledged and not self._acknowledged.done():
            self._acknowledged.set_result(acknowledged)

    def _on_message(self, attempt: int, payload: bytes) -> None:
        if attempt != self._attempt:
            return
        self._last_heard = asyncio.get_running_loop().time()
        self._heard.set()
        if is_acknowledgement(payload):
            self._finish_command(True)
        if not (messages := status_messages(payload)):
            return
        if self._watchdog:
            self._watchdog.cancel()
        self._watchdog = asyncio.get_running_loop().call_later(
            _REPORT_TIMEOUT, self._on_silent, attempt
        )
        self._receive(*messages)
        if self._first_report and not self._first_report.done():
            self._first_report.set_result(None)

    def _on_silent(self, attempt: int) -> None:
        _LOGGER.debug("The bed has not reported for %s seconds", _REPORT_TIMEOUT)
        self._on_lost(attempt)

    def _on_lost(self, attempt: int) -> None:
        # Ignore subscriptions that were closed on purpose or already replaced.
        if attempt != self._attempt:
            return
        self._attempt += 1
        if self._first_report and not self._first_report.done():
            self._first_report.set_exception(
                GhostBedConnectionError("The connection to the broker was lost")
            )
        # What is left of the subscription is closed by the next connect().
        if self._stop_watching():
            self._notify_listeners()

    def _stop_watching(self) -> bool:
        self._finish_command(False)
        self._heard.set()  # There is nothing left to wait for.
        watchdog, self._watchdog = self._watchdog, None
        if watchdog:
            watchdog.cancel()
        return watchdog is not None

    async def _close(self) -> None:
        self._attempt += 1
        was_connected = self._stop_watching()
        subscription, self._subscription = self._subscription, None
        if subscription:
            await subscription.close()
        if was_connected:
            self._notify_listeners()
