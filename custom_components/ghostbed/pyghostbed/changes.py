"""Describe changes of a bed's state in words, for logs."""

from collections.abc import Iterator
from dataclasses import fields
from datetime import time
from enum import Enum
from typing import Any

from .const import ClimateResponse, ErrorCode, Mode, TemperatureUnit
from .state import BedState, SideState

# Vital signs are health data. Logs are often shared, so only whether there is a
# reading is said.
_VITALS = {"heart_rate", "breathing_rate"}
_MINUTES = {"timer_remaining", "timer_total", "boost_remaining"}
_ENUMS: dict[str, type[Enum]] = {
    "climate_response": ClimateResponse,
    "error": ErrorCode,
    "mode": Mode,
}
# Too long to show, and what changed would not be clear.
_UNSHOWN = {"schedule", "self_test"}
# The same as whether there are vital signs.
_LEFT_OUT = {"in_bed"}
_LABELS = {
    "bluetooth_on": "bluetooth",
    "wifi_on": "wifi",
    "daily_hygiene_enabled": "daily hygiene",
}
# What a real bed reports as its mode when no hygiene cycle is running.
_NO_MODE = 0xFE


def describe_changes(old: BedState, new: BedState) -> list[str]:
    """Return what changed, such as "left target temperature 66 → 68 °F".

    What is not known yet in the new state is left out.
    """
    return [
        *_changes("left ", old.left, new.left, old.unit, new.unit),
        *_changes("right ", old.right, new.right, old.unit, new.unit),
        *_changes("", old, new, old.unit, new.unit),
    ]


def _changes[T: (BedState, SideState)](
    prefix: str,
    old: T,
    new: T,
    old_unit: TemperatureUnit | None,
    unit: TemperatureUnit | None,
) -> Iterator[str]:
    for field in fields(new):
        name = field.name
        before, after = getattr(old, name), getattr(new, name)
        if isinstance(after, SideState) or name in _LEFT_OUT:
            continue
        if name in _VITALS:
            before, after = before is not None, after is not None
        elif after is None and name != "boost_remaining":
            continue
        if before == after:
            continue
        label = prefix + _LABELS.get(name, name.replace("_", " "))
        if name in _VITALS:
            yield f"{label}: {'reading' if after else 'no reading'}"
        elif name in _UNSHOWN:
            yield f"{label} changed" if before is not None else f"{label} received"
        elif before is None and name != "boost_remaining":
            yield f"{label} {_text(name, after)}{_suffix(name, after, unit)}"
        else:
            suffix = _suffix(name, after, unit)
            old_suffix = _suffix(name, before, old_unit)
            if name in _MINUTES or old_suffix == suffix:
                old_suffix = ""  # Once is enough.
            before, after = _text(name, before), _text(name, after)
            yield f"{label} {before}{old_suffix} → {after}{suffix}"


def _suffix(name: str, value: Any, unit: TemperatureUnit | None) -> str:
    if name in _MINUTES and value is not None:
        return " min"
    if name.endswith("temperature") and unit is not None:
        return f" °{unit.name[0]}"
    return ""


def _text(name: str, value: Any) -> str:
    if value is None:
        return "off"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, time):
        return f"{value:%H:%M}"
    if name == "mode" and value == _NO_MODE:
        return "none"
    if enum := _ENUMS.get(name):
        try:
            value = enum(value)
        except ValueError:
            return f"unknown ({value})"
    if isinstance(value, Enum):
        return value.name.lower().replace("_", " ")
    return str(value)
