"""Integration tests: the room thermostat and heating control."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import PropertyMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.thermomancer.controller import SAFE_VALVE
from custom_components.thermomancer.model import fit_room
from custom_components.thermomancer.room import Room

from .test_learning import _fill
from .test_model import simulate
from .test_room import ROOM_DATA, assert_frost, setup, start, tick

CLIMATE = "climate.woonkamer"


@pytest.fixture
def shadow_passed():
    with patch.object(Room, "shadow_passed", new_callable=PropertyMock, return_value=True):
        yield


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


async def test_control_starts_before_shadow_mode_passed(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0  # the frost backstop
    assert hass.states.get("number.valve_open").state == "100"
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is True
    assert state.attributes["controller"] == "pi"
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


async def test_restore_turns_down_a_trv_that_was_off(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass)
    hass.states.async_set(
        "climate.trv",
        "off",
        {"current_temperature": 28.0, "temperature": 22, "min_temp": 4.0},
    )
    await start(hass)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    trv = hass.states.get("climate.trv")
    assert trv.state == "heat"
    assert trv.attributes["temperature"] == 4.0
    assert home.valve() == 25


@pytest.mark.usefixtures("shadow_passed")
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


@pytest.mark.usefixtures("shadow_passed")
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


@pytest.mark.usefixtures("shadow_passed")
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


@pytest.mark.usefixtures("shadow_passed")
async def test_seance_takes_precedence(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await _heat(hass)
    await start(hass)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["control_active"] is False
    assert state.attributes["blocked_reason"] == "seance_running"

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    # Control picks up again, without letting go of the TRV in between.
    assert hass.states.get(CLIMATE).attributes["control_active"] is True
    assert not any(c[2].get("value") == 75 for c in home.calls)  # never handed back
    entry = hass.config_entries.async_entries("thermomancer")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert_frost(hass)


@pytest.mark.usefixtures("shadow_passed")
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


@pytest.mark.usefixtures("shadow_passed")
async def test_planner_used_when_model_confident(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    fit = fit_room(simulate(48, seed=3))
    assert fit.confidence >= 60
    room.model = fit
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    state = hass.states.get(CLIMATE)
    assert state.attributes["controller"] == "planner"
    assert len(state.attributes["planned_valve"]) == 12


@pytest.mark.usefixtures("shadow_passed")
async def test_the_pi_heats_when_the_model_expects_nothing_from_the_valve(
    hass: HomeAssistant, freezer
) -> None:
    """All its heat in the outdoor term, and it's mild outside: the room still gets heat."""
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    fit = fit_room(simulate(48, seed=3))
    fit.coefficients |= {"e": 0.0, "w": 4.0}
    fit.default_outdoor = 5.0
    assert fit.usable
    room.model = fit
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    assert hass.states.get(CLIMATE).attributes["controller"] == "planner"
    fit.default_outdoor = 14.9  # the model itself stays usable
    with patch.object(type(fit), "valve_gain", return_value=-4.0):
        await tick(hass, freezer, 6)
    assert hass.states.get(CLIMATE).attributes["controller"] == "pi"
    assert home.valve() > 0


@pytest.mark.usefixtures("shadow_passed")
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


