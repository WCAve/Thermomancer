"""Tests for shadow scoring on the simulated house."""

from __future__ import annotations

from custom_components.thermomancer.model import ModelFit, fit_room
from custom_components.thermomancer.shadow import ShadowScorer, ShadowStats, forecast

from .test_model import START, simulate


def _feed(scorer: ShadowScorer, rows, fit, known_valve: bool = True) -> int:
    closed = 0
    for r in rows:
        closed += scorer.add_minute(
            r.ts,
            r.t_room,
            r.t_radiator,
            r.t_outdoor,
            r.valve if known_valve else None,
            r.heat_power,
            r.window_open,
            fit,
        )
    return closed


def test_scores_full_model_with_known_valve() -> None:
    fit = fit_room(simulate(48, seed=3))
    scorer = ShadowScorer()
    rows = simulate(24, seed=4)
    closed = _feed(scorer, rows, fit)
    assert closed == 24 * 12 - 1
    stats = scorer.stats()
    assert stats.scored_3h > 200
    assert stats.rmse_3h is not None and stats.persistence_3h is not None
    assert stats.rmse_3h < 0.3 < stats.persistence_3h
    # Only a day scored: the gate needs a week.
    assert not stats.passed


def test_room_part_only_without_valve() -> None:
    fit = fit_room(simulate(48, seed=3))
    scorer = ShadowScorer()
    _feed(scorer, simulate(12, seed=5), fit, known_valve=False)
    stats = scorer.stats()
    assert stats.scored_1h > 0
    assert stats.rmse_1h is not None and stats.rmse_1h < 0.3


def test_nothing_scored_without_model() -> None:
    scorer = ShadowScorer()
    _feed(scorer, simulate(6), None)
    assert scorer.stats().scored_1h == 0
    assert len(scorer.buffer) > 0


def test_open_window_steps_are_skipped() -> None:
    fit = fit_room(simulate(48, seed=3))
    scorer = ShadowScorer()
    _feed(scorer, simulate(5, seed=6, window_minutes=(0, 300)), fit)
    assert scorer.stats().scored_1h == 0


def test_gap_resets_buffer() -> None:
    fit = fit_room(simulate(48, seed=3))
    scorer = ShadowScorer()
    rows = simulate(2, seed=7)
    later = simulate(0.5, seed=8, start=rows[-1].ts + 3600)
    _feed(scorer, rows + later, fit)
    assert len(scorer.buffer) <= 6


def test_errors_expire_and_round_trip() -> None:
    fit = fit_room(simulate(48, seed=3))
    scorer = ShadowScorer()
    _feed(scorer, simulate(8, seed=9), fit)
    n = len(scorer.errors)
    again = ShadowScorer.from_dict(scorer.as_dict())
    assert len(again.errors) == n
    # Ten days later, everything has expired.
    again._trim(scorer.errors[-1][0] + 10 * 86400)
    assert not again.errors


def test_gate() -> None:
    week = 7.5 * 86400
    good = ShadowStats(0.1, 0.2, 0.3, 0.8, 1500, 1500, 7.5, week)
    assert good.passed
    short = ShadowStats(0.1, 0.2, 0.3, 0.8, 1500, 1500, 3.0, 3 * 86400)
    assert not short.passed
    worse = ShadowStats(0.1, 0.25, 0.3, 0.2, 1500, 1500, 8.0, 8 * 86400)
    assert not worse.passed
    sparse = ShadowStats(0.1, 0.2, 0.3, 0.8, 2, 2, 7.5, week)
    assert not sparse.passed


