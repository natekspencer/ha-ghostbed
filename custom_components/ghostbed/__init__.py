"""The GhostBed integration."""

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr

from .coordinator import (
    GhostBedConfigEntry,
    GhostBedCoordinator,
    async_forget_bluetooth_troubles,
    async_forget_stays,
)
from .entity import bed_device_fields

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]


async def async_setup_entry(hass: HomeAssistant, entry: GhostBedConfigEntry) -> bool:
    """Set up a bed from a config entry."""
    coordinator = GhostBedCoordinator(hass, entry)
    await coordinator.async_load_stays()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    # The sides are devices within this one, so it has to be there first.
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **bed_device_fields(coordinator)
    )
    coordinator.device_id = device.id
    coordinator.async_start()

    async def _stop(_: Event) -> None:
        await coordinator.async_shutdown()

    # Not async_listen_once, whose removal on unload fails once it has fired.
    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _stop))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if coordinator.sleep:
        # Not waited for, as the bed works without it.
        entry.async_create_background_task(
            hass, coordinator.sleep.async_refresh(), f"{entry.title} sleep"
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GhostBedConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        # Home Assistant also does this, but only waits a while for it. If the account's
        # token is being renewed, the next setup needs the new one.
        await entry.runtime_data.async_shutdown()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: GhostBedConfigEntry) -> None:
    """Clean up after a removed config entry."""
    async_forget_bluetooth_troubles(hass, entry.entry_id)
    await async_forget_stays(hass, entry.entry_id)
