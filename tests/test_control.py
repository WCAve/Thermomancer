"""Integration tests: the room thermostat and heating control."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.thermomancer.controller import SAFE_VALVE

from .test_room import ROOM_DATA, assert_frost, setup, tick

CLIMATE = "climate.woonkamer"


async def _heat(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "heat"}, blocking=True
    )
    await hass.async_block_till_done()


async def _set_target(hass: HomeAssistant, temperature: float) -> None:
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": CLIMATE, "temperature": temperature},
        blocking=True,
    )


async def test_thermostat_without_control(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["hvac_action"] == "off"
    assert state.attributes["blocked_reason"] == "learn_only"
    assert state.attributes["preset_mode"] in ("comfort", "eco")
    assert state.attributes["temperature"] in (21.0, 18.0)
    assert home.calls == []


async def test_modes_without_control_touch_nothing(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    await _heat(hass)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["blocked_reason"] == "learn_only"
    assert home.calls == []


async def test_control_starts_right_away(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0  # the frost backstop
    assert hass.states.get("number.valve_open").state == "100"
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is True
    assert state.attributes["blocked_reason"] is None
    assert home.valve() > 0


async def test_off_holds_the_minimum_and_heat_restores(hass: HomeAssistant, freezer) -> None:
    entry, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    state = hass.states.get(CLIMATE)
    assert state.attributes["hvac_action"] == "heating"
    assert home.valve() > 0
    assert float(hass.states.get("number.valve_close").state) == 100 - home.valve()

    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    await tick(hass, freezer, 6)  # the controller replans every 5 minutes
    state = hass.states.get(CLIMATE)
    assert state.state == "off"
    assert state.attributes["temperature"] == 17.0  # the room's "never colder than"
    assert state.attributes["control_active"] is True  # still holding the valve
    assert home.valve() == 0  # 20 °C in the room, 17 wanted
    assert hass.states.get("climate.trv").state == "heat"

    await _heat(hass)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["temperature"] == 22.0  # the manual hold is still running

    # Only unloading lets go, and then the radiator is in frost protection.
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert_frost(hass)


async def test_heat_after_off_follows_the_schedule(hass: HomeAssistant, freezer) -> None:
    """Off on Friday, Heat on Monday night: the schedule, not Friday's temperature."""
    await setup(hass, learn_only=False, use_schedule=True)
    await hass.services.async_call(
        "thermomancer",
        "set_schedule",
        {"entity_id": CLIMATE, "schedule": [{"time": "00:00", "preset": "eco"}]},
        blocking=True,
    )
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    await _heat(hass)
    state = hass.states.get(CLIMATE)
    assert state.attributes["temperature"] == 18.0
    assert state.attributes["preset_mode"] == "eco"


async def test_setting_a_temperature_while_off_heats(hass: HomeAssistant) -> None:
    await setup(hass, learn_only=False)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    await _set_target(hass, 20.5)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["temperature"] == 20.5


