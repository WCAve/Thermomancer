"""Exercising a valve that sat still for a week."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import HomeAssistant

from .test_control import _set_target
from .test_control_details import _restart
from .test_room import setup, tick

NOON = "2026-07-06 19:00:00+00:00"  # 12:00 in the test home
NIGHT = "2026-07-06 10:00:00+00:00"  # 03:00


async def _still(hass: HomeAssistant, freezer, at: str = NOON, target: float = 18.0, **room):
    """A room whose valve has been in one place for eight days."""
    freezer.move_to(at)
    entry, room_id, home = await setup(hass, learn_only=False, **room)
    await _set_target(hass, target)
    await tick(hass, freezer, 2)
    runtime = entry.runtime_data.rooms[room_id]
    runtime.valve_moved_at -= timedelta(days=8)
    return entry, runtime, home


async def _positions(hass: HomeAssistant, freezer, home, minutes: int) -> list[float]:
    seen = []
    for _ in range(minutes):
        await tick(hass, freezer)
        seen.append(home.valve())
    return seen


async def test_a_shut_valve_opens_and_shuts_once(hass: HomeAssistant, freezer) -> None:
    _, room, home = await _still(hass, freezer)
    assert home.valve() == 0
    seen = await _positions(hass, freezer, home, 12)
    assert seen == [100, 100, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    assert room.why["by"] == "control"


async def test_also_when_off_and_despite_the_largest_opening(hass: HomeAssistant, freezer) -> None:
    _, room, home = await _still(hass, freezer, valve_max_opening=50)
    await room.async_set_hvac(False)
    assert 100 in await _positions(hass, freezer, home, 3)


async def test_an_open_valve_shuts_first_and_heating_goes_on(hass: HomeAssistant, freezer) -> None:
    _, _, home = await _still(hass, freezer, target=24.0)
    assert home.valve() == 100
    seen = await _positions(hass, freezer, home, 8)
    assert seen == [0, 0, 100, 100, 100, 100, 100, 100]


async def test_not_at_night(hass: HomeAssistant, freezer) -> None:
    _, _, home = await _still(hass, freezer, at=NIGHT)
    assert set(await _positions(hass, freezer, home, 5)) == {0}


async def test_not_when_switched_off(hass: HomeAssistant, freezer) -> None:
    _, _, home = await _still(hass, freezer, exercise_valve=False)
    assert set(await _positions(hass, freezer, home, 5)) == {0}


async def test_a_safety_rule_goes_first(hass: HomeAssistant, freezer) -> None:
    _, _, home = await _still(hass, freezer)
    hass.states.async_set("binary_sensor.window", "on")
    assert set(await _positions(hass, freezer, home, 5)) == {0}
    hass.states.async_set("binary_sensor.window", "off")
    await tick(hass, freezer)
    assert home.valve() == 100
    hass.states.async_set("binary_sensor.window", "on")  # and stops one that runs
    assert set(await _positions(hass, freezer, home, 5)) == {0}


async def test_a_restart_does_not_start_the_week_again(hass: HomeAssistant, freezer) -> None:
    entry, room, home = await _still(hass, freezer)
    moved = room.valve_moved_at
    await _restart(hass, entry)
    home.register()
    await hass.async_block_till_done()
    assert entry.runtime_data.rooms[room.id].valve_moved_at == moved
    assert 100 in await _positions(hass, freezer, home, 3)
