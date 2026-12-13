"""Tests for the room health rules."""

from __future__ import annotations

from dataclasses import replace

from custom_components.thermomancer.health import (
    ISSUE_DRIFT,
    ISSUE_EXTERNAL,
    ISSUE_OFFSET,
    ISSUE_READS_LOW,
    ISSUE_SENSOR,
    ISSUE_TRV,
    ISSUE_WRITES,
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


def test_failing_writes_after_five_minutes() -> None:
    assert ISSUE_WRITES not in evaluate(replace(OK, write_failures=4, write_error="x"), set())
    issues = evaluate(replace(OK, write_failures=5, write_error="timeout"), set())
    assert issues[ISSUE_WRITES] == {"minutes": "5", "error": "timeout"}


def test_trv_offset() -> None:
    assert ISSUE_OFFSET not in evaluate(replace(OK, trv_offset=0.0), set())
    assert ISSUE_OFFSET not in evaluate(replace(OK, trv_offset=None), set())
    assert evaluate(replace(OK, trv_offset=-12.8), set())[ISSUE_OFFSET] == {"offset": "-12.8"}


def test_external_sensor() -> None:
    assert ISSUE_EXTERNAL in evaluate(replace(OK, trv_external_sensor=True), set())


def test_trv_reading_near_the_backstop() -> None:
    near = replace(OK, trv_reading=8.5, trv_setpoint=7.0)
    assert evaluate(near, set())[ISSUE_READS_LOW] == {"reading": "8.5", "setpoint": "7"}
    assert ISSUE_READS_LOW not in evaluate(replace(near, trv_reading=9.0), set())
    assert ISSUE_READS_LOW not in evaluate(replace(near, trv_reading=None), set())


def test_target_out_of_reach() -> None:
    from custom_components.thermomancer.health import ISSUE_OUT_OF_REACH

    base = {
        "model_usable": False,
        "validated_rmse_3h": None,
        "recent_rmse_3h": None,
        "recent_scored_3h": 0,
        "room_stale": False,
        "trv_missing_minutes": 0,
        "target": 22.0,
        "room_temperature": 21.2,
    }
    assert ISSUE_OUT_OF_REACH not in evaluate(
        HealthInput(**base, full_valve_short_minutes=179), set()
    )
    issue = evaluate(HealthInput(**base, full_valve_short_minutes=181), set())[ISSUE_OUT_OF_REACH]
    assert issue == {"hours": "3", "target": "22", "temperature": "21.2"}
