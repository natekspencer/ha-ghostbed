"""Test the cloud probe's decoding, and that it hides private values."""

import json
from typing import Any

import pytest

from custom_components.ghostbed.pyghostbed import RawMessage, encode_frame
from scripts.cloud_probe import (
    CloudError,
    broker_host,
    describe,
    describe_status,
    status_topic,
)

SECRET = "not-to-be-shown"


def _status(params: dict[str, Any]) -> str:
    return "\n".join(describe_status(json.dumps({"params": params}).encode()))


def test_status_is_decoded() -> None:
    """Frames and named fields are shown."""
    frame = encode_frame(RawMessage(0x93, bytes((1, 1, 1, 1))))
    text = _status({"Ble": frame.hex(), "lTemp": "80"})
    assert "Ble 93 01 01 01 01  SettingsMessage(" in text
    assert "lTemp = '80'" in text


@pytest.mark.parametrize("key", ["devId", "mac", "wifi", "devMsg", "somethingNew"])
def test_other_fields_are_hidden(key: str) -> None:
    """Values of fields not known to be safe are not shown."""
    for value in (SECRET, {"a": SECRET}, [SECRET]):
        text = _status({key: value})
        assert key in text
        assert SECRET not in text


def test_broker_login_is_hidden() -> None:
    """The bed's own broker login is not shown."""
    frame = encode_frame(RawMessage(0x50, SECRET.encode()))
    text = _status({"Ble": frame.hex()})
    assert text.endswith(f"Ble 50 ({len(SECRET)} bytes not shown)")


@pytest.mark.parametrize("payload", [SECRET.encode(), b"\xff\xfe", b"1234", b"[1]"])
def test_unexpected_status(payload: bytes) -> None:
    """Anything else is described without its content."""
    (line,) = describe_status(payload)
    assert line.startswith("not ")
    assert SECRET not in line


def test_frame_alone() -> None:
    """A frame can be sent without JSON around it."""
    frame = encode_frame(RawMessage(0xF8, b"\x00"))
    (line,) = describe_status(frame.hex().encode())
    assert line.startswith("F8 00  FactoryResetMessage(")


def test_describe_hides_values() -> None:
    """Only names, types and lengths are shown."""
    text = describe({"token": SECRET, "id": 123456, "user": {"email": SECRET}})
    assert text == "{token: <15 characters>, id: <int>, user: {email: <15 characters>}}"


def test_broker_must_use_tls() -> None:
    """Only TLS brokers on the usual port are used."""
    assert broker_host("ssl://broker.example:8883") == "broker.example"
    assert broker_host("mqtts://broker.example") == "broker.example"
    for url in ("tcp://broker.example:1883", "ssl://broker.example:1883", ""):
        with pytest.raises(CloudError):
            broker_host(url)


def test_topics_have_no_wildcards() -> None:
    """Only one bed's own topic can be listened to."""
    assert status_topic("abc") == "device/ghost/abc"
    for bed_id in ("", "+", "#", "a/b"):
        with pytest.raises(CloudError):
            status_topic(bed_id)
