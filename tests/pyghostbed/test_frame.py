"""Test framing, encryption and checksums.

The ciphertexts were made with OpenSSL, independently of this library:
printf <body> | xxd -r -p | openssl enc -aes-128-ecb -K <key> | xxd -p
"""

import pytest

from custom_components.ghostbed.pyghostbed import (
    FrameDecoder,
    FrameError,
    RawMessage,
    decode_frame,
    encode_frame,
)
from custom_components.ghostbed.pyghostbed.frame import HEADER, crc16, decode_body

VECTORS = [
    ([RawMessage(0xE0, b"\x01\xff")], "201b7391161567ee00c0485625b43f2b"),
    ([RawMessage(0xE1, b"\x00\x48")], "f576a2d8371e438206ae819be2970997"),
    ([RawMessage(0x93, b"\xff" * 4)], "c3df6744691f5c96ceae816be741df26"),
    (
        [RawMessage(0xE2, b"\x00\x09"), RawMessage(0xE2, b"\x01\x09")],
        "8c39ea07791a01ee6afd56b1d218d366",
    ),
]

POWER = RawMessage(0xE0, b"\x01\xff")
UNIT = RawMessage(0x93, b"\xff\x01\xff\xff")


def _frame(ciphertext: str) -> bytes:
    data = bytes.fromhex(ciphertext)
    frame = HEADER + bytes((len(data) + 5,)) + data
    return frame + crc16(frame).to_bytes(2, "little")


def test_crc16_check_value() -> None:
    """The published CRC-16/MODBUS check value."""
    assert crc16(b"123456789") == 0x4B37


@pytest.mark.parametrize(("messages", "ciphertext"), VECTORS)
def test_known_frames(messages: list[RawMessage], ciphertext: str) -> None:
    """Frames match independently encrypted ones in both directions."""
    assert encode_frame(*messages) == _frame(ciphertext)
    assert decode_frame(_frame(ciphertext)) == messages


@pytest.mark.parametrize(
    "frame",
    [
        b"",
        b"\xaa\x10",
        b"\xab" + encode_frame(POWER)[1:],
        encode_frame(POWER)[:-1],
        encode_frame(POWER)[:-1] + b"\x00\x00",
        encode_frame(POWER)[:-2] + b"\x00\x00",
        b"\xaa\x10\x06\x00\x00\x00",
        _frame("00" * 16),
    ],
)
def test_invalid_frames(frame: bytes) -> None:
    """Invalid frames are rejected."""
    with pytest.raises(FrameError):
        decode_frame(frame)


@pytest.mark.parametrize(
    "messages",
    [[], [RawMessage(1, bytes(254))], [RawMessage(1, bytes(253))], [POWER] * 60],
)
def test_encode_limits(messages: list[RawMessage]) -> None:
    """Empty and oversized frames are rejected."""
    with pytest.raises(FrameError):
        encode_frame(*messages)


def test_decode_body_ignores_malformed_tail() -> None:
    """Messages before a bad length are kept."""
    assert decode_body(bytes.fromhex("08 04E001FF 09E1 00")) == [POWER]
    assert decode_body(bytes.fromhex("06 04E001FF 00")) == [POWER]
    assert decode_body(b"") == []


@pytest.mark.parametrize("size", [1, 2, 3, 20, 100])
def test_decoder_reassembles(size: int) -> None:
    """Frames are found however the notifications are split."""
    stream = b"\x00\xaa" + encode_frame(POWER) + b"\x99" + encode_frame(UNIT)
    decoder = FrameDecoder()
    messages = []
    for start in range(0, len(stream), size):
        messages += decoder.feed(stream[start : start + size])
    assert messages == [POWER, UNIT]


@pytest.mark.parametrize(
    "junk",
    [
        b"\xaa\x10\x00",
        b"\xaa\x10\x15" + bytes(5),
        encode_frame(POWER)[:-1] + b"\x00",
    ],
)
def test_decoder_resyncs(junk: bytes) -> None:
    """A bad frame does not hide the good one after it."""
    assert FrameDecoder().feed(junk + encode_frame(UNIT)) == [UNIT]


def test_decoder_reset() -> None:
    """A partial frame is dropped on reset."""
    frame = encode_frame(POWER)
    decoder = FrameDecoder()
    assert decoder.feed(frame[:10]) == []
    decoder.reset()
    assert decoder.feed(frame[10:]) == []
    assert decoder.feed(frame) == [POWER]
