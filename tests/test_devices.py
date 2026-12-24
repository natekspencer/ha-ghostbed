"""Test that each side is a device within the bed."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.ghostbed.const import CONF_LOCAL_NAME, DOMAIN
from tests.common import MockConfigEntry
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise


def _sides(registry: dr.DeviceRegistry, bed_id: str) -> dict[str | None, str]:
    children = dr.async_entries_for_parent_device(registry, bed_id)
    return {child.name: child.id for child in children}


async def test_sides(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The entities of a side are on its device, and the rest on the bed."""
    connection = (dr.CONNECTION_BLUETOOTH, bed.device.address)
    [device] = [
        device
        for device in dr.async_entries_for_config_entry(device_registry, setup.entry_id)
        if connection in device.connections
    ]
    sides = _sides(device_registry, device.id)
    assert list(sides) == ["Left side", "Right side"]
    for entity_id, device_id in (
        ("climate.bed_left_side", sides["Left side"]),
        ("sensor.bed_left_side_heart_rate", sides["Left side"]),
        ("number.bed_right_side_timer", sides["Right side"]),
        ("binary_sensor.bed_water_level", device.id),
    ):
        entity = entity_registry.async_get(entity_id)
        assert entity and entity.device_id == device_id


async def test_upgrade(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Entities from before keep their IDs, and are still reached through the bed."""
    address = bed.device.address
    area = area_registry.async_create("Bedroom")
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_BLUETOOTH, address)},
    )
    device_registry.async_update_device(device.id, area_id=area.id)
    for domain, name in (("sensor", "heart_rate"), ("climate", "climate")):
        entity_registry.async_get_or_create(
            domain,
            DOMAIN,
            f"{address}_left_{name}",
            suggested_object_id=f"old_{name}",
            config_entry=entry,
            device_id=device.id,
        )
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for entity_id in ("sensor.old_heart_rate", "climate.old_climate"):
        entity = entity_registry.async_get(entity_id)
        assert entity
        assert entity.device_id == _sides(device_registry, device.id)["Left side"]
    assert not hass.states.get("sensor.bed_left_side_heart_rate")

    assert not bed.left.power
    for target in ({"device_id": device.id}, {"area_id": area.id}):
        bed.left.power = bed.right.power = False
        bed.report()
        await hass.services.async_call("climate", "turn_on", target, blocking=True)
        assert bed.left.power and bed.right.power


async def test_single_zone(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A bed with one zone is one device."""
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_LOCAL_NAME: "GB_B3"}
    )
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [device] = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert not _sides(device_registry, device.id)
    assert hass.states.get("climate.bed_climate")
