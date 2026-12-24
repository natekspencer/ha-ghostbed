"""Diagnostics for the GhostBed integration."""

import re
from dataclasses import asdict
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .coordinator import GhostBedConfigEntry, async_get_problems

# Vital signs are health data. Only whether there is a reading matters here.
_REDACT_STATE = {"heart_rate", "breathing_rate"}
# The advertisement and raw data repeat the rest, including the name. What the
# manufacturer data means is not known, but it is as long as an address.
_REDACT_SERVICE_INFO = {
    "address",
    "advertisement",
    "device",
    "manufacturer_data",
    "raw",
    "source",
}
# Names end with a part of the address. The start says what model it is.
_NAME = re.compile(r"(GB_B\d+_)\w+", re.IGNORECASE)
_MAC = re.compile(r"(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}", re.IGNORECASE)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GhostBedConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry, which may have failed to load."""
    diagnostics: dict[str, Any] = {
        "recent_problems": [
            {
                "time": problem.time.isoformat(),
                "connection": problem.connection,
                "problem": _redact(entry, problem.problem),
            }
            for problem in async_get_problems(hass, entry.entry_id)
        ]
    }
    if entry.state is not ConfigEntryState.LOADED:
        return diagnostics
    coordinator = entry.runtime_data
    service_info: dict[str, Any] | None = None
    if last_seen := bluetooth.async_last_service_info(hass, coordinator.address):
        service_info = async_redact_data(last_seen.as_dict(), _REDACT_SERVICE_INFO)
        service_info["name"] = _NAME.sub(rf"\1{REDACTED}", last_seen.name)
    return diagnostics | {
        "connection": coordinator.connection,
        "connections": coordinator.connections,
        "paused_until": {
            connection: until.isoformat()
            for connection, until in coordinator.paused_until.items()
        },
        "connected": coordinator.last_update_success,
        "service_info": service_info,
        "state": async_redact_data(asdict(coordinator.data), _REDACT_STATE),
    }


def _redact(entry: GhostBedConfigEntry, text: str) -> str:
    """Return a problem without what identifies the bed or account."""
    for value in entry.data.values():
        if value and isinstance(value, str):
            text = text.replace(value, REDACTED)
    return _MAC.sub(REDACTED, text)
