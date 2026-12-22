"""Guided séances: an outside instruction chooses the valve, within every limit."""

from __future__ import annotations

from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.const import DOMAIN
from custom_components.thermomancer.seance import Phase, Reason, SeanceTest

from .test_room import assert_frost, setup, start, tick
from .test_seance import T0, Radiator, planner

CLIMATE = "climate.woonkamer"
HOLD = timedelta(minutes=20)


def at(minutes: float):
    return T0 + timedelta(minutes=minutes)


# ------------------------------------------------------------------ pure logic


def test_an_instruction_holds_then_expires_into_the_scripted_tests() -> None:
    p = planner(measure_opening=False)
    assert p.guide(T0, 16, HOLD, "try 16") is None
    d = p.decide(T0, 20.0)
    assert (d.valve, d.reason, p.test) == (16, Reason.GUIDED, SeanceTest.GUIDED)
    assert p.decide(at(19), 20.0).valve == 16
    d = p.decide(at(20), 20.0)
    assert (d.valve, d.reason, p.test) == (0, Reason.EXPERIMENT, SeanceTest.COOLDOWN)
    assert p.guidance is None


def test_a_new_instruction_replaces_the_last() -> None:
    p = planner(measure_opening=False)
    p.guide(T0, 30, HOLD)
    p.guide(at(5), 10, HOLD)
    assert p.decide(at(21), 20.0).valve == 10
    assert p.decide(at(25), 20.0).valve == 0


def test_an_interrupted_opening_test_starts_over() -> None:
    p = planner()
    for m in range(40):
        p.decide(at(m), 20.0, radiator=21.0)
    assert p.test is SeanceTest.OPENING and p._level > 0
    p.guide(at(40), 50, HOLD)
    p.guide(at(50), 50, HOLD)
    p.decide(at(50), 20.0, radiator=30.0)
    d = p.decide(at(70), 20.0, radiator=30.0)
    # Shut again until the radiator has settled, not on from where it was.
    assert p.test is SeanceTest.OPENING and d.valve == 0
    assert "dead_band" not in p.results


def test_an_interrupted_opening_test_is_dropped_when_it_no_longer_fits() -> None:
    p = planner(hours=6.5)
    p.decide(T0, 20.0, radiator=21.0)
    p.guide(at(10), 20, timedelta(minutes=60))
    p.decide(at(70), 20.0, radiator=25.0)
    assert p.test is SeanceTest.COOLDOWN


def test_the_limits_win_over_the_guide() -> None:
    p = planner(measure_opening=False)
    p.guide(T0, 60, HOLD)
    assert p.decide(T0, 24.1).reason is Reason.TOO_WARM
    assert p.decide(at(1), 24.1).valve == 0
    d = p.decide(at(2), 20.0, window_open=True)
    assert (d.valve, d.reason) == (0, Reason.WINDOW_OPEN)
    assert p.decide(at(3), 20.0).valve == 60
    p.guide(at(4), 0, HOLD)
    d = p.decide(at(4), 16.9)
    assert (d.valve, d.reason) == (100, Reason.TOO_COLD)


def test_the_reheat_starts_on_time_and_cannot_be_guided() -> None:
    p = planner(hours=8, measure_opening=False)  # the reheat is due after 5 hours
    assert p.guide(at(290), 0, HOLD) is None
    assert p.decide(at(299), 19.0).valve == 0
    d = p.decide(at(300), 19.0)
    assert (d.phase, d.valve, d.reason) == (Phase.RECOVERING, 100, Reason.RECOVERY)
    assert p.guidance is None
    assert p.guide(at(301), 0, HOLD) is not None
    assert p.decide(at(302), 19.0).valve == 100


def test_no_guiding_once_the_reheat_is_due() -> None:
    p = planner(hours=8, measure_opening=False)
    p.decide(at(299), 23.0)
    assert p.guide(at(300), 50, HOLD) is not None
    assert p.test is SeanceTest.COOLDOWN


@pytest.mark.parametrize(("valve", "minutes"), [(-1, 20), (101, 20), (10, 4), (10, 61)])
def test_instructions_out_of_range_are_refused(valve: int, minutes: int) -> None:
    p = planner()
    assert p.guide(T0, valve, timedelta(minutes=minutes)) is not None
    assert p.guidance is None and p.test is SeanceTest.OPENING


def test_a_guided_opening_does_not_count_as_cooling() -> None:
    p = planner(measure_opening=False)
    for m in range(180):
        p.decide(at(m), 22.0 - m / 180, outdoor=5.0)
    p.guide(at(180), 30, HOLD)
    p.decide(at(180), 21.0, outdoor=5.0)
    p.decide(at(200), 20.9, outdoor=5.0)
    p.decide(at(480), 20.5, outdoor=5.0)  # the reheat: cooled 4.7 h, but only from minute 200
    hours = 280 / 60
    assert p.results["cool_tau_h"] == pytest.approx(hours / 0.02548, rel=0.02)


