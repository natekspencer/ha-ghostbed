"""Tests for describing changes in words."""

from dataclasses import replace
from datetime import time
from typing import Any

import pytest

from custom_components.ghostbed.pyghostbed import BedState, SideState, TemperatureUnit
from custom_components.ghostbed.pyghostbed.changes import describe_changes

BED = BedState(
    unit=TemperatureUnit.FAHRENHEIT,
    left=SideState(power=False, target_temperature=66, heart_rate=60),
)


@pytest.mark.parametrize(
    ("left", "text"),
    [
        ({"target_temperature": 68}, "left target temperature 66 → 68 °F"),
        ({"power": True}, "left power off → on"),
        ({"heart_rate": 61}, None),
        ({"heart_rate": None}, "left heart rate: no reading"),
        ({"breathing_rate": 14}, "left breathing rate: reading"),
        ({"climate_response": 1}, "left climate response gentle"),
        ({"mode": 0x77}, "left mode unknown (119)"),
        ({"mode": 0xFE}, "left mode none"),
        ({"boost_remaining": 60}, "left boost remaining off → 60 min"),
        ({"timer_remaining": 30}, "left timer remaining 30 min"),
        ({"target_temperature": None}, None),
    ],
)
def test_side(left: dict[str, Any], text: str | None) -> None:
    """A side's changes are said in words, without vital signs."""
    new = replace(BED, left=replace(BED.left, **left))
    assert describe_changes(BED, new) == ([text] if text else [])


def test_bed() -> None:
    """Several changes are listed, those of the bed last."""
    new = replace(
        BED,
        right=SideState(power=True),
        water_low=True,
        error=1,
        wifi_on=False,
        daily_hygiene_start=time(9, 5),
    )
    assert describe_changes(BED, new) == [
        "right power on",
        "water low on",
        "error water low",
        "wifi off",
        "daily hygiene start 09:05",
    ]


def test_unit() -> None:
    """Each temperature has the unit that it was in."""
    celsius = replace(
        BED,
        unit=TemperatureUnit.CELSIUS,
        left=replace(BED.left, target_temperature=19),
    )
    assert describe_changes(BED, celsius) == [
        "left target temperature 66 °F → 19 °C",
        "unit fahrenheit → celsius",
    ]


def test_boost_ends() -> None:
    """No boost is a value too, unlike others that are not known."""
    boosting = replace(BED, left=replace(BED.left, boost_remaining=5))
    assert describe_changes(boosting, BED) == ["left boost remaining 5 → off"]
