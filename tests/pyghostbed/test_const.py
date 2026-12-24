"""Test model detection."""

import pytest

from custom_components.ghostbed.pyghostbed import is_single_zone


@pytest.mark.parametrize(
    ("name", "single_zone"),
    [
        ("GB_B1", False),
        ("GB_B2_1234", False),
        ("GB_B3", True),
        ("gb_b4_1234", True),
        ("GB_B1_S", False),  # The model number comes first.
        ("GB_B31", False),
        ("GB-1234-S", True),
        ("GB_SMALL", True),
        ("GB-1234", False),
    ],
)
def test_is_single_zone(name: str, single_zone: bool) -> None:
    """Single-zone models are recognized as the official app does."""
    assert is_single_zone(name) is single_zone
