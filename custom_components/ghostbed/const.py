"""Constants for the GhostBed integration."""

from enum import StrEnum

DOMAIN = "ghostbed"

CONF_CONNECTION = "connection"
"""The option for how to connect, a ConnectionPreference."""

CONF_LOCAL_NAME = "local_name"
"""The bed's Bluetooth name, which shows what model it is."""

CONF_REFRESH_TOKEN = "refresh_token"
"""Signs in to the account. Only entries that can use Wi-Fi have it."""


class ConnectionType(StrEnum):
    """A way to reach a bed."""

    BLUETOOTH = "bluetooth"
    WIFI = "wifi"


class ConnectionPreference(StrEnum):
    """Which connections to use for a bed that can use both."""

    PREFER_BLUETOOTH = "prefer_bluetooth"
    PREFER_WIFI = "prefer_wifi"
    BLUETOOTH_ONLY = "bluetooth_only"
    WIFI_ONLY = "wifi_only"

    @property
    def order(self) -> tuple[ConnectionType, ...]:
        """Return the connections to use, best first."""
        return _ORDER[self]


_ORDER = {
    ConnectionPreference.PREFER_BLUETOOTH: (
        ConnectionType.BLUETOOTH,
        ConnectionType.WIFI,
    ),
    ConnectionPreference.PREFER_WIFI: (
        ConnectionType.WIFI,
        ConnectionType.BLUETOOTH,
    ),
    ConnectionPreference.BLUETOOTH_ONLY: (ConnectionType.BLUETOOTH,),
    ConnectionPreference.WIFI_ONLY: (ConnectionType.WIFI,),
}
