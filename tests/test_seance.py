"""Tests for the séance planner (pure logic)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

from custom_components.thermomancer.seance import (
    LEVEL_REGIME,
    LEVELS,
    Phase,
    Reason,
    SeancePlanner,
    SeanceSettings,
)

T0 = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def planner(
    hours: float = 8, seed: int = 1, shortfall: dict[str, float] | None = None
) -> SeancePlanner:
    return SeancePlanner(
        SeanceSettings(
            back_by=T0 + timedelta(hours=hours),
            return_temperature=21.0,
            comfort_min=17.0,
            comfort_max=24.0,
            recovery_lead=timedelta(hours=3),
            shortfall=shortfall or {},
        ),
        started=T0,
        seed=seed,
    )


def test_experiments_vary_the_valve() -> None:
    p = planner()
    levels = set()
    for minute in range(0, 5 * 60):
        d = p.decide(T0 + timedelta(minutes=minute), room=20.0)
        assert d.phase is Phase.EXPERIMENTING
        assert d.reason is Reason.EXPERIMENT
        assert d.valve in LEVELS
        levels.add(d.valve)
    assert len(levels) >= 3


def test_steps_never_run_into_recovery() -> None:
    p = planner()
    for minute in range(0, 5 * 60):
        p.decide(T0 + timedelta(minutes=minute), room=20.0)
        assert p.current_step is not None
        assert p.current_step.until <= p.recovery_start


def test_comfort_band_overrides_experiment() -> None:
    p = planner()
    assert p.decide(T0, room=24.2).valve == 0
    assert p.decide(T0, room=24.2).reason is Reason.TOO_WARM
    assert p.decide(T0, room=16.5).valve == 100
    assert p.decide(T0, room=16.5).reason is Reason.TOO_COLD


def test_comfort_band_has_a_margin() -> None:
    """Near the edge the valve doesn't flip every minute with sensor noise."""
    p = planner()
    assert p.decide(T0, room=24.0).reason is Reason.TOO_WARM
    assert p.decide(T0, room=23.9).reason is Reason.TOO_WARM  # still too close
    assert p.decide(T0, room=24.0).reason is Reason.TOO_WARM
    assert p.decide(T0, room=23.6).reason is Reason.EXPERIMENT  # well back inside


def test_window_closes_valve() -> None:
    p = planner()
    d = p.decide(T0, room=16.0, window_open=True)
    assert d.valve == 0
    assert d.reason is Reason.WINDOW_OPEN


def test_recovery_then_finish() -> None:
    p = planner()
    t = p.recovery_start + timedelta(minutes=1)
    d = p.decide(t, room=19.0)
    assert (d.phase, d.valve, d.reason) == (Phase.RECOVERING, 100, Reason.RECOVERY)
    d = p.decide(t + timedelta(minutes=30), room=21.0)
    assert d.phase is Phase.FINISHED
    # Once finished, it stays finished.
    assert p.decide(t + timedelta(minutes=31), room=18.0).phase is Phase.FINISHED


def test_a_warm_room_keeps_experimenting_past_the_reheat_time() -> None:
    """At the reheat time the room is still above the return temperature: no reheat."""
    p = planner()
    t = p.recovery_start + timedelta(minutes=1)
    d = p.decide(t, room=22.5)
    assert d.phase is Phase.EXPERIMENTING
    assert p.extended
    assert p.current_step is not None
    assert p.current_step.until > p.recovery_start  # steps may now run until back-by
    assert p.current_step.until <= p.settings.back_by
    # Once it cools to the return temperature, the séance is done.
    d = p.decide(t + timedelta(minutes=40), room=21.1)
    assert d.phase is Phase.FINISHED


def test_a_room_cold_at_the_reheat_time_still_reheats() -> None:
    p = planner()
    d = p.decide(p.recovery_start + timedelta(minutes=1), room=20.0)
    assert (d.phase, d.valve) == (Phase.RECOVERING, 100)
    assert not p.extended


def test_finishes_at_back_by_even_if_cold() -> None:
    p = planner()
    d = p.decide(T0 + timedelta(hours=8), room=18.0)
    assert d.phase is Phase.FINISHED


def test_warm_room_only_gets_low_steps() -> None:
    for seed in range(20):
        p = planner(seed=seed)
        d = p.decide(T0, room=23.8)
        assert d.valve <= 20


def _minutes_per_regime(p: SeancePlanner, minutes: int) -> Counter:
    spent: Counter = Counter()
    for minute in range(minutes):
        d = p.decide(T0 + timedelta(minutes=minute), room=20.0)
        if d.reason is Reason.EXPERIMENT:
            spent[LEVEL_REGIME[d.valve]] += 1
    return spent


def test_steps_go_to_missing_data() -> None:
    """Over many séances, a regime that's short gets most of the experiment time."""
    targeted: Counter = Counter()
    plain: Counter = Counter()
    for seed in range(40):
        targeted += _minutes_per_regime(
            planner(hours=12, seed=seed, shortfall={"valve_closed": 6.0}), 9 * 60
        )
        plain += _minutes_per_regime(planner(hours=12, seed=seed), 9 * 60)
    share = targeted["valve_closed"] / sum(targeted.values())
    assert share > 0.5
    assert share > 2 * plain["valve_closed"] / sum(plain.values())


def test_targeting_stops_once_made_up() -> None:
    p = planner(hours=12, seed=3, shortfall={"valve_closed": 1.0})
    _minutes_per_regime(p, 9 * 60)
    assert "valve_closed" not in p.remaining


def test_aimed_steps_last_long_enough_to_count() -> None:
    """Every aimed step not cut short by the reheat lasts at least 45 minutes."""
    for seed in range(20):
        p = planner(hours=12, seed=seed, shortfall={"valve_closed": 6.0, "full_heat": 4.0})
        starts: dict[int, datetime] = {}
        for minute in range(9 * 60):
            now = T0 + timedelta(minutes=minute)
            p.decide(now, room=20.0)
            step = p.current_step
            starts.setdefault(id(step), now)
            if step.target is not None and step.until < p.recovery_start:
                assert step.until - starts[id(step)] >= timedelta(minutes=45)


def test_no_shortfall_means_no_targets() -> None:
    p = planner(hours=12, seed=2)
    for minute in range(9 * 60):
        p.decide(T0 + timedelta(minutes=minute), room=20.0)
        assert p.current_step.target is None


def test_comfort_band_beats_targeting() -> None:
    """A room near its maximum never gets a heating step, however short full heat is."""
    p = planner(hours=12, seed=4, shortfall={"full_heat": 4.0})
    for minute in range(9 * 60):
        p.decide(T0 + timedelta(minutes=minute), room=23.8)
        assert p.current_step.level <= 20


def test_experiments_look_closely_at_small_openings() -> None:
    assert all(level in (0, 100) or level <= 30 for level in LEVELS)
    assert len([level for level in LEVELS if 0 < level <= 30]) >= 8
