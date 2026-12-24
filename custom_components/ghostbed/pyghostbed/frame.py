"""Framing, encryption and checksums.

A frame is ``AA 10 <length> <ciphertext> <crc>``. The length covers the whole
frame and the CRC-16/MODBUS is sent low byte first. The ciphertext decrypts to
a body of ``<length> <message>...``, and each message is
``<length> <code> <payload>``. Lengths in the body include their own byte.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from .exceptions import FrameError

HEADER = b"\xaa\x10"

# Fixed key shared by every bed, so this obscures traffic but does not secure it.
_KEY = b"mmzn_blue_202309"
_BLOCK_SIZE = 16
_OVERHEAD = len(HEADER) + 1 + 2


@dataclass(frozen=True, slots=True)
class RawMessage:
    """A message code with its undecoded payload."""

    code: int
    payload: bytes = b""

    def __bytes__(self) -> bytes:
        """Return the message as it appears in a frame body."""
        length = len(self.payload) + 2
        if length > 0xFF:
            raise FrameError(f"Message of {length} bytes is too long")
        return bytes((length, self.code)) + self.payload


def crc16(data: bytes) -> int:
    """Return the CRC-16/MODBUS of data."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _cipher() -> Cipher[modes.ECB]:
    return Cipher(algorithms.AES(_KEY), modes.ECB())


def encode_body(messages: Iterable[RawMessage]) -> bytes:
    """Return the unencrypted body containing messages."""
    content = b"".join(bytes(message) for message in messages)
    if not content:
        raise FrameError("A frame needs at least one message")
    length = len(content) + 1
    if length > 0xFF:
        raise FrameError(f"Body of {length} bytes is too long")
    return bytes((length,)) + content


def decode_body(body: bytes) -> list[RawMessage]:
    """Split a body into messages, ignoring a malformed tail."""
    messages: list[RawMessage] = []
    if not body:
        return messages
    content = body[1 : body[0]]
    while content:
        length = content[0]
        if length < 2 or length > len(content):
            break
        messages.append(RawMessage(content[1], content[2:length]))
        content = content[length:]
    return messages


def encode_frame(*messages: RawMessage) -> bytes:
    """Return a frame, ready to write to the bed, containing messages."""
    padder = PKCS7(_BLOCK_SIZE * 8).padder()
    padded = padder.update(encode_body(messages)) + padder.finalize()
    encryptor = _cipher().encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    length = len(ciphertext) + _OVERHEAD
    if length > 0xFF:
        raise FrameError(f"Frame of {length} bytes is too long")
    frame = HEADER + bytes((length,)) + ciphertext
    return frame + crc16(frame).to_bytes(2, "little")


def _is_frame_length(length: int) -> bool:
    size = length - _OVERHEAD
    return size > 0 and size % _BLOCK_SIZE == 0


def decode_frame(frame: bytes) -> list[RawMessage]:
    """Return the messages in one complete frame.

    Raises FrameError if the frame is invalid.
    """
    if not frame.startswith(HEADER):
        raise FrameError("Frame header is missing")
    if len(frame) < _OVERHEAD or frame[2] != len(frame):
        raise FrameError("Frame length is wrong")
    if not _is_frame_length(len(frame)):
        raise FrameError("Ciphertext is not a whole number of blocks")
    if crc16(frame[:-2]) != int.from_bytes(frame[-2:], "little"):
        raise FrameError("Frame checksum is wrong")
    decryptor = _cipher().decryptor()
    padded = decryptor.update(frame[3:-2]) + decryptor.finalize()
    unpadder = PKCS7(_BLOCK_SIZE * 8).unpadder()
    try:
        body = unpadder.update(padded) + unpadder.finalize()
    except ValueError as err:
        raise FrameError("Frame could not be decrypted") from err
    return decode_body(body)


class FrameDecoder:
    """Reassemble messages from Bluetooth notifications.

    Frames may be split across notifications or share one. Invalid data is
    skipped and decoding resumes at the next header.
    """

    def __init__(self) -> None:
        """Initialize the decoder."""
        self._buffer = bytearray()

    def reset(self) -> None:
        """Drop any partial frame. Call this when the connection is lost."""
        self._buffer.clear()

    def feed(self, data: bytes) -> list[RawMessage]:
        """Add received data and return the messages it completes."""
        self._buffer += data
        messages: list[RawMessage] = []
        while True:
            start = self._buffer.find(HEADER)
            if start < 0:
                # The last byte may be the first half of a header.
                keep = 1 if self._buffer.endswith(HEADER[:1]) else 0
                del self._buffer[: len(self._buffer) - keep]
                return messages
            del self._buffer[:start]
            if len(self._buffer) < 3:
                return messages
            length = self._buffer[2]
            if not _is_frame_length(length):
                del self._buffer[: len(HEADER)]
                continue
            if len(self._buffer) < length:
                return messages
            try:
                messages += decode_frame(bytes(self._buffer[:length]))
            except FrameError:
                del self._buffer[: len(HEADER)]
            else:
                del self._buffer[:length]
