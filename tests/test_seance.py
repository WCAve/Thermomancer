"""Tests for the séance planner (pure logic): the opening, cool-down and warm-up tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise

from custom_components.thermomancer.seance import (
    OPENING_FIRST,
    OPENING_HOLD,
    OPENING_LAST,
    OPENING_STEP,
    Phase,
    Reason,
    SeancePlanner,
    SeanceSettings,
    SeanceTest,
    regime_of,
)

T0 = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def planner(
    hours: float = 11,
    measure_opening: bool = True,
    shortfall: dict[str, float] | None = None,
    warmup_rate: float | None = None,
    warmup_delay: timedelta | None = None,
) -> SeancePlanner:
    return SeancePlanner(
        SeanceSettings(
            back_by=T0 + timedelta(hours=hours),
            return_temperature=21.0,
            comfort_min=17.0,
            comfort_max=24.0,
            recovery_lead=timedelta(hours=3),
            shortfall=shortfall or {},
            measure_opening=measure_opening,
            warmup_rate=warmup_rate,
            warmup_delay=warmup_delay,
        ),
        started=T0,
    )


class Radiator:
    """A valve that passes nothing up to `dead` percent, and a TRV reading that rises
    once it does."""

    def __init__(self, dead: float, room: float = 20.0) -> None:
        self.dead = dead
        self.room = room
        self.reading = room + 1.0

    def minute(self, valve: float) -> float:
        target = self.room + (12.0 if valve > self.dead else 1.0)
        self.reading += (target - self.reading) * 0.08
        return self.reading


def run_opening(p: SeancePlanner, radiator: Radiator, minutes: int = 600) -> list[int]:
    valves = []
    for m in range(minutes):
        now = T0 + timedelta(minutes=m)
        d = p.decide(now, radiator.room, radiator=radiator.reading, outdoor=7.0)
        radiator.minute(d.valve)
        valves.append(d.valve)
        if p.test is not SeanceTest.OPENING:
            break
    return valves


def test_the_opening_test_finds_where_the_valve_gives_heat() -> None:
    p = planner()
    assert p.test is SeanceTest.OPENING
    valves = run_opening(p, Radiator(dead=14))
    assert p.test is SeanceTest.COOLDOWN
    assert p.results["opening_found"] is True
    # Heat comes through at 16%: the dead band is the step below it.
    assert p.results["dead_band"] == 14
    steps = sorted({v for v in valves if v})
    assert steps[0] == OPENING_FIRST
    assert all(b - a == OPENING_STEP for a, b in pairwise(steps))


def test_the_valve_is_shut_until_the_radiator_settles() -> None:
    p = planner()
    radiator = Radiator(dead=20)
    radiator.reading = 32.0  # still hot from earlier heating
    valves = run_opening(p, radiator)
    first_open = next(i for i, v in enumerate(valves) if v)
    assert first_open >= 15
    assert p.results["dead_band"] == 20


def test_a_reading_that_never_rises_gives_no_dead_band() -> None:
    p = planner()
    radiator = Radiator(dead=100)  # a TRV that can't see the radiator
    run_opening(p, radiator, minutes=1000)
    assert p.results["opening_found"] is False
    assert p.results["dead_band"] is None
    assert max(run_opening(planner(), Radiator(dead=100), minutes=1000)) == OPENING_LAST


def test_each_opening_step_is_held() -> None:
    p = planner()
    valves = run_opening(p, Radiator(dead=30))
    held = [valves.count(level) for level in range(OPENING_FIRST, 30, OPENING_STEP)]
    assert min(held) >= int(OPENING_HOLD.total_seconds() // 60)


def test_no_opening_test_when_measured_or_short() -> None:
    assert planner(measure_opening=False).test is SeanceTest.COOLDOWN
    assert planner(hours=5).test is SeanceTest.COOLDOWN  # 2 hours before the reheat: too short


def test_a_warm_room_stops_the_opening_test() -> None:
    p = planner()
    d = p.decide(T0, 23.6, radiator=22.0)
    assert p.test is SeanceTest.COOLDOWN
    assert d.valve == 0
    assert "dead_band" not in p.results


def test_cooldown_keeps_the_valve_shut_and_measures_the_room() -> None:
    p = planner(measure_opening=False)
    room = 21.5
    for m in range(9 * 60):
        now = T0 + timedelta(minutes=m)
        d = p.decide(now, room, outdoor=7.0)
        if p.phase is not Phase.EXPERIMENTING:
            break
        assert d.valve == 0
        room = 7.0 + (room - 7.0) * (1 - 1 / (40 * 60))  # time constant 40 h
    assert p.phase is Phase.RECOVERING
    assert 30 <= p.results["cool_tau_h"] <= 50


def test_the_reheat_measures_the_warm_up() -> None:
    p = planner(measure_opening=False)
    room = 19.0
    finished = None
    for m in range(11 * 60 + 1):
        now = T0 + timedelta(minutes=m)
        d = p.decide(now, room, outdoor=7.0)
        if d.phase is Phase.FINISHED:
            finished = m
            break
        if d.valve == 100 and m >= 8 * 60 + 20:  # 20 minutes' delay, then 1 °C/h
            room += 1 / 60
    assert finished is not None
    assert 0.8 <= p.results["warmup_rate"] <= 1.2
    # The delay runs until the room is 0.2 °C up: 20 minutes, then 12 more.
    assert 25 <= p.results["warmup_delay_min"] <= 40


def test_a_known_warm_up_starts_the_reheat_as_late_as_it_can() -> None:
    p = planner(measure_opening=False, warmup_rate=2.0, warmup_delay=timedelta(minutes=10))
    # 1 °C below the return temperature: 0.5 h x 1.25 + 10 + 15 minutes before back-by.
    for m in range(11 * 60):
        now = T0 + timedelta(minutes=m)
        d = p.decide(now, 20.0)
        if d.reason is Reason.RECOVERY:
            break
    left = T0 + timedelta(hours=11) - now
    assert timedelta(minutes=55) <= left <= timedelta(minutes=65)


def test_recovery_then_finish() -> None:
    p = planner(hours=8, measure_opening=False)
    d = p.decide(T0 + timedelta(hours=5, minutes=1), 19.0)
    assert d.phase is Phase.RECOVERING and d.valve == 100
    d = p.decide(T0 + timedelta(hours=6), 21.1)
    assert d.phase is Phase.FINISHED


def test_a_warm_room_keeps_cooling_past_the_reheat_time() -> None:
    p = planner(hours=8, measure_opening=False)
    d = p.decide(T0 + timedelta(hours=5, minutes=1), 22.5)
    assert d.phase is Phase.EXPERIMENTING and d.valve == 0
    assert p.extended
    d = p.decide(T0 + timedelta(hours=6), 21.1)
    assert d.phase is Phase.FINISHED


def test_an_unfinished_opening_test_gives_no_answer() -> None:
    p = planner(hours=6.5)  # 3.5 h before the reheat: enough to start, not to finish
    radiator = Radiator(dead=100)
    for m in range(int(3.5 * 60) + 2):
        now = T0 + timedelta(minutes=m)
        p.decide(now, 20.0, radiator=radiator.reading)
        radiator.minute(0)
    assert p.phase is Phase.RECOVERING
    assert "dead_band" not in p.results


def test_finishes_at_back_by_even_if_cold() -> None:
    p = planner(hours=8, measure_opening=False)
    d = p.decide(T0 + timedelta(hours=8), 18.0)
    assert d.phase is Phase.FINISHED and d.reason is Reason.DONE


def test_comfort_band_overrides_the_tests() -> None:
    p = planner(measure_opening=False)
    assert p.decide(T0, 16.5).valve == 100
    assert p.decide(T0 + timedelta(minutes=1), 17.1).valve == 100  # within the margin
    assert p.decide(T0 + timedelta(minutes=2), 17.4).valve == 0
    assert p.decide(T0 + timedelta(minutes=3), 24.2).reason is Reason.TOO_WARM


def test_window_closes_valve() -> None:
    p = planner()
    d = p.decide(T0, 20.0, window_open=True, radiator=21.0)
    assert d.valve == 0 and d.reason is Reason.WINDOW_OPEN


def test_what_the_seance_collects_counts_against_the_shortfall() -> None:
    p = planner(measure_opening=False, shortfall={"valve_closed": 1.0, "full_heat": 2.0})
    for m in range(30):
        p.decide(T0 + timedelta(minutes=m), 21.5)
    assert abs(p.remaining["valve_closed"] - 0.5) < 0.02
    assert p.remaining["full_heat"] == 2.0
    assert regime_of(0) == "valve_closed"
    assert regime_of(16) == "part_open"
    assert regime_of(100) == "full_heat"
