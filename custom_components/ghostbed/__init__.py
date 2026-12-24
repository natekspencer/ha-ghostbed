"""The GhostBed integration."""

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant

from .const import CONF_REFRESH_TOKEN
from .coordinator import (
    GhostBedBluetoothCoordinator,
    GhostBedCloudCoordinator,
    GhostBedConfigEntry,
    GhostBedCoordinator,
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
    coordinator: GhostBedCoordinator
    if CONF_REFRESH_TOKEN in entry.data:
        coordinator = GhostBedCloudCoordinator(hass, entry)
    else:
        coordinator = GhostBedBluetoothCoordinator(hass, entry)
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
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        # Home Assistant also does this, but only waits a while for it. If the account's
        # token is being renewed, the next setup needs the new one.
        await entry.runtime_data.async_shutdown()
    return unloaded
