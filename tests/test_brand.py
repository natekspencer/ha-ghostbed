"""Test that Home Assistant serves the integration's own brand images."""

from pathlib import Path

import pytest
from homeassistant.components.brands.const import ALLOWED_IMAGES
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

BRAND = Path(__file__).parent.parent / "custom_components" / "ghostbed" / "brand"


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_brand_images(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Every image is served, and dark ones never fall back to light ones."""
    assert await async_setup_component(hass, "brands", {})
    client = await hass_client()
    for image in ALLOWED_IMAGES:
        response = await client.get(f"/api/brands/integration/ghostbed/{image}")
        assert response.status == 200
        # The dark icon is the same as the light one.
        name = image.replace("dark_icon", "icon")
        assert await response.read() == (BRAND / name).read_bytes()
