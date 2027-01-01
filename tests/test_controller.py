"""Tests for the schedule, PI controller, valve curve and safety rules."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from custom_components.thermomancer.controller import (
    SAFE_VALVE,
    PIController,
    SafetyInput,
    Schedule,
    ScheduleEntry,
    apply_safety,
)

MONDAY = datetime(2026, 12, 7, 12, 0)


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


def test_pi_controller() -> None:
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


# Slaapkamer warming up to 22 °C on 1 January 2027, every 5 minutes. It went on to 22.6 °C.
WARM_UP = (
    *(20.37, 20.42, 20.58, 20.76, 20.93, 21.06, 21.15, 21.22, 21.31, 21.37, 21.43, 21.52, 21.59),
    *(21.66, 21.73, 21.79, 21.85, 21.90, 21.94, 21.99, 22.04, 22.09, 22.14, 22.18, 22.23, 22.28),
)


def test_a_warm_up_does_not_add_to_the_heat_a_room_needs() -> None:
    pi = PIController(integral=13.0)
    heat = [pi.update(22.0, t, 0.2, 5) for t in WARM_UP]
    assert pi.integral < 18  # was 27.5
    assert heat[17] < 17  # at 21.9 °C; was 27.6
    assert heat[-1] == 0  # was 11.3


def test_a_room_that_stays_short_still_gets_more_heat() -> None:
    def after_two_hours(per_hour: float) -> float:
        pi = PIController(integral=10.0)
        for step in range(24):
            pi.update(21.0, 20.5 + per_hour * step / 12, 0.0, 5)
        return pi.integral

    assert after_two_hours(0.0) > 25
    assert after_two_hours(-0.1) > 25
    assert after_two_hours(0.05) > 20  # would take ten hours
    assert after_two_hours(0.2) < 13  # gets there by itself


def test_above_the_target_the_heat_a_room_needs_still_shrinks() -> None:
    pi = PIController(integral=40.0)
    for step in range(12):
        pi.update(21.0, 21.1 + step * 0.01, 0.0, 5)
    assert pi.integral < 38


# The same room that evening, from 20:55. The valve shut at 22.31 °C, 21 minutes after 22 °C.
EVENING = (
    *(20.98, 21.00, 21.11, 21.26, 21.42, 21.52, 21.64, 21.75, 21.85, 21.94),
    *(22.03, 22.11, 22.18, 22.25),
)


def test_the_valve_shuts_when_the_room_gets_to_its_target_and_still_rises() -> None:
    pi = PIController(integral=13.0)
    heat = [pi.update(22.0, t, 0.2, 5) for t in EVENING]
    assert all(h > 0 for h in heat[:10])
    assert heat[10:] == [0, 0, 0, 0]
    assert pi.coasting
    # It stops rising: a small flow holds it again, also just above the target.
    pi.integral = 15.0
    for _ in range(7):
        steady = pi.update(22.0, 22.02, 0.2, 5)
    assert steady > 0
    assert not pi.coasting


def test_one_step_of_a_coarse_sensor_does_not_shut_the_valve() -> None:
    pi = PIController(integral=30.0)
    for t in (*[20.9] * 7, *[21.0] * 7):
        assert pi.update(21.0, t, 0.0, 5) > 0


def test_the_heat_a_room_needs_shrinks_faster_than_it_grows() -> None:
    above, below = PIController(integral=40.0), PIController(integral=40.0)
    for _ in range(6):
        above.update(21.0, 21.1, 0.0, 5)
        below.update(21.0, 20.9, 0.0, 5)
    assert 40 - above.integral == pytest.approx(4 * (below.integral - 40))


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
    cooling = base | {"airco_cooling": True}
    assert apply_safety(55, SafetyInput(**cooling)) == (0.0, "airco_cooling")
    assert apply_safety(0, SafetyInput(**cooling | {"t_room": 11.0})) == (100.0, "frost")


def test_the_valve_curve_turns_heat_into_small_openings() -> None:
    from custom_components.thermomancer.controller import (
        DEFAULT_DEAD_BAND,
        valve_for_heat,
    )

    assert valve_for_heat(0) == 0
    assert valve_for_heat(100) == 100
    # Any heat at all starts past the dead band; half the heat a little further on.
    assert valve_for_heat(1) > DEFAULT_DEAD_BAND
    assert DEFAULT_DEAD_BAND < valve_for_heat(50) <= 25
    assert valve_for_heat(50, 20.0) > valve_for_heat(50)