def test_the_walls_follow_the_room_from_where_the_fit_left_them() -> None:
    scorer = ShadowScorer()
    step = int(START // 300)
    fit = ModelFit(status="fitted", fitted_at=1.0, wall=18.0, wall_step=step - 1)

    def run(steps: range, fit: ModelFit) -> None:
        for i in steps:
            for m in range(5):
                ts = (step + i) * 300 + 60 * m
                scorer.add_minute(ts, 21.0, 22.0, 5.0, 0.0, 0.0, False, fit)

    run(range(4), fit)
    assert scorer.wall is not None
    assert 18.0 < scorer.wall < 18.1
    # A newer fit knows better.
    run(range(4, 6), ModelFit(status="fitted", fitted_at=2.0, wall=20.0, wall_step=step + 3))
    assert 20.0 < scorer.wall < 20.1


def test_a_steady_week_of_scores_reaches_the_gate() -> None:
    """Scores every 5 minutes for a week reach seven days, without rounding."""
    scorer = ShadowScorer()
    t0 = 1_800_000_000.0
    for k in range(7 * 288 + 12):
        ts = t0 + k * 300 + 0.123
        scorer.errors.append((ts, 36, 20.0, 20.05, 20.3))
        scorer._trim(ts)
    stats = scorer.stats()
    assert stats.seconds >= 7 * 86400
    assert stats.passed


def test_two_scores_a_week_apart_do_not_pass() -> None:
    scorer = ShadowScorer()
    t0 = 1_800_000_000.0
    scorer.errors.extend([(t0, 36, 20.0, 20.1, 20.0), (t0 + 7 * 86400, 36, 20.0, 20.1, 20.3)])
    assert not scorer.stats().passed


def test_live_forecast_and_effort() -> None:
    fit = fit_room(simulate(48, seed=3))
    hot = forecast(fit, 18.0, 18.0, 1.0, 5.0, 0.0, 36)
    cold = forecast(fit, 18.0, 18.0, 0.0, 5.0, 0.0, 36)
    assert hot is not None and cold is not None and hot > 18.0 > cold
    scorer = ShadowScorer()
    _feed(scorer, simulate(2, seed=10), fit, known_valve=False)
    u = scorer.heating_effort(fit)
    assert u is not None and 0.0 <= u <= 1.0


def test_a_shower_the_model_does_not_know_is_not_scored() -> None:
    """A shower warms the bathroom by degrees; until the model knows showers, skip it."""
    from custom_components.thermomancer.model import ModelFit, fit_room

    from .test_model import simulate

    fit = fit_room(simulate(48, seed=3))
    assert fit.coefficients.get("s", 0.0) == 0

    def run(shower: bool, model) -> int:
        scorer = ShadowScorer()
        for m in range(4 * 60):
            ts = 1_800_000_000 + 60 * m
            scorer.add_minute(
                ts, 21.0, 25.0, 5.0, 20.0, 0.0, False, model, shower=shower and 60 <= m < 75
            )
        return sum(1 for e in scorer.errors if e[1] == 36)

    scored_without, scored_with = run(False, fit), run(True, fit)
    assert scored_with < scored_without
    knows = ModelFit(
        coefficients=fit.coefficients | {"s": 3.0},
        status="fitted",
        default_outdoor=fit.default_outdoor,
    )
    assert run(True, knows) == scored_without


def test_the_half_hour_after_a_shower_is_not_scored_either() -> None:
    """The bathroom stays warm after the water stops; replays starting then are skipped."""
    from custom_components.thermomancer.model import fit_room

    from .test_model import simulate

    fit = fit_room(simulate(48, seed=3))
    scorer = ShadowScorer()
    t0 = 1_800_000_000
    for m in range(4 * 60):
        scorer.add_minute(t0 + 60 * m, 21.0, 25.0, 5.0, 20.0, 0.0, False, fit, shower=60 <= m < 75)
    # 1-hour replays end an hour after they start: those starting within half an hour
    # of the shower's end (minute 75) end between minutes 135 and 165.
    ends = [(e[0] - t0) / 60 for e in scorer.errors if e[1] == 12]
    assert not [m for m in ends if 136 <= m <= 164]
    assert [m for m in ends if m >= 170]
