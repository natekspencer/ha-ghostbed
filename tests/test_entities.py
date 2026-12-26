"""Test the entities against the simulated bed."""

from dataclasses import replace
from datetime import time
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.ghostbed.pyghostbed import (
    ErrorCode,
    Mode,
    Schedule,
    TemperatureUnit,
)
from tests.common import (
    ClientSessionGenerator,
    MockConfigEntry,
    async_fire_time_changed,
    get_diagnostics_for_config_entry,
)
from tests.pyghostbed.simulator import SimulatedBed

from .conftest import advertise

LEFT = "climate.bed_left_side"
RIGHT = "climate.bed_right_side"


@pytest.fixture(autouse=True)
def _units(hass: HomeAssistant) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM


def _get(hass: HomeAssistant, entity_id: str) -> State:
    state = hass.states.get(entity_id)
    assert state, f"{entity_id} is not one of {hass.states.async_entity_ids()}"
    return state


async def _call(
    hass: HomeAssistant, action: str, entity_id: str | list[str], **data: Any
) -> None:
    domain, service = action.split(".")
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()


async def _report(hass: HomeAssistant, bed: SimulatedBed) -> None:
    bed.report()
    await hass.async_block_till_done()


async def test_climate(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Each side can be turned on and set."""
    state = _get(hass, LEFT)
    assert state.state == "off"
    assert state.attributes["hvac_action"] == "off"
    assert state.attributes["min_temp"] == 61
    assert state.attributes["max_temp"] == 104

    await _call(hass, "climate.turn_on", LEFT)
    await _call(hass, "climate.set_temperature", LEFT, temperature=66)
    state = _get(hass, LEFT)
    assert state.state == "heat_cool"
    assert state.attributes["temperature"] == 66
    assert state.attributes["current_temperature"] == 75
    assert state.attributes["hvac_action"] == "cooling"
    assert _get(hass, RIGHT).state == "off"

    bed.advance(30)
    await hass.async_block_till_done()
    assert _get(hass, LEFT).attributes["hvac_action"] == "idle"

    await _call(
        hass, "climate.set_temperature", RIGHT, temperature=90, hvac_mode="heat_cool"
    )
    assert _get(hass, RIGHT).attributes["hvac_action"] == "heating"
    await _call(hass, "climate.turn_off", RIGHT)
    assert not bed.right.power
    assert bed.left.power

    with pytest.raises(ServiceValidationError):
        await _call(hass, "climate.set_temperature", LEFT, temperature=110)


async def test_boost(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Boost is a preset, and a scene can set it on both sides at once."""
    await _call(hass, "climate.set_preset_mode", [LEFT, RIGHT], preset_mode="boost")
    assert bed.left.boost_remaining == bed.right.boost_remaining == 60
    await _call(hass, "climate.set_preset_mode", LEFT, preset_mode="none")
    assert _get(hass, LEFT).attributes["preset_mode"] == "none"
    assert _get(hass, RIGHT).attributes["preset_mode"] == "boost"


@pytest.mark.parametrize(
    ("unit", "sent", "expected"),
    [(TemperatureUnit.FAHRENHEIT, 20, 68), (TemperatureUnit.CELSIUS, 20, 20)],
)
async def test_celsius_user(
    hass: HomeAssistant,
    bed: SimulatedBed,
    entry: MockConfigEntry,
    unit: TemperatureUnit,
    sent: int,
    expected: int,
) -> None:
    """Temperatures are converted to the unit the bed uses."""
    hass.config.units = METRIC_SYSTEM
    bed.unit = unit
    advertise(hass, bed)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, "climate.set_temperature", LEFT, temperature=sent)
    assert bed.left.target_temperature == expected
    assert _get(hass, LEFT).attributes["temperature"] == sent
    ambient = _get(hass, "sensor.bed_ambient_temperature")
    assert float(ambient.state) == pytest.approx(21, abs=0.2)


