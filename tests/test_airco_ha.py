"""Integration tests: an air conditioner on a room is read, and its problems reported."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.thermomancer.const import DOMAIN

from .test_room import setup, tick

AIRCO = {
    "airco": "climate.airco",
    "airco_frequency": "sensor.airco_hz",
    "airco_power": "sensor.airco_power",
    "airco_defrost": "binary_sensor.airco_defrost",
}


def _airco(hass: HomeAssistant, mode: str, hz: str, watts: str, defrost: str = "off", **attrs):
    hass.states.async_set("climate.airco", mode, {"temperature": 21.0, **attrs})
    hass.states.async_set("sensor.airco_hz", hz)
    hass.states.async_set("sensor.airco_power", watts)
    hass.states.async_set("binary_sensor.airco_defrost", defrost)


async def test_a_heating_airco_is_read_and_recorded(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, **AIRCO)
    room = entry.runtime_data.rooms[room_id]
    _airco(hass, "heat", "32.5", "700")
    await tick(hass, freezer)
    r = room.readings
    assert (r.airco_dir, r.airco_power, r.airco_hz, r.airco_defrost) == (1.0, 700.0, 32.5, False)
    assert r.p_air == 0.7


async def test_cooling_and_fan_only(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, **AIRCO)
    room = entry.runtime_data.rooms[room_id]
    _airco(hass, "cool", "20", "500")
    await tick(hass, freezer)
    assert room.readings.airco_dir == -1.0 and room.readings.p_air == -0.5
    _airco(hass, "fan_only", "0", "30")
    await tick(hass, freezer)
    assert room.readings.airco_dir == 0.0 and room.readings.p_air == 0.0


async def test_a_dropout_is_unknown_not_off(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, **AIRCO)
    room = entry.runtime_data.rooms[room_id]
    _airco(hass, "heat", "30", "600")
    hass.states.async_set("climate.airco", "unavailable")
    await tick(hass, freezer)
    assert room.readings.airco_dir is None
    assert room.readings.airco_unavailable


async def test_a_room_without_an_airco_records_nothing_about_one(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, _ = await setup(hass)
    await tick(hass, freezer)
    r = entry.runtime_data.rooms[room_id].readings
    assert r.airco_dir is None and r.p_air == 0.0


async def test_conflicting_signals_open_an_issue_that_clears(hass: HomeAssistant, freezer) -> None:
    _, room_id, _ = await setup(hass, **AIRCO)
    reg = ir.async_get(hass)
    _airco(hass, "off", "25", "600")  # compressor running while the mode is off
    await tick(hass, freezer, 5)
    assert reg.async_get_issue(DOMAIN, f"airco_signals_{room_id}") is None
    await tick(hass, freezer, 6)
    assert reg.async_get_issue(DOMAIN, f"airco_signals_{room_id}") is not None
    _airco(hass, "off", "0", "3")
    await tick(hass, freezer)
    assert reg.async_get_issue(DOMAIN, f"airco_signals_{room_id}") is None


async def test_a_stuck_defrost_sensor_opens_an_issue(hass: HomeAssistant, freezer) -> None:
    _, room_id, _ = await setup(hass, **AIRCO)
    reg = ir.async_get(hass)
    _airco(hass, "heat", "0", "3", defrost="on")
    await tick(hass, freezer, 80)
    assert reg.async_get_issue(DOMAIN, f"airco_defrost_stuck_{room_id}") is None
    await tick(hass, freezer, 15)
    assert reg.async_get_issue(DOMAIN, f"airco_defrost_stuck_{room_id}") is not None


async def test_a_short_wifi_drop_is_ignored_but_a_long_one_is_reported(
    hass: HomeAssistant, freezer
) -> None:
    _, room_id, _ = await setup(hass, **AIRCO)
    reg = ir.async_get(hass)
    _airco(hass, "heat", "30", "600")
    hass.states.async_set("climate.airco", "unavailable")
    await tick(hass, freezer, 2)
    hass.states.async_set("climate.airco", "heat", {"temperature": 21.0})
    await tick(hass, freezer)
    assert reg.async_get_issue(DOMAIN, f"airco_unavailable_{room_id}") is None
    hass.states.async_set("climate.airco", "unavailable")
    await tick(hass, freezer, 35)
    assert reg.async_get_issue(DOMAIN, f"airco_unavailable_{room_id}") is not None
