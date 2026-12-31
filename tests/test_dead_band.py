"""Measuring the valve's dead band, and the limits on its opening."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.thermomancer.dead_band import DeadBandTest

from .test_control import CLIMATE, _set_target
from .test_room import assert_frost, setup, tick

BUTTON = "button.woonkamer_measure_dead_band"
START = datetime(2026, 12, 31, 9, 0)


def _run(
    opens_at: float, last: int = 40, start: float = 40.0, stuck: int = 0, hold: int = 20
) -> DeadBandTest:
    """Run the test on a radiator that gets heat, 3 minutes later, above `opens_at` percent."""
    test = DeadBandTest(last=last, hold=timedelta(minutes=hold))
    reading, valve = start, 0
    opened = [0.0] * 3
    for minute in range(24 * 60):
        opened.append(valve)
        reading += ((50.0 if opened[-4] > opens_at else 21.0) - reading) * 0.05
        level = test.step(START + timedelta(minutes=minute), 20.0, round(reading, 1), valve)
        if test.finished:
            return test
        if minute >= stuck:
            valve = level
    raise AssertionError("the test never finished")


@pytest.mark.parametrize("dead_band", [0, 1, 2, 3, 5, 10, 16, 24, 38])
def test_it_finds_the_largest_opening_without_heat(dead_band: int) -> None:
    assert _run(dead_band).result == dead_band


def test_a_reading_that_never_rises_gives_no_answer() -> None:
    assert _run(100).result is None


def test_it_stays_below_the_largest_opening() -> None:
    test = _run(30, last=25)
    assert test.result is None


def test_no_room_to_measure_in() -> None:
    assert _run(1, last=0).result is None


def test_a_valve_that_does_not_move_yet_is_waited_for() -> None:
    """Writes that don't get through for hours mustn't count as openings without heat."""
    assert _run(10, stuck=5 * 60).result == 10


@pytest.mark.parametrize("hold", [10, 60])
def test_the_wait_per_step_is_configurable(hold: int) -> None:
    assert _run(16, hold=hold).result == 16


def _run_like_a_trvzb(
    opens_at: float, heat: float = 6.0, sun: float = 0.0, lag: int = 10
) -> DeadBandTest:
    """A small flow, felt late, and reported the way a Sonoff TRVZB does.

    It reports by itself after 0.5 °C of change, and right after a valve change. `heat` is how
    much warmer the sensor gets in the end just past the dead band, `sun` how much the room
    warms per hour.
    """
    test = DeadBandTest()
    room, sensor, reported, valve = 22.6, 27.0, 27.0, 0.0
    opened = [0.0] * lag
    for minute in range(24 * 60):
        room += sun / 60
        opened.append(valve)
        warm = heat if opened[-1 - lag] > opens_at else 0.0
        sensor += (room - 0.8 + warm - sensor) * 0.02
        if abs(sensor - reported) >= 0.5:
            reported = round(sensor, 1)
        level = test.step(START + timedelta(minutes=minute), room, reported, valve)
        if test.finished:
            return test
        if level != valve:
            valve, reported = level, round(sensor, 1)
    raise AssertionError("the test never finished")


@pytest.mark.parametrize("dead_band", [1, 2, 4, 6, 12, 20])
@pytest.mark.parametrize("heat", [1.5, 3.0, 20.0])
def test_a_small_flow_is_noticed_with_a_real_trvs_reports(dead_band: int, heat: float) -> None:
    result = _run_like_a_trvzb(dead_band, heat).result
    assert result is not None and abs(result - dead_band) <= 2


@pytest.mark.parametrize("sun", [0.3, -0.3])
def test_a_room_that_warms_or_cools_is_not_heat(sun: float) -> None:
    assert _run_like_a_trvzb(100, sun=sun).result is None


def test_a_rise_counts_when_the_room_warms_a_little_too() -> None:
    """Slaapkamer, 31 December: 22.1 to 22.6 °C at the first opening, the room 0.03 °C up."""
    test = DeadBandTest()
    for minute in range(41):
        level = test.step(START + timedelta(minutes=minute), 22.79, 22.5, 0)
    assert level == 1
    assert test.step(START + timedelta(minutes=41), 22.79, 22.1, 1) == 1
    test.step(START + timedelta(minutes=57), 22.82, 22.6, 1)
    assert test.finished and test.result == 0


def _cooled(*rows: tuple[int, float | None, float | None]) -> int:
    """The first opening, after (minutes ago, radiator, valve) was recorded."""
    test = DeadBandTest()
    test.cooled_before(START, [(START - timedelta(minutes=m), t, v) for m, t, v in rows])
    return test.step(START, 20.0, 21.0, 0)


def _shut(first: int, last: int = 1, reading: float = 21.0) -> list[tuple[int, float, float]]:
    return [(m, reading, 0.0) for m in range(first, last - 1, -1)]


def test_cooling_from_before_the_test_counts() -> None:
    assert _cooled(*_shut(45)) == 1
    assert _cooled() == 0
    assert _cooled(*_shut(20)) == 0  # not long enough
    assert _cooled(*_shut(45, 25, 23.0), *_shut(24)) == 0  # still cooling


def test_only_the_last_stretch_with_the_valve_shut_counts() -> None:
    assert _cooled(*_shut(90, 21), (20, 21.0, 12.0), *_shut(19)) == 0
    assert _cooled(*_shut(90, 50), *_shut(30)) == 0  # nothing recorded for 20 minutes
    assert _cooled(*_shut(90, 15)) == 0  # nor for the last 15


def test_a_restart_does_not_undo_the_cooling() -> None:
    assert _cooled(*_shut(45, 9), (8, None, None), (7, 21.0, None), *_shut(6)) == 1


async def _press(hass: HomeAssistant) -> None:
    await hass.services.async_call("button", "press", {"entity_id": BUTTON}, blocking=True)
    await hass.async_block_till_done()


def _trv_reads(hass: HomeAssistant, value: float) -> None:
    trv = hass.states.get("climate.trv")
    hass.states.async_set(
        "climate.trv", trv.state, {**trv.attributes, "current_temperature": value}
    )


async def _measuring(hass: HomeAssistant, freezer, **room):
    entry, room_id, home = await setup(hass, learn_only=False, **room)
    _trv_reads(hass, 21.0)
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    assert home.valve() > 0
    await _press(hass)
    assert home.valve() == 0
    assert hass.states.get(CLIMATE).attributes["measuring_dead_band"] is True
    return entry, room_id, home


def _message(hass: HomeAssistant, room_id: str) -> str:
    return hass.data["persistent_notification"][f"thermomancer_{room_id}_dead_band"]["message"]


async def test_the_result_becomes_the_rooms_setting(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await _measuring(hass, freezer, dead_band_step_minutes=20)
    integral = entry.runtime_data.rooms[room_id].pi_integral
    reading = 21.0
    opened = [0.0] * 3
    for _ in range(6 * 60):
        opened.append(home.valve())
        reading += ((33.0 if opened[-4] > 16 else 21.0) - reading) * 0.1
        _trv_reads(hass, round(reading, 1))
        hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
        await tick(hass, freezer)
        if "valve_dead_band" in entry.subentries[room_id].data:
            break
        # The controller sits it out, so nothing builds up while the room cools.
        assert entry.runtime_data.rooms[room_id].pi_integral == integral
    assert entry.subentries[room_id].data["valve_dead_band"] == 16
    assert "no heat up to 16%" in _message(hass, room_id)
    home.register()
    await tick(hass, freezer, 2)
    room = entry.runtime_data.rooms[room_id]
    assert room.dead_band == 16 and room.dead_band_test is None
    assert room.control_active and home.valve() > 16  # heating again


async def test_a_radiator_that_is_already_cold_starts_right_away(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    _trv_reads(hass, 21.0)
    await _set_target(hass, 18.0)  # the room is at 20 °C
    for _ in range(45):
        hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
        await tick(hass, freezer)
    assert home.valve() == 0
    await _press(hass)
    assert entry.runtime_data.rooms[room_id].dead_band_test is not None
    assert home.valve() == 1


async def test_changing_the_thermostat_stops_it(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await _measuring(hass, freezer)
    await _set_target(hass, 23.0)
    await hass.async_block_till_done()
    assert entry.runtime_data.rooms[room_id].dead_band_test is None
    assert "the thermostat was changed" in _message(hass, room_id)
    assert home.valve() > 0


async def test_pressing_again_stops_it(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await _measuring(hass, freezer)
    await _press(hass)
    assert entry.runtime_data.rooms[room_id].dead_band_test is None
    assert home.valve() > 0


async def test_a_safety_rule_stops_it(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await _measuring(hass, freezer)
    hass.states.async_set("binary_sensor.window", "on")
    await tick(hass, freezer)
    assert entry.runtime_data.rooms[room_id].dead_band_test is None
    assert "window open" in _message(hass, room_id)
    assert home.valve() == 0


async def test_a_room_that_gets_too_cold_stops_it(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await _measuring(hass, freezer, window_detection=False)
    hass.states.async_set("sensor.room_temp", "16.9")
    await tick(hass, freezer)
    assert entry.runtime_data.rooms[room_id].dead_band_test is None
    assert home.valve() > 0


async def test_unloading_during_the_test_leaves_frost_protection(
    hass: HomeAssistant, freezer
) -> None:
    entry, _, _ = await _measuring(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert_frost(hass)


async def test_a_room_that_is_only_recorded_cannot_be_measured(
    hass: HomeAssistant, freezer
) -> None:
    _, _, home = await setup(hass)
    await tick(hass, freezer)
    with pytest.raises(ServiceValidationError):
        await _press(hass)
    assert home.calls == []


async def test_the_opening_stays_within_the_limits(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(
        hass, learn_only=False, valve_min_opening=20, valve_max_opening=60
    )
    room = entry.runtime_data.rooms[room_id]
    assert room.valve_for(0) == 0  # shut stays possible
    assert room.valve_for(1) == 20
    assert room.valve_for(100) == 60
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    assert home.valve() == 60
    assert room._full_since is not None  # as far open as it may go counts as fully open
    hass.states.async_set("sensor.room_temp", "11.0")
    await tick(hass, freezer)
    assert home.valve() == 100  # frost protection ignores the limit


async def test_the_wait_comes_from_the_rooms_settings(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await _measuring(hass, freezer, dead_band_step_minutes=45)
    room = entry.runtime_data.rooms[room_id]
    assert "every 45 minutes" in _message(hass, room_id)
    openings = []
    for _ in range(180):
        hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
        await tick(hass, freezer)
        openings.append(home.valve())
    assert room.dead_band_test is not None
    assert 45 <= openings.count(1) <= 47
    assert 45 <= openings.count(2) <= 47


async def test_an_opening_the_valve_always_keeps(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False, valve_idle_opening=8)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 18.0)  # the room is at 20 °C
    await tick(hass, freezer)
    assert home.valve() == 8
    assert hass.states.get(CLIMATE).attributes["hvac_action"] == "idle"
    assert room.valve_for(1) == 13  # heating still starts past the dead band
    await _set_target(hass, 22.0)
    await tick(hass, freezer)
    assert home.valve() > 13
    assert hass.states.get(CLIMATE).attributes["hvac_action"] == "heating"
    # An open window still shuts it, and measuring the dead band too.
    hass.states.async_set("binary_sensor.window", "on")
    await tick(hass, freezer)
    assert home.valve() == 0
    hass.states.async_set("binary_sensor.window", "off")
    await tick(hass, freezer)
    await _press(hass)
    assert home.valve() == 0


async def test_the_smallest_openings_go_together(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(
        hass, learn_only=False, valve_idle_opening=25, valve_min_opening=20
    )
    room = entry.runtime_data.rooms[room_id]
    assert (room.valve_for(0), room.valve_for(1), room.valve_for(100)) == (25, 25, 100)