async def test_sensors(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Sensors follow the bed."""
    assert _get(hass, "sensor.bed_left_side_heart_rate").state == STATE_UNKNOWN
    assert _get(hass, "sensor.bed_error").state == "none"
    assert _get(hass, "binary_sensor.bed_water_level").state == "off"
    assert _get(hass, "sensor.bed_ambient_temperature").state == "70"

    bed.left.heart_rate = 58
    bed.right.breathing_rate = 14
    bed.error = ErrorCode.WATER_LOW
    await _report(hass, bed)
    assert _get(hass, "sensor.bed_left_side_heart_rate").state == "58"
    assert _get(hass, "sensor.bed_right_side_breathing_rate").state == "14"
    assert _get(hass, "sensor.bed_error").state == "water_low"
    assert _get(hass, "binary_sensor.bed_water_level").state == "on"

    bed.error = 99
    await _report(hass, bed)
    assert _get(hass, "sensor.bed_error").state == STATE_UNKNOWN


async def test_water_near_the_limit(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Low water is reported at once, and until it has been fine for a while."""

    async def check(expected: bool, minutes: int = 0) -> None:
        for _ in range(minutes):
            freezer.tick(60)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
        water = _get(hass, "binary_sensor.bed_water_level").state
        error = _get(hass, "sensor.bed_error").state
        assert (water, error) == (("on", "water_low") if expected else ("off", "none"))

    for _ in range(2):
        for error in (ErrorCode.WATER_LOW, ErrorCode.NONE):
            bed.error = error
            await _report(hass, bed)
            await check(True)
        await check(True, minutes=4)
    await check(False, minutes=2)

    # Time without a connection does not count.
    bed.error = ErrorCode.WATER_LOW
    await _report(hass, bed)
    bed.error = ErrorCode.NONE
    await _report(hass, bed)
    await check(True, minutes=4)
    advertise(hass, bed)
    bed.drop_connection()
    await hass.async_block_till_done(wait_background_tasks=True)
    await check(True, minutes=4)
    await check(False, minutes=2)


async def test_timer(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """The timer can be set and counts down."""
    await _call(hass, "number.set_value", "number.bed_right_side_timer", value=90)
    bed.advance(30)
    await hass.async_block_till_done()
    assert _get(hass, "number.bed_right_side_timer").state == "60"
    assert _get(hass, "number.bed_left_side_timer").state == "0"
    await _call(hass, "number.set_value", "number.bed_right_side_timer", value=0)
    assert bed.right.timer_remaining == 0


async def test_climate_response(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Each side's climate response can be set."""
    entity_id = "select.bed_left_side_climate_response"
    await _call(hass, "select.select_option", entity_id, option="responsive")
    assert _get(hass, entity_id).state == "responsive"
    assert (bed.left.climate_response, bed.right.climate_response) == (2, 0)

    bed.left.climate_response = 9
    await _report(hass, bed)
    assert _get(hass, entity_id).state == STATE_UNKNOWN


async def test_switches(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """Sounds and daily hygiene can be changed."""
    await _call(hass, "switch.turn_off", "switch.bed_sounds")
    assert bed.muted
    await _call(hass, "switch.turn_on", "switch.bed_sounds")
    assert _get(hass, "switch.bed_sounds").state == "on"

    await _call(hass, "time.set_value", "time.bed_daily_hygiene_start", time="13:30:00")
    await _call(hass, "switch.turn_on", "switch.bed_daily_hygiene")
    assert bed.daily_hygiene == bytes((1, 13, 30))
    assert _get(hass, "switch.bed_daily_hygiene").state == "on"
    assert _get(hass, "time.bed_daily_hygiene_start").state == "13:30:00"


async def test_schedule(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """A schedule can be turned on and off without changing the rest of it."""
    entity_id = "switch.bed_left_side_schedule"
    assert _get(hass, entity_id).state == STATE_UNAVAILABLE
    schedule = Schedule(
        enabled=False,
        start=time(22, 15),
        end=time(6, 45),
        days=frozenset({0, 1, 2}),
        staged=True,
        bedtime_temperature=66,
        mid_sleep_temperature=68,
        before_waking_temperature=74,
    )
    bed.left.schedule = schedule.to_payload()
    await _report(hass, bed)
    assert _get(hass, entity_id).state == "off"
    for action, enabled in (("turn_on", True), ("turn_off", False)):
        await _call(hass, f"switch.{action}", entity_id)
        assert bed.left.schedule
        stored = Schedule.from_payload(bed.left.schedule)
        assert stored == replace(schedule, enabled=enabled)


async def test_disabled_by_default(
    hass: HomeAssistant,
    bed: SimulatedBed,
    setup: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The hygiene cycle, which heats the whole bed, has to be enabled first."""
    entity_id = "switch.bed_hygiene_cycle"
    assert hass.states.get(entity_id) is None
    entity_registry.async_update_entity(entity_id, disabled_by=None)
    entity_registry.async_update_entity(
        "sensor.bed_left_side_boost_remaining", disabled_by=None
    )
    await hass.config_entries.async_reload(setup.entry_id)
    await hass.async_block_till_done()
    assert _get(hass, "sensor.bed_left_side_boost_remaining").state == "0"

    await _call(hass, "switch.turn_on", entity_id)
    assert bed.left.mode == bed.right.mode == Mode.HYGIENE
    assert _get(hass, entity_id).state == "on"
    await _call(hass, "switch.turn_off", entity_id)
    assert _get(hass, entity_id).state == "off"


async def test_command_fails(
    hass: HomeAssistant, bed: SimulatedBed, setup: MockConfigEntry
) -> None:
    """A failed command is reported to the user."""
    bed.fail_writes = True
    with pytest.raises(HomeAssistantError, match="Could not send the command"):
        await _call(hass, "climate.turn_on", LEFT)
    assert _get(hass, LEFT).state == "off"


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    bed: SimulatedBed,
    setup: MockConfigEntry,
) -> None:
    """Diagnostics leave out vital signs and the address."""
    bed.left.heart_rate = 58
    await _report(hass, bed)
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, setup)
    assert diagnostics["connected"] is True
    assert diagnostics["state"]["left"]["heart_rate"] == "**REDACTED**"
    assert diagnostics["state"]["left"]["target_temperature"] == 70
    assert bed.device.address not in str(diagnostics)
    assert diagnostics["service_info"]["name"] == "GB_B1_**REDACTED**"
    for key in ("manufacturer_data", "raw"):
        assert diagnostics["service_info"][key] in ("**REDACTED**", None)
