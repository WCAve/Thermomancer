"""Room health: which problems to raise as Repairs issues. Pure Python, no HA imports."""

from __future__ import annotations

from dataclasses import dataclass

# Model drift: the last day's 3-hour error against what the model managed when it was
# validated. Raise above the threshold, clear below 80% of it (so it doesn't flap).
DRIFT_MIN_SCORED = 48
DRIFT_FLOOR = 0.4  # °C
DRIFT_FACTOR = 2.0
DRIFT_CLEAR = 0.8
# A TRV or valve entity unavailable this long is a problem.
DEVICE_MISSING_MINUTES = 30
# Valve writes failing for this many minutes in a row is a problem.
WRITE_FAIL_MINUTES = 5
# Held at the frost backstop, the TRV must read at least this far above its setpoint,
# or it may open the valve by itself.
TRV_MARGIN = 2.0

ISSUE_DRIFT = "model_drift"
ISSUE_SENSOR = "sensor_stale"
ISSUE_TRV = "trv_unavailable"
ISSUE_WRITES = "valve_writes_failing"
ISSUE_OFFSET = "trv_offset"
ISSUE_EXTERNAL = "trv_external_sensor"
ISSUE_READS_LOW = "trv_reads_low"
ISSUE_AIRCO_UNAVAILABLE = "airco_unavailable"
ISSUE_AIRCO_SIGNALS = "airco_signals"
ISSUE_AIRCO_DEFROST = "airco_defrost_stuck"
ISSUE_OUT_OF_REACH = "target_out_of_reach"
# The valve fully open for this long with the room still this far below its target:
# the radiator can't deliver more.
OUT_OF_REACH_MINUTES = 180
OUT_OF_REACH_MARGIN = 0.3
# The air conditioner's sensors disagreeing, or a defrost that never ends, this long.
AIRCO_CONFLICT_MINUTES = 10
AIRCO_DEFROST_MINUTES = 90
# Issues with a Fix button that changes a TRV setting.
TRV_SETTING_ISSUES = (ISSUE_OFFSET, ISSUE_EXTERNAL)


@dataclass(frozen=True)
class HealthInput:
    """What the health check looks at for one room."""

    model_usable: bool
    validated_rmse_3h: float | None  # from the model's own validation
    recent_rmse_3h: float | None  # shadow scores of the last 24 hours
    recent_scored_3h: int
    room_stale: bool
    trv_missing_minutes: float
    write_failures: int = 0  # minutes in a row a valve write failed
    write_error: str | None = None
    # TRV settings that fight the frost backstop; None when not known or not relevant.
    trv_offset: float | None = None
    trv_external_sensor: bool = False
    # While held at the frost backstop: the TRV's own reading and its setpoint.
    trv_reading: float | None = None
    trv_setpoint: float | None = None
    # Minutes in a row the air conditioner has been unavailable, its compressor and its
    # mode or power have disagreed, or its defrost sensor has been on.
    airco_unavailable_minutes: float = 0.0
    airco_conflict_minutes: float = 0.0
    airco_defrost_minutes: float = 0.0
    # Minutes in a row heating control has had the valve fully open with the room still
    # OUT_OF_REACH_MARGIN below its target, and those two temperatures now.
    full_valve_short_minutes: float = 0.0
    target: float | None = None
    room_temperature: float | None = None


def drift_threshold(validated_rmse_3h: float | None) -> float:
    """3-hour error above which a room's model counts as drifted."""
    base = validated_rmse_3h if validated_rmse_3h is not None else DRIFT_FLOOR / DRIFT_FACTOR
    return max(DRIFT_FLOOR, DRIFT_FACTOR * base)


def evaluate(h: HealthInput, active: set[str]) -> dict[str, dict[str, str]]:
    """Issues that should be open now, with their placeholders.

    `active` is the set open before, used to clear drift only well below its threshold.
    """
    issues: dict[str, dict[str, str]] = {}
    if h.model_usable and h.recent_rmse_3h is not None and h.recent_scored_3h >= DRIFT_MIN_SCORED:
        threshold = drift_threshold(h.validated_rmse_3h)
        limit = threshold * DRIFT_CLEAR if ISSUE_DRIFT in active else threshold
        if h.recent_rmse_3h > limit:
            issues[ISSUE_DRIFT] = {
                "error": f"{h.recent_rmse_3h:.2f}",
                "threshold": f"{threshold:.2f}",
            }
    if h.room_stale:
        issues[ISSUE_SENSOR] = {}
    if h.trv_missing_minutes >= DEVICE_MISSING_MINUTES:
        issues[ISSUE_TRV] = {"minutes": f"{h.trv_missing_minutes:.0f}"}
    if h.write_failures >= WRITE_FAIL_MINUTES:
        issues[ISSUE_WRITES] = {
            "minutes": str(h.write_failures),
            "error": h.write_error or "no reason given",
        }
    if h.trv_offset is not None and abs(h.trv_offset) >= 0.05:
        issues[ISSUE_OFFSET] = {"offset": f"{h.trv_offset:g}"}
    if h.trv_external_sensor:
        issues[ISSUE_EXTERNAL] = {}
    if (
        h.trv_reading is not None
        and h.trv_setpoint is not None
        and h.trv_reading < h.trv_setpoint + TRV_MARGIN
    ):
        issues[ISSUE_READS_LOW] = {
            "reading": f"{h.trv_reading:g}",
            "setpoint": f"{h.trv_setpoint:g}",
        }
    if h.airco_unavailable_minutes >= DEVICE_MISSING_MINUTES:
        issues[ISSUE_AIRCO_UNAVAILABLE] = {"minutes": f"{h.airco_unavailable_minutes:.0f}"}
    if h.airco_conflict_minutes >= AIRCO_CONFLICT_MINUTES:
        issues[ISSUE_AIRCO_SIGNALS] = {"minutes": f"{h.airco_conflict_minutes:.0f}"}
    if h.airco_defrost_minutes >= AIRCO_DEFROST_MINUTES:
        issues[ISSUE_AIRCO_DEFROST] = {"minutes": f"{h.airco_defrost_minutes:.0f}"}
    if (
        h.full_valve_short_minutes >= OUT_OF_REACH_MINUTES
        and h.target is not None
        and h.room_temperature is not None
    ):
        issues[ISSUE_OUT_OF_REACH] = {
            "hours": f"{h.full_valve_short_minutes / 60:.0f}",
            "target": f"{h.target:g}",
            "temperature": f"{h.room_temperature:.1f}",
        }
    return issues
