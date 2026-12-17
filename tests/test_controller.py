"""Tests for the schedule, planner, PI fallback and safety rules."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest

from custom_components.thermomancer.controller import (
    SAFE_VALVE,
    PIController,
    PlanInput,
    SafetyInput,
    Schedule,
    ScheduleEntry,
    apply_safety,
    plan,
    targets,
)
from custom_components.thermomancer.model import fit_room

from .test_model import TRUE, simulate

MONDAY = datetime(2026, 12, 7, 12, 0)
TEMPS = {"comfort": 21.0, "eco": 18.0, "away": 16.0}


def test_default_schedule() -> None:
    s = Schedule()
    assert s.preset_at(MONDAY.replace(hour=6, minute=59)) == "eco"
    assert s.preset_at(MONDAY.replace(hour=7)) == "comfort"
    assert s.preset_at(MONDAY.replace(hour=23, minute=30)) == "eco"
    assert s.next_change(MONDAY) == MONDAY.replace(hour=23)


def test_schedule_from_dict_and_weekdays() -> None:
    s = Schedule(
        [
            ScheduleEntry.from_dict({"days": ["mon", "tue"], "time": "08:00", "preset": "comfort"}),
            ScheduleEntry.from_dict({"days": "Tuesday", "time": "18:30", "preset": "away"}),
            ScheduleEntry.from_dict({"time": "22:00", "preset": "eco"}),
        ]
    )
    tuesday = MONDAY + timedelta(days=1)
    assert s.preset_at(tuesday.replace(hour=19)) == "away"
    assert s.preset_at(MONDAY.replace(hour=19)) == "comfort"
    # Wednesday has no morning entry: eco from Tuesday 22:00 carries on.
    assert s.preset_at(MONDAY + timedelta(days=2, hours=0)) == "eco"
    assert s.entries[1].as_dict() == {"days": ["tue"], "time": "18:30", "preset": "away"}
    with pytest.raises(ValueError):
        ScheduleEntry.from_dict({"time": "07:00", "preset": "party"})


@pytest.fixture(scope="module")
def fit():
    return fit_room(simulate(48, seed=3))


def test_plan_heats_ahead_of_schedule(fit) -> None:
    # Eco now, comfort from 2 hours ahead: the planner starts heating early.
    tgt = [18.0] * 24 + [21.0] * 48
    p = plan(fit, PlanInput(t_room=18.0, t_rad=18.5, t_out=5.0, p_kw=0.0, targets=tgt))
    # The simulated house needs about 6 hours to warm up: it starts at once.
    assert p.blocks[0] > 0
    assert p.temperatures[-1] > 20.0


def test_plan_closes_when_too_warm(fit) -> None:
    p = plan(fit, PlanInput(t_room=22.5, t_rad=23.0, t_out=5.0, p_kw=0.0, targets=[21.0] * 72))
    assert p.valve == 0


def test_closed_loop_on_true_house(fit) -> None:
    """Run the planner every 5 minutes against the true house for a day."""
    sched = Schedule()
    start = MONDAY.replace(hour=0)
    t_room, t_rad = 18.0, 18.0
    prev: tuple[float, ...] = ()
    errors, overshoot = [], 0.0
    for step in range(24 * 12):
        now = start + timedelta(minutes=5 * step)
        tgt = targets(now, lambda t: TEMPS[sched.preset_at(t)])
        p = plan(fit, PlanInput(t_room, t_rad, 5.0, 0.0, tgt, prev))
        prev = p.blocks
        u = p.blocks[0]
        for _ in range(5):  # true physics, minute by minute
            d_room = TRUE["a"] * (t_rad - t_room) + TRUE["b"] * (5.0 - t_room) + TRUE["d"]
            d_rad = TRUE["e"] * u - TRUE["f"] * (t_rad - t_room)
            t_room += d_room / 60
            t_rad += d_rad / 60
        target_now = TEMPS[sched.preset_at(now + timedelta(minutes=5))]
        # Judge the comfort period once it's been reached, up to the planned
        # cool-down ahead of the 23:00 switch to eco.
        if time(10, 0) <= now.time() <= time(20, 30):
            errors.append(t_room - target_now)
            overshoot = max(overshoot, t_room - target_now)
    rms = (sum(e * e for e in errors) / len(errors)) ** 0.5
    assert rms < 0.3
    assert overshoot < 0.5


def test_pi_fallback() -> None:
    pi = PIController()
    assert pi.update(21.0, 19.0, 0.0, 1) > 50
    pi = PIController()
    assert pi.update(21.0, 22.0, 0.0, 1) == 0
    # A warm PC means less valve.
    a = PIController().update(21.0, 20.5, 0.0, 1)
    b = PIController().update(21.0, 20.5, 0.3, 1)
    assert b < a
    # The integral builds up while below target.
    pi = PIController()
    first = pi.update(21.0, 20.8, 0.0, 1)
    for _ in range(120):
        last = pi.update(21.0, 20.8, 0.0, 1)
    assert last > first


def test_safety_rules() -> None:
    base = dict(t_room=20.0, room_stale=False, window_open=False, frost=12.0, hard_max=27.0)
    assert apply_safety(55, SafetyInput(**base)) == (55, None)
    assert apply_safety(55, SafetyInput(**base | {"window_open": True})) == (0.0, "window_open")
    assert apply_safety(55, SafetyInput(**base | {"room_stale": True})) == (
        SAFE_VALVE,
        "sensor_stale",
    )
    assert apply_safety(0, SafetyInput(**base | {"t_room": 11.0})) == (100.0, "frost")
    frost_and_window = base | {"t_room": 11.0, "window_open": True}
    assert apply_safety(0, SafetyInput(**frost_and_window)) == (100.0, "frost")
    assert apply_safety(80, SafetyInput(**base | {"t_room": 28.0})) == (0.0, "too_hot")


def test_the_valve_curve_turns_heat_into_small_openings() -> None:
    from custom_components.thermomancer.controller import (
        DEFAULT_CURVE_N,
        DEFAULT_DEAD_BAND,
        valve_for_heat,
    )

    assert valve_for_heat(0) == 0
    assert valve_for_heat(100) == 100
    # Any heat at all starts past the dead band; half the heat a little further on.
    assert valve_for_heat(1) > DEFAULT_DEAD_BAND
    assert DEFAULT_DEAD_BAND < valve_for_heat(50) <= 25
    assert valve_for_heat(50, 1.0, 0.0) == 50  # a straight valve stays straight
    assert valve_for_heat(50, DEFAULT_CURVE_N, 20.0) > valve_for_heat(50)  # measured band


def test_a_learned_curve_is_used_once_small_openings_are_known() -> None:
    from custom_components.thermomancer.controller import DEFAULT_CURVE_N, curve_from_fit
    from custom_components.thermomancer.model import ModelFit

    def fit(hours: float) -> ModelFit:
        return ModelFit(
            coefficients={"a": 0.1, "e": 10.0, "n": 3.0},
            status="fitted",
            coverage={"full_heat": 5.0, "valve_closed": 9.0, "part_open": hours},
        )

    assert curve_from_fit(None) == DEFAULT_CURVE_N
    assert curve_from_fit(fit(1.0), proven=True) == DEFAULT_CURVE_N
    assert curve_from_fit(fit(5.0), proven=True) == 3.0
    assert curve_from_fit(fit(5.0)) == DEFAULT_CURVE_N  # not through shadow mode yet
