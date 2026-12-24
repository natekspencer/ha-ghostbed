"""Coordinator for last night's sleep reports, and the sleep window."""

import logging
from dataclasses import dataclass, replace
from datetime import time, timedelta
from typing import TYPE_CHECKING, override

from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .pyghostbed import GhostBedAuthError, GhostBedError, Side
from .pyghostbed.cloud import GhostBedCloud
from .pyghostbed.sleep import SleepReport, SleepWindow

if TYPE_CHECKING:
    from .coordinator import GhostBedConfigEntry

_LOGGER = logging.getLogger(__name__)

_INTERVAL = timedelta(minutes=30)
_NOON = 12


@dataclass(frozen=True, slots=True)
class SleepData:
    """What the cloud has about each side."""

    reports: dict[Side, SleepReport | None]
    windows: dict[Side, SleepWindow]


class GhostBedSleepCoordinator(DataUpdateCoordinator[SleepData]):
    """Get last night's sleep reports, which only the cloud has."""

    config_entry: GhostBedConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GhostBedConfigEntry,
        cloud: GhostBedCloud,
        sides: tuple[Side, ...],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{entry.title} sleep",
            update_interval=_INTERVAL,
        )
        self._cloud = cloud
        self._sides = sides

    async def async_set_window(
        self, side: Side, *, start: time | None = None, end: time | None = None
    ) -> None:
        """Change when a side's sleep window starts or ends."""
        bed_id = self.config_entry.data[CONF_DEVICE_ID]
        # Both sides are sent, and the app may have changed them since.
        windows = await self._cloud.sleep_windows(bed_id)
        old = windows[side]
        windows[side] = SleepWindow(start or old.start, end or old.end)
        await self._cloud.set_sleep_windows(bed_id, windows)
        self.async_set_updated_data(replace(self.data, windows=windows))
        # The cloud makes new reports for it.
        await self.async_request_refresh()

    @override
    async def _async_update_data(self) -> SleepData:
        try:
            return SleepData(
                {side: await self._async_last_night(side) for side in self._sides},
                await self._cloud.sleep_windows(self.config_entry.data[CONF_DEVICE_ID]),
            )
        except GhostBedAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="signed_out"
            ) from err
        except GhostBedError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="no_sleep_reports",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_last_night(self, side: Side) -> SleepReport | None:
        """Return the report of the last night that has ended."""
        now = dt_util.now()
        bed_id = self.config_entry.data[CONF_DEVICE_ID]
        # A night has the date of its evening.
        night = now.date() - timedelta(days=1)
        report = await self._cloud.sleep_report(bed_id, side, night)
        ended = report and (
            report.window_end is None or report.window_end <= now.replace(tzinfo=None)
        )
        if not ended and now.hour < _NOON:
            # It is still going on, or not ready, so keep the one before it.
            night -= timedelta(days=1)
            report = await self._cloud.sleep_report(bed_id, side, night)
        return report
