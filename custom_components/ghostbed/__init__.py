"""The GhostBed integration."""

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant

from .coordinator import (
    GhostBedConfigEntry,
    GhostBedCoordinator,
    async_forget_bluetooth_troubles,
)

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
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.async_start()

    async def _stop(_: Event) -> None:
        await coordinator.async_shutdown()

    # Not async_listen_once, whose removal on unload fails once it has fired.
    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _stop))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GhostBedConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: GhostBedConfigEntry) -> None:
    """Clean up after a removed config entry."""
    async_forget_bluetooth_troubles(hass, entry.entry_id)
