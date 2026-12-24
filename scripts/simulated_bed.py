"""Run Home Assistant with a simulated bed in range and no real Bluetooth.

This takes the same arguments as Home Assistant itself.
"""

import asyncio
import logging
import random
import sys
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bluetooth_adapters import AdapterDetails, BluetoothAdapters
from homeassistant import bootstrap
from homeassistant.__main__ import main
from homeassistant.core import HomeAssistant

from tests.pyghostbed.simulator import (
    SimulatedBed,
    SimulatedConnection,
)

_LOGGER = logging.getLogger("custom_components.ghostbed.simulated_bed")
_ADVERTISE_SECONDS = 5
_MINUTE = 60 // _ADVERTISE_SECONDS


class NoAdapters(BluetoothAdapters):
    """A computer without Bluetooth, so that nothing real is found."""

    @property
    def adapters(self) -> dict[str, AdapterDetails]:
        """Return no adapters."""
        return {}

    @property
    def default_adapter(self) -> str:
        """Return the name of an adapter that does not exist."""
        return "none"


def _advertise(hass: HomeAssistant, bed: SimulatedBed) -> None:
    """Let Home Assistant see the bed."""
    from homeassistant.components.bluetooth import (
        BluetoothServiceInfoBleak,
        async_get_advertisement_callback,
    )

    name = bed.device.name or ""
    async_get_advertisement_callback(hass)(
        BluetoothServiceInfoBleak(
            name=name,
            address=bed.device.address,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=[],
            source="simulated",
            device=bed.device,
            advertisement=AdvertisementData(
                local_name=name,
                manufacturer_data={},
                service_data={},
                service_uuids=[],
                tx_power=None,
                rssi=-60,
                platform_data=(),
            ),
            connectable=True,
            time=time.monotonic(),
            tx_power=None,
        )
    )


async def _simulate(hass: HomeAssistant, bed: SimulatedBed) -> None:
    """Advertise the bed, and let time pass in it."""
    while "bluetooth" not in hass.config.components:
        await asyncio.sleep(0.1)
    _LOGGER.info("Simulating %s", bed.device)
    ticks = 0
    while True:
        _advertise(hass, bed)
        await asyncio.sleep(_ADVERTISE_SECONDS)
        ticks += 1
        if ticks % _MINUTE == 0:
            for side in (bed.left, bed.right):
                side.heart_rate = random.randint(52, 64)
                side.breathing_rate = random.randint(12, 16)
            bed.advance(1)
        # A real bed sends its full status every 1.5 seconds.
        bed.report()


def run() -> int:
    """Run Home Assistant with the bed."""
    bed = SimulatedBed()
    set_up = bootstrap.async_from_config_dict

    async def establish(
        _: object, device: BLEDevice, __: str, disconnected: Callable[[Any], None]
    ) -> SimulatedConnection:
        return await bed.connect(device, disconnected)

    async def set_up_with_bed(
        config: dict[str, Any], hass: HomeAssistant
    ) -> HomeAssistant | None:
        hass.async_create_background_task(_simulate(hass, bed), "simulated bed")
        return await set_up(config, hass)

    with (
        patch(
            "custom_components.ghostbed.pyghostbed.client.establish_connection",
            establish,
        ),
        patch("homeassistant.components.bluetooth.get_adapters", NoAdapters),
        patch.object(bootstrap, "async_from_config_dict", set_up_with_bed),
    ):
        return main()


if __name__ == "__main__":
    sys.exit(run())
