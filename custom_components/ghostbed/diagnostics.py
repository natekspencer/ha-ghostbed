"""Diagnostics for the GhostBed integration."""

from dataclasses import asdict
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import GhostBedCloudCoordinator, GhostBedConfigEntry

# Vital signs are health data. Only whether there is a reading matters here.
_REDACT_STATE = {"heart_rate", "breathing_rate"}
_REDACT_SERVICE_INFO = {"address", "device", "source"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GhostBedConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    service_info = bluetooth.async_last_service_info(hass, coordinator.address)
    return {
        "connection": (
            "wifi" if isinstance(coordinator, GhostBedCloudCoordinator) else "bluetooth"
        ),
        "connected": coordinator.last_update_success,
        "service_info": async_redact_data(
            service_info.as_dict() if service_info else None, _REDACT_SERVICE_INFO
        ),
        "state": async_redact_data(asdict(coordinator.data), _REDACT_STATE),
    }
