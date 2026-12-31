"""Tests for the room health rules."""

from __future__ import annotations

from dataclasses import replace

from custom_components.thermomancer.health import (
    ISSUE_EXTERNAL,
    ISSUE_OFFSET,
    ISSUE_READS_LOW,
    ISSUE_SENSOR,
    ISSUE_TRV,
    ISSUE_WRITES,
    HealthInput,
    evaluate,
)

OK = HealthInput(
    room_stale=False,
    trv_missing_minutes=0,
)


def test_healthy() -> None:
    assert evaluate(OK) == {}


def test_sensor_and_trv() -> None:
    stale = HealthInput(**{**OK.__dict__, "room_stale": True, "trv_missing_minutes": 45})
    issues = evaluate(stale)
    assert ISSUE_SENSOR in issues
    assert issues[ISSUE_TRV] == {"minutes": "45"}
    brief = HealthInput(**{**OK.__dict__, "trv_missing_minutes": 10})
    assert ISSUE_TRV not in evaluate(brief)


def test_failing_writes_after_five_minutes() -> None:
    assert ISSUE_WRITES not in evaluate(replace(OK, write_failures=4, write_error="x"))
    issues = evaluate(replace(OK, write_failures=5, write_error="timeout"))
    assert issues[ISSUE_WRITES] == {"minutes": "5", "error": "timeout"}


def test_trv_offset() -> None:
    assert ISSUE_OFFSET not in evaluate(replace(OK, trv_offset=0.0))
    assert ISSUE_OFFSET not in evaluate(replace(OK, trv_offset=None))
    assert evaluate(replace(OK, trv_offset=-12.8))[ISSUE_OFFSET] == {"offset": "-12.8"}


def test_external_sensor() -> None:
    assert ISSUE_EXTERNAL in evaluate(replace(OK, trv_external_sensor=True))


def test_trv_reading_near_the_backstop() -> None:
    near = replace(OK, trv_reading=8.5, trv_setpoint=7.0)
    assert evaluate(near)[ISSUE_READS_LOW] == {"reading": "8.5", "setpoint": "7"}
    assert ISSUE_READS_LOW not in evaluate(replace(near, trv_reading=9.0))
    assert ISSUE_READS_LOW not in evaluate(replace(near, trv_reading=None))


def test_target_out_of_reach() -> None:
    from custom_components.thermomancer.health import ISSUE_OUT_OF_REACH

    base = {
        "room_stale": False,
        "trv_missing_minutes": 0,
        "target": 22.0,
        "room_temperature": 21.2,
    }
    assert ISSUE_OUT_OF_REACH not in evaluate(HealthInput(**base, full_valve_short_minutes=179))
    issue = evaluate(HealthInput(**base, full_valve_short_minutes=181))[ISSUE_OUT_OF_REACH]
    assert issue == {"hours": "3", "target": "22", "temperature": "21.2"}
