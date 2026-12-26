"""Coordinator for last night's sleep reports, and the sleep window."""

import logging
from dataclasses import dataclass, replace
from datetime import date, time, timedelta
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
# How long to keep the report before it if a night seems to be without sleep, as its
# report may not be ready. For a window that ended at 18:30, it came after midnight.
_TIME_TO_REPORT = timedelta(hours=8)
# One can be yet to start, one going on and one be late, so look at the one before too.
_NIGHTS = 4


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
        """Return the report of the last night that has ended, if anybody slept.

        What a night is depends on the side's window, which can also be in the day.
        """
        now = dt_util.now()
        bed_id = self.config_entry.data[CONF_DEVICE_ID]
        for days in range(_NIGHTS):
            night = now.date() - timedelta(days=days)
            report = await self._cloud.sleep_report(bed_id, side, night)
            if report is None or report.window_end is None:
                self._log(side, night, "there is no report")
                continue
            since_end = now.replace(tzinfo=None) - report.window_end
            if since_end < timedelta():
                # It is still going on, or yet to start.
                self._log(side, night, f"its window ends at {report.window_end:%H:%M}")
                continue
            if report.time_asleep:
                self._log(side, night, "this report is shown")
                return report
            if since_end >= _TIME_TO_REPORT:
                self._log(side, night, "nobody slept, so nothing is shown")
                return None
            self._log(side, night, "there is no sleep yet, so the night before counts")
        return None

    def _log(self, side: Side, night: date, text: str) -> None:
        """Log what was found about a night, without how anybody slept."""
        _LOGGER.debug("%s, %s side, %s: %s", self.name, side.name.lower(), night, text)
