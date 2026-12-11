"""Tests for the room health rules."""

from __future__ import annotations

from custom_components.thermomancer.health import (
    ISSUE_DRIFT,
    ISSUE_SENSOR,
    ISSUE_TRV,
    HealthInput,
    drift_threshold,
    evaluate,
)

OK = HealthInput(
    model_usable=True,
    validated_rmse_3h=0.2,
    recent_rmse_3h=0.25,
    recent_scored_3h=100,
    room_stale=False,
    trv_missing_minutes=0,
)


def test_healthy() -> None:
    assert evaluate(OK, set()) == {}


def test_drift_with_hysteresis() -> None:
    assert drift_threshold(0.2) == 0.4
    assert drift_threshold(0.3) == 0.6
    assert drift_threshold(None) == 0.4
    bad = HealthInput(**{**OK.__dict__, "recent_rmse_3h": 0.45})
    assert evaluate(bad, set())[ISSUE_DRIFT] == {"error": "0.45", "threshold": "0.40"}
    # Back to 0.35: below the threshold but not below 80% of it, so it stays open.
    middle = HealthInput(**{**OK.__dict__, "recent_rmse_3h": 0.35})
    assert ISSUE_DRIFT in evaluate(middle, {ISSUE_DRIFT})
    assert ISSUE_DRIFT not in evaluate(middle, set())
    assert ISSUE_DRIFT not in evaluate(OK, {ISSUE_DRIFT})


def test_drift_needs_enough_scores_and_a_model() -> None:
    few = HealthInput(**{**OK.__dict__, "recent_rmse_3h": 1.0, "recent_scored_3h": 10})
    assert evaluate(few, set()) == {}
    none = HealthInput(**{**OK.__dict__, "recent_rmse_3h": 1.0, "model_usable": False})
    assert evaluate(none, set()) == {}


def test_sensor_and_trv() -> None:
    stale = HealthInput(**{**OK.__dict__, "room_stale": True, "trv_missing_minutes": 45})
    issues = evaluate(stale, set())
    assert ISSUE_SENSOR in issues
    assert issues[ISSUE_TRV] == {"minutes": "45"}
    brief = HealthInput(**{**OK.__dict__, "trv_missing_minutes": 10})
    assert ISSUE_TRV not in evaluate(brief, set())
