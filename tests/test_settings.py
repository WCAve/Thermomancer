"""The room settings that are entities."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.thermomancer.settings import problems

from .test_control import CLIMATE, _set_target
from .test_room import ROOM_DATA, setup, tick


async def _number(hass: HomeAssistant, name: str, value: float) -> None:
    data = {"entity_id": f"number.woonkamer_{name}", "value": value}
    await hass.services.async_call("number", "set_value", data, blocking=True)
    await hass.async_block_till_done()


async def _switch(hass: HomeAssistant, name: str, on: bool) -> None:
    data = {"entity_id": f"switch.woonkamer_{name}"}
    await hass.services.async_call("switch", f"turn_{'on' if on else 'off'}", data, blocking=True)
    await hass.async_block_till_done()


async def test_the_entities_show_the_settings(hass: HomeAssistant) -> None:
    await setup(hass, valve_dead_band=20, comfort_max=23, preheat_minutes=90, use_schedule=True)
    for name, value in {
        "dead_band": 20,
        "never_warmer_than": 23,
        "never_colder_than": ROOM_DATA.get("comfort_min", 17),
        "comfort_temperature": 21,
        "eco_temperature": 18,
        "preheat_time_for_the_schedule": 90,
        "largest_valve_opening": 100,
        "smallest_valve_opening_while_heating": 0,
        "valve_opening_without_heating": 0,
        "dead_band_measurement_wait_per_step": 20,
    }.items():
        assert float(hass.states.get(f"number.woonkamer_{name}").state) == value, name
    for name, state in {
        "follow_a_schedule": "on",
        "detect_open_windows": "on",
        "warn_when_the_target_can_t_be_reached": "on",
        "only_record": "on",
    }.items():
        assert hass.states.get(f"switch.woonkamer_{name}").state == state, name


async def test_a_setting_applies_without_letting_go_of_the_trv(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    assert home.valve() == 100
    home.calls.clear()
    await _number(hass, "largest_valve_opening", 60)
    assert home.valve() == 60  # right away
    assert entry.runtime_data.rooms[room_id] is room  # no reload
    assert len(home.calls) == 1  # one valve change: never in frost protection meanwhile
    assert entry.subentries[room_id].data["valve_max_opening"] == 60
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.rooms[room_id].valve_max == 60


async def test_the_valve_can_always_stay_fully_open(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 18.0)  # the room is at 20 °C
    await tick(hass, freezer)
    assert home.valve() == 0
    await _number(hass, "smallest_valve_opening_while_heating", 100)
    await _number(hass, "valve_opening_without_heating", 100)
    assert home.valve() == 100
    hass.states.async_set("binary_sensor.window", "on")
    await tick(hass, freezer)
    assert home.valve() == 0  # safety rules still shut it


async def test_the_limits_apply_to_the_thermostat(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    await _set_target(hass, 24.0)
    await _number(hass, "never_warmer_than", 22.5)
    attributes = hass.states.get(CLIMATE).attributes
    assert attributes["max_temp"] == 22.5
    assert attributes["temperature"] == 22.5
    assert entry.runtime_data.rooms[room_id].target_at(freezer()) == 22.5


async def test_settings_that_contradict_each_other_are_refused(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    for name, value, error in (
        ("never_colder_than", 19, "preset_outside_band"),
        ("comfort_temperature", 26, "preset_outside_band"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await _number(hass, name, value)
        assert err.value.translation_key == error
    assert "comfort_temperature" not in entry.subentries[room_id].data
    assert entry.runtime_data.rooms[room_id].presets["comfort"] == 21


async def test_the_schedule_switch(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-12-14 18:00:00+00:00")  # 10:00 in the test home
    await setup(hass, learn_only=False)
    await _set_target(hass, 23.0)
    await _switch(hass, "follow_a_schedule", True)
    assert hass.states.get(CLIMATE).attributes["temperature"] == 21  # comfort since 07:00
    assert hass.states.get(CLIMATE).attributes["next_change"] is not None
    await _switch(hass, "follow_a_schedule", False)
    assert hass.states.get(CLIMATE).attributes["next_change"] is None


async def test_only_record_gives_the_trv_back(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    await _set_target(hass, 23.0)
    await tick(hass, freezer)
    await _switch(hass, "only_record", True)
    home.register()
    await tick(hass, freezer, 2)
    room = entry.runtime_data.rooms[room_id]
    assert room.learn_only and not room.control_active
    assert hass.states.get(CLIMATE).attributes["blocked_reason"] == "learn_only"
    await _switch(hass, "only_record", False)
    home.register()
    await tick(hass, freezer, 2)
    assert entry.runtime_data.rooms[room_id].control_active


async def test_changing_a_devices_form_keeps_the_settings(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(
        hass, valve_dead_band=20, use_schedule=True, humidity_sensor="sensor.humidity"
    )
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "room"), context={"source": "reconfigure", "subentry_id": room_id}
    )
    assert result["type"] == "form"
    fields = {str(key) for key in result["data_schema"].schema}
    assert "trv" in fields and not fields & {"valve_dead_band", "comfort_min", "learn_only"}
    devices = {k: v for k, v in entry.subentries[room_id].data.items() if k in fields}
    devices.pop("humidity_sensor")
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], devices)
    assert result["type"] == "abort"
    await hass.async_block_till_done()
    data = entry.subentries[room_id].data
    assert data["valve_dead_band"] == 20 and data["use_schedule"] is True
    assert "humidity_sensor" not in data
    assert entry.runtime_data.rooms[room_id].humidity_sensor is None


def test_what_goes_together() -> None:
    assert problems({}) == set()
    assert problems({"valve_dead_band": None}) == set()
    assert problems({"comfort_min": 22, "comfort_max": 22}) == {"comfort_band"}
    assert problems({"valve_max_opening": 0, "valve_min_opening": 50}) == set()


async def test_the_valve_can_be_kept_within_the_dead_band(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False, valve_dead_band=20)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    await _number(hass, "largest_valve_opening", 20)
    assert home.valve() == 20
    await _number(hass, "smallest_valve_opening_while_heating", 50)
    assert home.valve() == 20  # the largest wins
    await _number(hass, "largest_valve_opening", 0)
    assert home.valve() == 0
    assert (room.valve_for(0), room.valve_for(100)) == (0, 0)
    hass.states.async_set("sensor.room_temp", "11.0")
    await tick(hass, freezer)
    assert home.valve() == 100  # frost protection still works
