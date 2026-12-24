"""Test helpers from Home Assistant's test package, whichever is installed.

From Home Assistant 2026.11 the package is pytest-homeassistant. Earlier
versions use pytest-homeassistant-custom-component.
"""

try:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )
    from pytest_homeassistant_custom_component.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator
except ImportError:
    from pytest_homeassistant.common import (  # type: ignore[import-not-found,no-redef,unused-ignore]
        MockConfigEntry,
        async_fire_time_changed,
    )
    from pytest_homeassistant.components.diagnostics import (  # type: ignore[import-not-found,no-redef,unused-ignore]
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant.typing import (  # type: ignore[import-not-found,no-redef,unused-ignore]
        ClientSessionGenerator,
    )

__all__ = [
    "ClientSessionGenerator",
    "MockConfigEntry",
    "async_fire_time_changed",
    "get_diagnostics_for_config_entry",
]