def test_a_guide_can_halve_its_way_to_the_dead_band() -> None:
    p = planner()
    radiator = Radiator(dead=14)
    low, high, minute = 0, 40, 0
    while high - low > 2:
        valve = (low + high) // 2
        assert p.guide(at(minute), valve, HOLD) is None
        before = radiator.reading
        for _ in range(20):
            radiator.minute(p.decide(at(minute), 20.0, radiator=radiator.reading).valve)
            minute += 1
        if radiator.reading - before >= 1.0:
            high = valve
            p.guide(at(minute), 0, timedelta(minutes=60))
            for _ in range(60):
                radiator.minute(p.decide(at(minute), 20.0, radiator=radiator.reading).valve)
                minute += 1
        else:
            low = valve
    assert low <= 14 < high
    assert "dead_band" not in p.results  # only the opening test sets it


# -------------------------------------------------------------- Home Assistant


async def _call(hass: HomeAssistant, service: str, **data):
    out = await hass.services.async_call(
        DOMAIN, service, {"entity_id": CLIMATE, **data}, blocking=True, return_response=True
    )
    return out[CLIMATE]


@pytest.mark.parametrize("learn_only", [True, False])
async def test_guiding_moves_the_valve_and_reports_back(
    hass: HomeAssistant, freezer, learn_only: bool
) -> None:
    entry, room_id, home = await setup(hass, learn_only=learn_only)
    room = entry.runtime_data.rooms[room_id]
    await start(hass, hours=10)
    await tick(hass, freezer, 6)
    status = await _call(hass, "guide_seance", valve=17, hold_minutes=10, reason="see if it warms")
    assert home.valve() == 17  # at once, not at the next minute
    assert status["decided_by"] == "guided" and status["valve"] == 17
    assert status["guide"]["reason"] == "see if it warms"
    assert status["never_warmer_than"] == 24.0
    assert len(status["trace"]) >= 2 and status["trace"][-1]["room"] == 20.0
    attrs = hass.states.get("sensor.woonkamer_seance_phase").attributes
    assert attrs["test"] == "guided" and attrs["guide_reason"] == "see if it warms"
    await tick(hass, freezer, 5)
    assert home.valve() == 17
    assert room._conflicts == []  # its own writes aren't outside changes
    assert entry.runtime_data.pending == [] or entry.runtime_data.pending[-1].valve == 17
    await tick(hass, freezer, 6)
    status = await _call(hass, "seance_status")
    assert status["guide"] is None and status["test"] == "opening"
    assert home.valve() == 0


async def test_limits_win_in_home_assistant(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await start(hass, hours=10)
    await _call(hass, "guide_seance", valve=80, hold_minutes=60)
    hass.states.async_set("binary_sensor.window", "on")
    await tick(hass, freezer)
    assert home.valve() == 0
    assert (await _call(hass, "seance_status"))["decided_by"] == "window_open"
    hass.states.async_set("binary_sensor.window", "off")
    hass.states.async_set("sensor.room_temp", "24.5")
    await tick(hass, freezer)
    assert home.valve() == 0
    assert (await _call(hass, "seance_status"))["decided_by"] == "too_warm"


async def test_guiding_needs_a_running_seance(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await tick(hass, freezer)
    before = home.valve()
    with pytest.raises(ServiceValidationError, match="no séance is running"):
        await _call(hass, "guide_seance", valve=90, hold_minutes=20)
    assert home.valve() == before
    status = await _call(hass, "seance_status")
    assert status["phase"] == "off" and status["guide"] is None


async def test_bad_input_and_old_readings_are_refused(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await start(hass, hours=10)
    for bad in ({"valve": 101, "hold_minutes": 20}, {"valve": 10, "hold_minutes": 90}):
        with pytest.raises(vol.Invalid):
            await _call(hass, "guide_seance", **bad)
    freezer.tick(timedelta(minutes=5))  # the minute loop stalled
    with pytest.raises(ServiceValidationError, match="too old"):
        await _call(hass, "guide_seance", valve=90, hold_minutes=20)
    assert home.valve() == 0


async def test_unloading_during_a_guided_step_leaves_frost_protection(
    hass: HomeAssistant, freezer
) -> None:
    entry, _, _ = await setup(hass, learn_only=False)
    await start(hass, hours=10)
    await _call(hass, "guide_seance", valve=50, hold_minutes=60)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert_frost(hass)


async def test_a_resumed_seance_is_unguided_until_told_again(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    await start(hass, hours=10)
    await _call(hass, "guide_seance", valve=50, hold_minutes=60)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    for _ in range(5):
        await tick(hass, freezer)
    room = entry.runtime_data.rooms[room_id]
    assert room.planner is not None and room.planner.guidance is None
    assert room.back_by > dt_util.now()
    await _call(hass, "guide_seance", valve=22, hold_minutes=20)
    assert home.valve() == 22