async def test_turn_off_never_reaches_the_trv(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await hass.services.async_call("climate", "turn_off", {"entity_id": CLIMATE}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("climate.trv").state == "heat"
    assert not any(c[2].get("hvac_mode") == "off" for c in home.calls)


async def test_safety_rules_win(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    hass.states.async_set("binary_sensor.window", "on")
    await tick(hass, freezer)
    assert home.valve() == 0
    assert hass.states.get(CLIMATE).attributes["safety_rule"] == "window_open"

    hass.states.async_set("binary_sensor.window", "off")
    hass.states.async_set("sensor.room_temp", "unavailable")
    await tick(hass, freezer)
    assert home.valve() == SAFE_VALVE
    assert hass.states.get(CLIMATE).attributes["safety_rule"] == "sensor_stale"


async def test_an_outside_change_is_put_right(hass: HomeAssistant, freezer) -> None:
    _, room_id, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    written = home.valve()
    hass.states.async_set("number.valve_open", "5")
    await tick(hass, freezer, 4)
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is True
    assert hass.states.get("number.valve_open").state == "100"
    assert home.valve() == written
    notes = hass.data["persistent_notification"]
    assert f"thermomancer_{room_id}_control" in notes


async def test_repeated_outside_changes_stop_control(hass: HomeAssistant, freezer) -> None:
    _, room_id, _ = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    for _ in range(3):
        hass.states.async_set("number.valve_open", "5")
        # A change counts once the TRV has had 3 minutes to report what was written.
        await tick(hass, freezer, 7)
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is False
    assert state.attributes["blocked_reason"] == "control_stopped"
    assert_frost(hass)
    assert (
        "3 times within an hour"
        in hass.data["persistent_notification"][f"thermomancer_{room_id}_control"]["message"]
    )

    await _heat(hass)  # pressing Heat (or Off) starts it again
    assert hass.states.get(CLIMATE).attributes["control_active"] is True


async def test_control_survives_reload(hass: HomeAssistant, freezer) -> None:
    entry, _, home = await setup(hass, learn_only=False)
    await _heat(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["control_active"] is True


async def test_set_schedule_service(hass: HomeAssistant) -> None:
    await setup(hass, use_schedule=True)
    await hass.services.async_call(
        "thermomancer",
        "set_schedule",
        {"entity_id": CLIMATE, "schedule": [{"time": "00:00", "preset": "away"}]},
        blocking=True,
    )
    state = hass.states.get(CLIMATE)
    assert state.attributes["preset_mode"] == "away"
    assert state.attributes["temperature"] == 17.0
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "thermomancer",
            "set_schedule",
            {"entity_id": CLIMATE, "schedule": [{"time": "07:00", "preset": "party"}]},
            blocking=True,
        )


async def test_override_and_preset(hass: HomeAssistant) -> None:
    await setup(hass, use_schedule=True)
    await _set_target(hass, 23.5)
    state = hass.states.get(CLIMATE)
    assert state.attributes["temperature"] == 23.5
    assert state.attributes["preset_mode"] is None
    assert state.attributes["override_until"] is not None
    await hass.services.async_call(
        "climate", "set_preset_mode", {"entity_id": CLIMATE, "preset_mode": "eco"}, blocking=True
    )
    assert hass.states.get(CLIMATE).attributes["temperature"] == 18.0


async def test_detected_window_closes_the_valve(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    assert home.valve() > 0
    for temp in ("19.8", "19.6", "19.4"):
        hass.states.async_set("sensor.room_temp", temp, force_update=True)
        await tick(hass, freezer)
    assert home.valve() == 0
    assert hass.states.get(CLIMATE).attributes["safety_rule"] == "window_open"
    for temp in ("19.5", "19.7"):
        hass.states.async_set("sensor.room_temp", temp, force_update=True)
        await tick(hass, freezer)
    assert hass.states.get(CLIMATE).attributes["safety_rule"] is None
    assert home.valve() > 0


async def test_window_detection_can_be_switched_off(hass: HomeAssistant, freezer) -> None:
    await setup(hass, learn_only=False, window_detection=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    for temp in ("20.0", "19.4"):
        hass.states.async_set("sensor.room_temp", temp, force_update=True)
        await tick(hass, freezer)
    assert hass.states.get(CLIMATE).attributes["safety_rule"] is None


async def test_heating_is_on_by_default(hass: HomeAssistant) -> None:
    """A room saved without the option is heated: Learn only is off by default."""
    data = {k: v for k, v in ROOM_DATA.items() if k != "learn_only"}
    with patch("tests.test_room.ROOM_DATA", data):
        await setup(hass)
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0  # the frost backstop
    assert hass.states.get("number.valve_open").state == "100"
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is True
    assert state.attributes["blocked_reason"] is None


async def test_a_new_target_acts_right_away(hass: HomeAssistant, freezer) -> None:
    """Lowering the target closes the valve now, not at the next 5-minute step."""
    _, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    assert home.valve() == 100
    await _set_target(hass, 17.0)
    await hass.async_block_till_done()
    assert home.valve() == 0
    await _set_target(hass, 24.0)
    await hass.async_block_till_done()
    assert home.valve() == 100


async def _controlling(hass: HomeAssistant, freezer):
    entry, room_id, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    return entry.runtime_data.rooms[room_id], home


async def test_the_closing_degree_drives_the_valve(hass: HomeAssistant, freezer) -> None:
    """TRV at 7 °C, opening at 100: the valve sits at 100 - closing, and that's what's recorded."""
    room, home = await _controlling(hass, freezer)
    trv = hass.states.get("climate.trv")
    assert trv.attributes["temperature"] == 7.0
    assert hass.states.get("number.valve_open").state == "100"
    closing = float(hass.states.get("number.valve_close").state)
    assert home.valve() == 100 - closing
    await tick(hass, freezer)  # readings are taken at the start of a tick
    assert room.readings.valve == home.valve()
    assert room.last_written == home.valve()


async def test_frost_backstop_respects_the_trvs_minimum(hass: HomeAssistant, freezer) -> None:
    room, _ = await _controlling(hass, freezer)
    trv = hass.states.get("climate.trv")
    hass.states.async_set("climate.trv", "heat", {**trv.attributes, "min_temp": 8})
    assert room._hold_setpoint() == 8
    hass.states.async_set("climate.trv", "heat", {**trv.attributes, "min_temp": 5})
    assert room._hold_setpoint() == 7.0


async def test_a_changed_opening_degree_is_put_right(hass: HomeAssistant, freezer) -> None:
    room, _ = await _controlling(hass, freezer)
    hass.states.async_set("number.valve_open", "40")
    await tick(hass, freezer, 4)
    assert room.control_active
    assert room.control_stopped is None
    assert hass.states.get("number.valve_open").state == "100"


async def test_a_changed_trv_setpoint_is_put_right(hass: HomeAssistant, freezer) -> None:
    """The TRV reports another setpoint (a reboot, say): that's an outside change too."""
    room, _ = await _controlling(hass, freezer)
    trv = hass.states.get("climate.trv")
    hass.states.async_set("climate.trv", "heat", {**trv.attributes, "temperature": 21})
    await tick(hass, freezer, 4)
    assert room.control_active
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0


async def test_a_trv_without_closing_degree_is_held_at_30(hass: HomeAssistant, freezer) -> None:
    """Only an opening degree: the TRV must always want to heat, so 30 °C as before."""
    entry, room_id, _ = await setup(hass, learn_only=False, valve_closing=None)
    room = entry.runtime_data.rooms[room_id]
    assert hass.states.get("climate.trv").attributes["temperature"] == 30.0
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    assert room.control_active
    assert float(hass.states.get("number.valve_open").state) == room.last_written
    assert hass.states.get("number.valve_close").state == "75"  # untouched


async def test_room_temperature_shows_at_once_and_follows_the_sensor(hass: HomeAssistant) -> None:
    """The card shouldn't wait for the first one-minute tick after a restart or reload."""
    await setup(hass)
    temp = float(hass.states.get("sensor.room_temp").state)
    assert hass.states.get(CLIMATE).attributes["current_temperature"] == temp
    hass.states.async_set("sensor.room_temp", "19.4", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    assert hass.states.get(CLIMATE).attributes["current_temperature"] == 19.4


async def test_valve_position_sensor_shows_the_real_opening(hass: HomeAssistant, freezer) -> None:
    """The opening degree stays at 100 while held; the sensor shows 100 - closing."""
    _, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    sensor = "sensor.woonkamer_valve_position"
    assert float(hass.states.get(sensor).state) == pytest.approx(home.valve())
    # An outside write would hand the TRV back; here only the sensor's follow-up is checked.
    hass.states.async_set("number.valve_close", "60")
    await hass.async_block_till_done()
    assert float(hass.states.get(sensor).state) == 40.0


async def test_valve_position_is_unknown_while_the_trv_regulates(hass: HomeAssistant) -> None:
    await setup(hass)  # Learn only: Thermomancer doesn't hold the TRV
    assert hass.states.get("sensor.woonkamer_valve_position").state == "unknown"


async def test_without_a_schedule_the_set_temperature_holds(hass: HomeAssistant) -> None:
    """The default: no schedule. What you set stays, also across 23:00 and 07:00."""

    from homeassistant.util import dt as dt_util

    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    state = hass.states.get(CLIMATE)
    assert state.attributes["temperature"] == 21.0  # comfort until something is set
    assert state.attributes["use_schedule"] is False
    assert state.attributes["next_change"] is None
    await _set_target(hass, 22.5)
    now = dt_util.now()
    assert all(room.target_at(now + timedelta(hours=h)) == 22.5 for h in range(0, 49))
    assert hass.states.get(CLIMATE).attributes["preset_mode"] is None
    await hass.services.async_call(
        "climate", "set_preset_mode", {"entity_id": CLIMATE, "preset_mode": "eco"}, blocking=True
    )
    assert all(room.target_at(now + timedelta(hours=h)) == 18.0 for h in range(0, 49))
    state = hass.states.get(CLIMATE)
    assert state.attributes["temperature"] == 18.0
    assert state.attributes["preset_mode"] == "eco"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "thermomancer",
            "set_schedule",
            {"entity_id": CLIMATE, "schedule": [{"time": "00:00", "preset": "eco"}]},
            blocking=True,
        )


async def test_the_panel_can_say_why_the_valve_is_shut(hass: HomeAssistant, freezer) -> None:
    """An oven running takes off at most 30%: half a degree short waits, two degrees heat."""
    from custom_components.thermomancer.websocket_api import room_summary

    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 20.5)  # the room is at 20 °C: half a degree short
    hass.states.async_set("sensor.pc_power", "1600")
    await tick(hass, freezer, 5)
    why = room_summary(hass, room)["control"]["why"]
    assert why["by"] == "control"
    assert why["pi"]["other_kw"] == 1.6
    assert why["pi"]["other_heat"] == -30.0  # 1.6 kW x 25% = 40%, capped at 30%
    assert why["pi"]["gap"] == 20.0
    assert why["pi"]["heat"] == 0.0  # 20% short - 30% (nothing built up yet)
    assert home.valve() == 0
    await _set_target(hass, 22.0)  # 2 °C short: 80% - 30% still asks for heat
    await tick(hass, freezer, 5)
    assert room_summary(hass, room)["control"]["why"]["pi"]["heat"] > 40
    assert home.valve() > 12


async def test_letting_go_waits_for_the_trv(hass: HomeAssistant, freezer) -> None:
    """A hand-back while the TRV is offline (ZHA starting up) is kept and retried."""
    room, _ = await _controlling(hass, freezer)
    trv = hass.states.get("climate.trv")
    hass.states.async_set("climate.trv", "unavailable", trv.attributes)
    await room.async_stop_control("test")
    assert room.owner is not None and room.restore_pending
    await tick(hass, freezer, 2)
    assert room.restore_pending
    hass.states.async_set("climate.trv", "heat", trv.attributes)
    await tick(hass, freezer)
    assert not room.restore_pending
    assert room.owner is None
    assert_frost(hass)


async def test_letting_go_is_verified(hass: HomeAssistant, freezer) -> None:
    """If the valve doesn't take the hand-back, it is retried until it does."""
    room, home = await _controlling(hass, freezer)
    home.drop_writes = True
    await room.async_stop_control("test")
    assert room.restore_pending
    home.drop_writes = False
    await tick(hass, freezer)
    assert room.owner is None
    assert_frost(hass)


async def _preheating_room(hass: HomeAssistant, freezer, minutes: int):
    freezer.move_to("2026-12-14 04:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    entry, room_id, home = await setup(
        hass, learn_only=False, use_schedule=True, preheat_minutes=minutes
    )
    hass.states.async_set("sensor.room_temp", "18.5")
    return entry.runtime_data.rooms[room_id], home


async def test_preheating_starts_a_fixed_time_before_the_schedule(
    hass: HomeAssistant, freezer
) -> None:
    """Eco 18 °C at night, comfort 21 °C from 07:00: heating for it starts at 05:00."""
    room, home = await _preheating_room(hass, freezer, 120)
    await tick(hass, freezer, 58)  # 04:58
    assert home.valve() == 0
    assert not room.preheating
    await tick(hass, freezer, 7)  # 05:05
    state = hass.states.get(CLIMATE)
    assert room.preheating and state.attributes["preheating"] is True
    assert state.attributes["temperature"] == 18.0  # the schedule's own target still shows
    assert home.valve() > 0
    assert room.why["target"] == 21.0
    # Off means off: no preheating.
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    assert not room.preheating and home.valve() == 0


async def test_no_preheating_unless_asked(hass: HomeAssistant, freezer) -> None:
    room, home = await _preheating_room(hass, freezer, 0)
    await tick(hass, freezer, 170)  # 06:50
    assert home.valve() == 0 and not room.preheating


async def test_a_colder_change_is_not_brought_forward(hass: HomeAssistant, freezer) -> None:
    room, _ = await _preheating_room(hass, freezer, 120)
    evening = datetime.fromisoformat("2026-12-14T22:00:00+01:00")  # eco from 23:00
    assert room.heating_target(evening) == 21.0
