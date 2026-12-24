"""Coordinator for last night's sleep reports."""

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, override

from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .pyghostbed import GhostBedAuthError, GhostBedError, Side
from .pyghostbed.cloud import GhostBedCloud
from .pyghostbed.sleep import SleepReport

if TYPE_CHECKING:
    from .coordinator import GhostBedConfigEntry

_LOGGER = logging.getLogger(__name__)

_INTERVAL = timedelta(minutes=30)
_NOON = 12

type SleepReports = dict[Side, SleepReport | None]


class GhostBedSleepCoordinator(DataUpdateCoordinator[SleepReports]):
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

    @override
    async def _async_update_data(self) -> SleepReports:
        try:
            return {side: await self._async_last_night(side) for side in self._sides}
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
