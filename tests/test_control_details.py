"""Heating control details: the PI's memory, safety rules, window detection."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.thermomancer.controller import PIController

from .test_airco_ha import AIRCO, _airco
from .test_control import CLIMATE, _set_target
from .test_room import setup, tick


async def _restart(hass: HomeAssistant, entry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_pi_remembers_what_the_room_needs(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    await _set_target(hass, 20.5)  # just above the room's 20 °C
    await tick(hass, freezer, 60)
    integral = entry.runtime_data.rooms[room_id].pi_integral
    assert integral > 0
    await _restart(hass, entry)
    home.register()
    assert entry.runtime_data.rooms[room_id].pi_integral == integral


async def test_no_wind_up_behind_an_open_window(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    before = room.pi_integral
    hass.states.async_set("binary_sensor.window", "on")
    await tick(hass, freezer, 30)
    assert home.valve() == 0
    assert room.pi_integral == before
    # Closed again: heating resumes right away, not at the next 5-minute plan.
    hass.states.async_set("binary_sensor.window", "off")
    await tick(hass, freezer)
    assert home.valve() > 0
    assert hass.states.get(CLIMATE).attributes["safety_rule"] is None


def _shortfall_after(pi: PIController, hours: float) -> float:
    """A room that needs 30 % to hold 21 °C (0.3 °C per % short, 1.5 h time constant)."""
    t_room = 20.5
    for _ in range(int(hours * 12)):
        valve = pi.update(21.0, t_room, 0.0, 5)
        t_room += (21.0 + 0.3 * (valve - 30.0) - t_room) / 1.5 * (5 / 60)
    return 21.0 - t_room


def test_the_pi_closes_a_lasting_gap_within_hours() -> None:
    assert _shortfall_after(PIController(), 6) < 0.1
    # Twice as fast as before 0.9, which still sat 0.3 °C short after four hours.
    assert _shortfall_after(PIController(), 4) < 0.6 * _shortfall_after(PIController(ki=8.0), 4)
    assert _shortfall_after(PIController(), 12) > -0.1  # and no overshoot


async def test_window_detection_pauses_while_the_airco_runs(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, **AIRCO)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer, 3)
    _airco(hass, "cool", "40", "600")
    for t in ("19.8", "19.6", "19.4", "19.2", "19.0", "18.8"):
        hass.states.async_set("sensor.room_temp", t)
        await tick(hass, freezer)
    assert not room.readings.window_detected
    assert not room.readings.window_open


async def test_a_target_out_of_reach_is_reported(hass: HomeAssistant, freezer) -> None:
    """Three hours with the valve fully open and the room still short: a Repairs issue."""
    from homeassistant.helpers import issue_registry as ir

    # A fixed morning, so no schedule change falls in the three hours.
    freezer.move_to("2026-12-14 08:00:00+01:00")
    _, room_id, home = await setup(hass, learn_only=False)
    await _set_target(hass, 24.0)
    issue_id = f"target_out_of_reach_{room_id}"
    for minute in range(185):
        hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
        await tick(hass, freezer)
        if minute == 170:
            assert ir.async_get(hass).async_get_issue("thermomancer", issue_id) is None
    assert home.valve() == 100
    issue = ir.async_get(hass).async_get_issue("thermomancer", issue_id)
    assert issue is not None
    assert issue.translation_placeholders["target"] == "24"
    assert f"thermomancer_{room_id}_reach" in hass.data["persistent_notification"]
    # The room gets there: the issue clears.
    hass.states.async_set("sensor.room_temp", "23.9")
    await tick(hass, freezer)
    assert ir.async_get(hass).async_get_issue("thermomancer", issue_id) is None


async def test_the_out_of_reach_warning_can_be_switched_off(hass: HomeAssistant, freezer) -> None:
    """Off for a room: no issue or notification, and it heats just the same."""
    from homeassistant.components import persistent_notification
    from homeassistant.helpers import issue_registry as ir

    freezer.move_to("2026-12-14 08:00:00+01:00")
    entry, room_id, home = await setup(hass, learn_only=False, warn_unreachable=False)
    await _set_target(hass, 24.0)
    for _ in range(185):
        hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
        await tick(hass, freezer)
    assert home.valve() == 100
    room = entry.runtime_data.rooms[room_id]
    assert room._full_since is not None  # the condition itself was met
    issue_id = f"target_out_of_reach_{room_id}"
    notification = f"thermomancer_{room_id}_reach"
    assert ir.async_get(hass).async_get_issue("thermomancer", issue_id) is None
    assert notification not in hass.data["persistent_notification"]
    # One from before it was switched off goes away when the room reloads.
    persistent_notification.async_create(hass, "short", notification_id=notification)
    await _restart(hass, entry)
    assert notification not in hass.data["persistent_notification"]


def test_the_room_form_offers_the_out_of_reach_warning() -> None:
    """On for new rooms and rooms from before the option; a room's Off is kept."""
    from custom_components.thermomancer.config_flow import _room_schema

    def default(data: dict) -> bool:
        key = next(k for k in _room_schema(data).schema if k == "warn_unreachable")
        return key.default()

    assert default({}) is True
    assert default({"warn_unreachable": False}) is False


async def test_the_dead_band_is_a_setting(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False, valve_dead_band=18)
    room = entry.runtime_data.rooms[room_id]
    assert room.dead_band == 18.0
    assert room.valve_for(1) == 19
    assert room.valve_for(0) == 0
    assert room.valve_for(100) == 100


async def test_the_standard_dead_band(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    assert entry.runtime_data.rooms[room_id].dead_band == 12.0


async def test_the_radiator_is_shut_while_the_airco_cools(hass: HomeAssistant, freezer) -> None:
    """Also with the thermostat Off, when it would hold the room's lowest temperature."""
    entry, room_id, home = await setup(hass, learn_only=False, **AIRCO)
    room = entry.runtime_data.rooms[room_id]
    _airco(hass, "off", "0", "3")
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    assert home.valve() > 0
    before = room.pi_integral
    _airco(hass, "cool", "40", "600")
    await tick(hass, freezer, 30)
    assert home.valve() == 0
    assert hass.states.get(CLIMATE).attributes["safety_rule"] == "airco_cooling"
    assert room.pi_integral == before  # nothing builds up meanwhile
    await room.async_set_hvac(False)
    hass.states.async_set("sensor.room_temp", "16.5")
    await tick(hass, freezer, 6)
    assert home.valve() == 0
    # Frost protection still wins, and the radiator is back once the cooling stops.
    hass.states.async_set("sensor.room_temp", "6.0")
    await tick(hass, freezer)
    assert home.valve() == 100
    hass.states.async_set("sensor.room_temp", "16.5")
    _airco(hass, "off", "0", "3")
    await tick(hass, freezer)
    assert home.valve() > 0


async def test_a_heating_or_unknown_airco_does_not_stop_the_radiator(
    hass: HomeAssistant, freezer
) -> None:
    _, _, home = await setup(hass, learn_only=False, **AIRCO)
    await _set_target(hass, 22.0)
    _airco(hass, "heat", "40", "600")
    await tick(hass, freezer, 2)
    assert home.valve() > 0
    hass.states.async_set("climate.airco", "unavailable")
    await tick(hass, freezer, 2)
    assert home.valve() > 0
