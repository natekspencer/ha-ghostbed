"""Fixtures for the GhostBed tests."""

import time
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_get_advertisement_callback,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from custom_components.ghostbed.const import CONF_LOCAL_NAME, DOMAIN
from custom_components.ghostbed.pyghostbed.cloud import GhostBedCloud
from tests.common import MockConfigEntry
from tests.pyghostbed.simulator import (
    SimulatedBed,
    SimulatedConnection,
)

from .fake_cloud import FakeCloud


@pytest.fixture
def bed(
    enable_custom_integrations: None, enable_bluetooth: None
) -> Generator[SimulatedBed]:
    """Return a simulated bed, which any connection goes to.

    This also lets Home Assistant load the integration, with Bluetooth mocked.
    """
    bed = SimulatedBed()

    async def establish(
        _: object, device: BLEDevice, __: str, disconnected: Callable[[Any], None]
    ) -> SimulatedConnection:
        return await bed.connect(device, disconnected)

    client = "custom_components.ghostbed.pyghostbed.client"
    with (
        patch(f"{client}.establish_connection", establish),
        # The simulated bed only reports changes, and tests skip ahead in time.
        patch(f"{client}._SILENT_AFTER", None),
    ):
        yield bed


@pytest.fixture
def cloud(
    enable_custom_integrations: None, enable_bluetooth: None
) -> Generator[FakeCloud]:
    """Return a fake cloud, which every account uses."""
    cloud = FakeCloud()

    async def post(_: GhostBedCloud, *args: Any) -> tuple[int, str, Any]:
        return await cloud.post(*args)

    module = "custom_components.ghostbed.pyghostbed"
    with (
        patch(f"{module}.cloud.GhostBedCloud._post", post),
        patch(f"{module}.cloud_client.paho_subscriber", lambda: cloud.subscribe),
        patch(f"{module}.cloud_client._FIRST_REPORT_TIMEOUT", 0.05),
    ):
        yield cloud


@pytest.fixture
def entry(hass: HomeAssistant, bed: SimulatedBed) -> MockConfigEntry:
    """Return a config entry for the bed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bed",
        unique_id=bed.device.address,
        data={
            CONF_ADDRESS: bed.device.address,
            CONF_LOCAL_NAME: bed.device.name,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup(
    hass: HomeAssistant, bed: SimulatedBed, entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the integration with the bed in range."""
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def service_info(
    device: BLEDevice, service_uuids: list[str] | None = None
) -> BluetoothServiceInfoBleak:
    """Return what Home Assistant knows about a device it has seen."""
    name = device.name or ""
    uuids = service_uuids or []
    return BluetoothServiceInfoBleak(
        name=name,
        address=device.address,
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=uuids,
        source="local",
        device=device,
        advertisement=AdvertisementData(
            local_name=name,
            manufacturer_data={},
            service_data={},
            service_uuids=uuids,
            tx_power=None,
            rssi=-60,
            platform_data=(),
        ),
        connectable=True,
        time=time.monotonic(),
        tx_power=None,
    )


def advertise(
    hass: HomeAssistant, bed: SimulatedBed, service_uuids: list[str] | None = None
) -> None:
    """Let Home Assistant see the bed."""
    async_get_advertisement_callback(hass)(service_info(bed.device, service_uuids))
