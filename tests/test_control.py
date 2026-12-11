"""Integration tests: the room thermostat and comfort control."""

from __future__ import annotations

from unittest.mock import PropertyMock, patch

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.thermomancer.const import DOMAIN, SUBENTRY_ROOM
from custom_components.thermomancer.controller import SAFE_VALVE
from custom_components.thermomancer.model import fit_room
from custom_components.thermomancer.room import Room

from .test_learning import _fill
from .test_model import simulate
from .test_room import ROOM_DATA, FakeHome, setup, start, tick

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
    assert state.attributes["blocked_reason"] == "control_not_enabled"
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
    assert state.attributes["blocked_reason"] == "control_not_enabled"
    assert home.calls == []


async def test_control_starts_before_shadow_mode_passed(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, control_enabled=True)
    assert hass.states.get("climate.trv").attributes["temperature"] == 30.0
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is True
    assert state.attributes["controller"] == "pi"
    assert state.attributes["blocked_reason"] is None
    assert home.valve() > 0


async def test_off_holds_the_minimum_and_heat_restores(hass: HomeAssistant, freezer) -> None:
    entry, _, home = await setup(hass, control_enabled=True)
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
    assert state.attributes["resume_target"] == 22.0
    assert home.valve() == 0  # 20 °C in the room, 17 wanted
    assert hass.states.get("climate.trv").state == "heat"

    await _heat(hass)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["temperature"] == 22.0

    # Only unloading (or switching comfort control off in the room settings) hands back.
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert home.valve() == 25
    assert hass.states.get("climate.trv").attributes["temperature"] == 22


async def test_setting_a_temperature_while_off_heats(hass: HomeAssistant) -> None:
    await setup(hass, control_enabled=True)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "off"}, blocking=True
    )
    await _set_target(hass, 20.5)
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["temperature"] == 20.5
    assert state.attributes["resume_target"] is None


async def test_turn_off_never_reaches_the_trv(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass, control_enabled=True)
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
    _, _, home = await setup(hass, control_enabled=True)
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
async def test_outside_change_stops_control(hass: HomeAssistant, freezer) -> None:
    _, room_id, home = await setup(hass, control_enabled=True)
    await _set_target(hass, 22.0)
    await _heat(hass)
    await tick(hass, freezer)
    hass.states.async_set("number.valve_open", "5")
    await tick(hass, freezer, 4)
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is False
    assert state.attributes["blocked_reason"] == "control_stopped"
    assert home.valve() == 25
    notes = hass.data["persistent_notification"]
    assert f"thermomancer_{room_id}_control" in notes

    await _heat(hass)  # pressing Heat (or Off) starts it again
    assert hass.states.get(CLIMATE).attributes["control_active"] is True


@pytest.mark.usefixtures("shadow_passed")
async def test_seance_takes_precedence(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, control_enabled=True)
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
    # Control picks up again, with a fresh snapshot of the original TRV.
    assert hass.states.get(CLIMATE).attributes["control_active"] is True
    entry = hass.config_entries.async_entries("thermomancer")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert home.valve() == 25
    assert hass.states.get("climate.trv").attributes["temperature"] == 22


@pytest.mark.usefixtures("shadow_passed")
async def test_control_survives_reload(hass: HomeAssistant, freezer) -> None:
    entry, _, home = await setup(hass, control_enabled=True)
    await _heat(hass)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    state = hass.states.get(CLIMATE)
    assert state.state == "heat"
    assert state.attributes["control_active"] is True


async def test_set_schedule_service(hass: HomeAssistant) -> None:
    await setup(hass)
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
    await setup(hass)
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
    entry, room_id, _ = await setup(hass, control_enabled=True)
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
async def test_detected_window_closes_the_valve(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, control_enabled=True)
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
    await setup(hass, control_enabled=True, window_detection=False)
    await _set_target(hass, 22.0)
    await _heat(hass)
    for temp in ("20.0", "19.4"):
        hass.states.async_set("sensor.room_temp", temp, force_update=True)
        await tick(hass, freezer)
    assert hass.states.get(CLIMATE).attributes["safety_rule"] is None


@pytest.mark.usefixtures("shadow_passed")
async def test_reset_model(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, control_enabled=True)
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
    assert room.model.status in ("no_data", "need_seance_data")  # older rows ignored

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
    assert room.snapshot is not None
    assert room.restore_pending
    await tick(hass, freezer, 2)
    assert room.restore_pending

    hass.states.async_set("climate.trv", "heat", trv.attributes)
    await tick(hass, freezer)
    assert not room.restore_pending
    assert room.snapshot is None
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
    assert room.snapshot is None
    assert home.valve() == 25


async def test_control_is_on_by_default(hass: HomeAssistant) -> None:
    """A room saved without the option gets comfort control."""
    data = {k: v for k, v in ROOM_DATA.items() if k != "control_enabled"}
    with patch("tests.test_room.ROOM_DATA", data):
        await setup(hass)
    assert hass.states.get("climate.trv").attributes["temperature"] == 30.0
    state = hass.states.get(CLIMATE)
    assert state.attributes["control_active"] is True
    assert state.attributes["blocked_reason"] is None


async def test_migration_switches_control_on(hass: HomeAssistant) -> None:
    """Rooms saved before 1.2 had the opt-in off; the migration turns it on."""
    home = FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        data={"outdoor_sensor": "sensor.outdoor"},
        subentries_data=[
            ConfigSubentryData(
                data=ROOM_DATA | {"control_enabled": False},
                subentry_type=SUBENTRY_ROOM,
                title="Woonkamer",
                unique_id=None,
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    assert entry.minor_version == 2
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data["control_enabled"] is True
    assert next(iter(entry.runtime_data.rooms.values())).control_enabled


async def test_a_new_target_acts_right_away(hass: HomeAssistant, freezer) -> None:
    """Lowering the target closes the valve now, not at the next 5-minute step."""
    _, _, home = await setup(hass, control_enabled=True)
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    assert home.valve() == 100
    await _set_target(hass, 17.0)
    await hass.async_block_till_done()
    assert home.valve() == 0
    await _set_target(hass, 24.0)
    await hass.async_block_till_done()
    assert home.valve() == 100
