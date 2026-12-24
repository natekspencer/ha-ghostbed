"""Constants for the GhostBed Climate Pro protocol."""

import re
from enum import IntEnum

SERVICE_UUID = "8653000a-43e6-47b7-9cb0-5fc21d4ae340"
NOTIFY_UUID = "8653000b-43e6-47b7-9cb0-5fc21d4ae340"
WRITE_UUID = "8653000c-43e6-47b7-9cb0-5fc21d4ae340"
LOCAL_NAME_PREFIX = "GB"

_MODEL = re.compile(r"GB_B([1-4])(?:_|$)")
_SINGLE_ZONE_MODELS = ("3", "4")


def is_single_zone(name: str) -> bool:
    """Return whether a bed's Bluetooth name is that of a single-zone model.

    These beds only use the left side. The official app also recognizes some
    of them by a serial number, which is not known to be available over
    Bluetooth.
    """
    name = name.upper()
    if match := _MODEL.match(name):
        return match[1] in _SINGLE_ZONE_MODELS
    return "_S" in name or "-S" in name


BOOST_MINUTES = 60
"""Boost duration used by the official app."""


class Side(IntEnum):
    """Side of the bed."""

    LEFT = 0
    RIGHT = 1


class TemperatureUnit(IntEnum):
    """Temperature unit, with the values used by command 0x93."""

    CELSIUS = 0
    FAHRENHEIT = 1

    @property
    def min_temperature(self) -> int:
        """Return the lowest temperature the official app allows."""
        return 61 if self is TemperatureUnit.FAHRENHEIT else 16

    @property
    def max_temperature(self) -> int:
        """Return the highest temperature the official app allows."""
        return 104 if self is TemperatureUnit.FAHRENHEIT else 40


class Mode(IntEnum):
    """Operating mode of a side."""

    NORMAL = 0x00
    HYGIENE = 0x09
    """Manually started, four-hour hygiene cycle."""
    DAILY_HYGIENE = 0x0E
    """Scheduled, one-hour hygiene cycle."""


class ClimateResponse(IntEnum):
    """How quickly the bed moves toward the target temperature."""

    STANDARD = 0
    GENTLE = 1
    RESPONSIVE = 2


class ErrorCode(IntEnum):
    """Error codes, shown to users as E1 to E6."""

    NONE = 0
    WATER_LOW = 1
    TOO_COLD = 2
    TOO_HOT = 3
    NOT_LEVEL = 4
    UPDATE_FAILED = 5
    WATER_OVERHEATED = 6


class Code(IntEnum):
    """Message codes."""

    WIFI_SSID = 0x10
    SYNC_TIME = 0x12
    FIRMWARE_VERSION = 0x14
    BLUETOOTH_VERSION = 0x15
    VITALS = 0x72
    SETTINGS = 0x93
    POWER = 0xE0
    TEMPERATURE = 0xE1
    MODE = 0xE2
    TIMER = 0xE3
    CLIMATE = 0xE7
    TIMER_TOTAL = 0xE8
    AMBIENT = 0xE9
    DOUBLE_BED = 0xEB
    DAILY_HYGIENE = 0xEC
    TIMER_REMAINING = 0xED
    FAULT = 0xEF
    SCHEDULE_LEFT = 0xF2
    SCHEDULE_RIGHT = 0xF3
    RESPONSE = 0xF4
    RUN_SELF_TEST = 0xF5
    SELF_TEST = 0xF6
    BOOST = 0xF7
    FACTORY_RESET = 0xF8
