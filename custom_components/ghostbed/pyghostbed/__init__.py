"""Library for the GhostBed Climate Pro."""

from . import commands
from .base import BedClient
from .client import GhostBedClient
from .const import (
    BOOST_MINUTES,
    LOCAL_NAME_PREFIX,
    NOTIFY_UUID,
    SERVICE_UUID,
    WRITE_UUID,
    ClimateResponse,
    ErrorCode,
    Mode,
    Side,
    TemperatureUnit,
    is_single_zone,
)
from .exceptions import (
    FrameError,
    GhostBedAuthError,
    GhostBedConnectionError,
    GhostBedError,
)
from .frame import FrameDecoder, RawMessage, decode_frame, encode_frame
from .messages import Message, parse_message
from .schedule import Schedule
from .state import Action, BedState, SideState

__all__ = [
    "BOOST_MINUTES",
    "LOCAL_NAME_PREFIX",
    "NOTIFY_UUID",
    "SERVICE_UUID",
    "WRITE_UUID",
    "Action",
    "BedClient",
    "BedState",
    "ClimateResponse",
    "ErrorCode",
    "FrameDecoder",
    "FrameError",
    "GhostBedAuthError",
    "GhostBedClient",
    "GhostBedConnectionError",
    "GhostBedError",
    "Message",
    "Mode",
    "RawMessage",
    "Schedule",
    "Side",
    "SideState",
    "TemperatureUnit",
    "commands",
    "decode_frame",
    "encode_frame",
    "is_single_zone",
    "parse_message",
]
