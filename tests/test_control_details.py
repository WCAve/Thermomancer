"""Heating control details: the PI's memory, safety rules, forecasts, window detection."""

from __future__ import annotations

from unittest.mock import PropertyMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.thermomancer.controller import PIController, forecast_pi
from custom_components.thermomancer.model import fit_room
from custom_components.thermomancer.room import Room

from .test_airco_ha import AIRCO, _airco
from .test_control import CLIMATE, _set_target
from .test_model import simulate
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


def test_the_pi_forecast_follows_the_target() -> None:
    fit = fit_room(simulate(48, seed=3))
    path = forecast_pi(fit, PIController(), 18.0, 18.0, 5.0, 0.0, [21.0] * 36)
    assert len(path) == 36
    held = forecast_pi(fit, PIController(kp=0.0, ki=0.0), 18.0, 18.0, 5.0, 0.0, [21.0] * 36)
    assert path[-1] > held[-1] + 1.0  # heating towards 21 °C, not holding the valve


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_forecast_sensors_follow_heating_control(hass: HomeAssistant, freezer) -> None:
    # A fixed time of day, away from the nightly relearn (which replaces the model).
    freezer.move_to("2026-12-14 08:00:00+01:00")
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    # Let the startup learning finish first, or it can replace this model mid-test.
    await hass.async_block_till_done(wait_background_tasks=True)
    room.model = fit_room(simulate(48, seed=3))
    await _set_target(hass, 24.0)
    with patch.object(Room, "shadow_passed", new_callable=PropertyMock, return_value=False):
        await tick(hass, freezer, 11)
    assert room.forecast_3h is not None
    assert room.forecast_3h > 21.0  # heating towards 24 °C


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


async def test_the_dead_band_can_be_set_by_hand(hass: HomeAssistant) -> None:
    """The room's setting goes before the measured dead band; without it, nothing changes."""
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    assert (room.dead_band, room.model_dead_band) == (12.0, 0.0)
    room.opening_found, room.valve_dead_band = True, 20.0
    assert (room.dead_band, room.model_dead_band) == (20.0, 20.0)


async def test_a_set_dead_band_goes_before_the_measured_one(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False, valve_dead_band=18)
    room = entry.runtime_data.rooms[room_id]
    assert (room.dead_band, room.model_dead_band) == (18.0, 18.0)
    room.opening_found, room.valve_dead_band = True, 20.0
    assert (room.dead_band, room.model_dead_band) == (18.0, 18.0)
    assert room.valve_for(1) == 19
    assert room.valve_for(0) == 0
    assert room.valve_for(100) == 100


def test_the_room_form_offers_the_out_of_reach_warning() -> None:
    """On for new rooms and rooms from before the option; a room's Off is kept."""
    from custom_components.thermomancer.config_flow import _room_schema

    def default(data: dict) -> bool:
        key = next(k for k in _room_schema(data).schema if k == "warn_unreachable")
        return key.default()

    assert default({}) is True
    assert default({"warn_unreachable": False}) is False


async def test_the_correction_waits_for_a_steady_target(hass: HomeAssistant, freezer) -> None:
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    now = dt_util.now()
    for k in range(24):
        room.shadow.errors.append((now.timestamp() - 300 * k, 12, 21.0, 20.8, 21.0))
    assert room._correction(now) is None  # the target was only just seen
    later = now + timedelta(hours=2, minutes=1)
    for k in range(24):
        room.shadow.errors.append((later.timestamp() - 300 * k, 12, 21.0, 20.8, 21.0))
    if room.target_at(later) == room.target_at(now):
        assert room._correction(later) == pytest.approx(-0.2)
