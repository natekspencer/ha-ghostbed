"""Test that every entity has a name, and that no translation is left over."""

import json
from pathlib import Path
from typing import Any

import pytest
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.ghostbed.const import CONF_LOCAL_NAME, CONF_REFRESH_TOKEN
from tests.common import MockConfigEntry
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise

FOLDER = Path(__file__).parent.parent / "custom_components" / "ghostbed"


def _load(path: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FOLDER / path).read_text())
    return data


@pytest.fixture
async def used(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> set[tuple[str, str]]:
    """Return the translation keys used by both kinds of bed."""
    keys: set[tuple[str, str]] = set()
    for name in ("GB_B1", "GB_B3"):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_LOCAL_NAME: name,
                CONF_DEVICE_ID: "device000001",
                CONF_REFRESH_TOKEN: "token",
            },
        )
        advertise(hass, bed)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for entity in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        ):
            assert entity.translation_key
            keys.add((entity.domain, entity.translation_key))
            entity_registry.async_remove(entity.entity_id)
        await hass.config_entries.async_unload(entry.entry_id)
    return keys


async def test_names_and_icons(used: set[tuple[str, str]]) -> None:
    """Translations match the entities, and icons belong to one of them."""
    entities = _load("translations/en.json")["entity"]
    named = {(domain, key) for domain, keys in entities.items() for key in keys}
    assert named == used
    icons = _load("icons.json")["entity"]
    assert {(domain, key) for domain, keys in icons.items() for key in keys} <= used