@pytest.mark.usefixtures("shadow_passed")
async def test_window_detection_can_be_switched_off(hass: HomeAssistant, freezer) -> None:
    await setup(hass, learn_only=False, window_detection=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    for temp in ("20.0", "19.4"):
        hass.states.async_set("sensor.room_temp", temp, force_update=True)
        await tick(hass, freezer)
    assert hass.states.get(CLIMATE).attributes["safety_rule"] is None


@pytest.mark.usefixtures("shadow_passed")
async def test_reset_model(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _heat(hass)
    await tick(hass, freezer)
    assert room.control_active
    await _fill(hass, entry, room_id, 30)
    await entry.runtime_data.learn(room)
    assert room.model.status == "fitted"

    await hass.services.async_call(
        "thermomancer", "reset_model", {"entity_id": CLIMATE}, blocking=True
    )
    await hass.async_block_till_done()
    assert room.model is None
    assert room.learn_since > 0
    assert room.control_active  # the PI controller doesn't need the model

    await entry.runtime_data.learn(room)
    assert room.model.status in ("no_data", "need_data")  # older rows ignored

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.rooms[room_id].learn_since == room.learn_since


async def test_restore_waits_for_the_trv(hass: HomeAssistant, freezer) -> None:
    """A restore while the TRV is offline (ZHA starting up) is kept and retried."""
    entry, room_id, home = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await start(hass)
    trv = hass.states.get("climate.trv")
    hass.states.async_set("climate.trv", "unavailable", trv.attributes)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    assert room.owner is not None
    assert room.restore_pending
    await tick(hass, freezer, 2)
    assert room.restore_pending

    hass.states.async_set("climate.trv", "heat", trv.attributes)
    await tick(hass, freezer)
    assert not room.restore_pending
    assert room.owner is None
    assert home.valve() == 25
    assert hass.states.get("climate.trv").attributes["temperature"] == 22


async def test_restore_is_verified(hass: HomeAssistant, freezer) -> None:
    """If the valve doesn't take the old value, the snapshot is kept and retried."""
    entry, room_id, home = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await start(hass)
    home.drop_writes = True
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    assert room.restore_pending
    home.drop_writes = False
    await tick(hass, freezer)
    assert room.owner is None
    assert home.valve() == 25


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


async def test_heating_control_minutes_are_learning_data(hass: HomeAssistant, freezer) -> None:
    """While control holds the valve, it is recorded and scored as a known valve."""
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 24.0)
    # Eleven minutes always close at least one full 5-minute step, wherever we start.
    await tick(hass, freezer, 11)
    assert room.control_active
    steps = [s for s in room.shadow.buffer if s.u is not None]
    assert steps, "shadow scoring should see the valve heating control wrote"
    # A step averages its minutes, so it lies within what the valve did.
    assert 0 <= steps[-1].u <= 1


async def _controlling(hass: HomeAssistant, freezer):
    entry, room_id, home = await setup(hass, learn_only=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    return entry.runtime_data.rooms[room_id], home


async def test_the_closing_degree_drives_the_valve(hass: HomeAssistant, freezer) -> None:
    """TRV at 7 °C, opening at 100: the valve sits at 100 - closing, and that's what's learned."""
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
    from datetime import timedelta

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


async def test_an_update_keeps_the_temperature_a_room_had(
    hass: HomeAssistant, hass_storage
) -> None:
    """Rooms from before 0.10.5 stop following the schedule and keep their temperature."""
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.thermomancer.const import DOMAIN, SUBENTRY_ROOM

    from .test_room import FakeHome

    FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thermomancer",
        minor_version=2,
        data={"outdoor_sensor": "sensor.outdoor"},
        subentries_data=[
            {
                "data": ROOM_DATA | {"learn_only": False},
                "subentry_type": SUBENTRY_ROOM,
                "title": "Woonkamer",
            }
        ],
    )
    entry.add_to_hass(hass)
    room_id = next(iter(entry.subentries))
    until = dt_util.now() + timedelta(hours=5)
    hass_storage[f"{DOMAIN}.{entry.entry_id}.state"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.state",
        "data": {
            room_id: {
                "format": 2,
                "hvac_on": True,
                "override_target": 23.0,
                "override_until": until.isoformat(),
            }
        },
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    room = entry.runtime_data.rooms[room_id]
    assert room.hold_target == 23.0
    assert room.target_at(until + timedelta(hours=10)) == 23.0


@pytest.mark.usefixtures("shadow_passed")
async def test_a_room_without_the_model_keeps_to_the_pi(hass: HomeAssistant, freezer) -> None:
    from custom_components.thermomancer.controller import DEFAULT_CURVE_N

    entry, room_id, _ = await setup(hass, learn_only=False, use_model=False)
    room = entry.runtime_data.rooms[room_id]
    fit = fit_room(simulate(48, seed=3))
    assert fit.confidence >= 60
    room.model = fit
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    assert hass.states.get(CLIMATE).attributes["controller"] == "pi"
    assert room.curve_n == DEFAULT_CURVE_N
    assert room.learned_recovery_lead is None


async def test_the_panel_can_say_why_the_valve_is_shut(hass: HomeAssistant, freezer) -> None:
    """An oven running takes off at most 30%: half a degree short waits, two degrees heat."""
    from custom_components.thermomancer.websocket_api import room_summary

    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 20.5)  # the room is at 20 °C: half a degree short
    hass.states.async_set("sensor.pc_power", "1600")
    await tick(hass, freezer, 5)
    why = room_summary(hass, room)["control"]["why"]
    assert why["by"] == "control" and why["controller"] == "pi"
    assert why["pi"]["other_kw"] == 1.6
    assert why["pi"]["other_heat"] == -30.0  # 1.6 kW x 25% = 40%, capped at 30%
    assert why["pi"]["gap"] == 20.0
    assert why["pi"]["heat"] == 0.0  # 20% short - 30% (nothing built up yet)
    assert home.valve() == 0
    await _set_target(hass, 22.0)  # 2 °C short: 80% - 30% still asks for heat
    await tick(hass, freezer, 5)
    assert room_summary(hass, room)["control"]["why"]["pi"]["heat"] > 40
    assert home.valve() > 12


async def test_a_seance_says_which_test_it_runs(hass: HomeAssistant, freezer) -> None:
    from custom_components.thermomancer.websocket_api import room_summary

    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await start(hass, hours=11)
    await tick(hass, freezer, 2)
    why = room_summary(hass, room)["control"]["why"]
    assert why["by"] == "seance"
    assert why["test"] in ("opening", "cooldown")
