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

ISSUE_DRIFT = "model_drift"
ISSUE_SENSOR = "sensor_stale"
ISSUE_TRV = "trv_unavailable"


@dataclass(frozen=True)
class HealthInput:
    """What the health check looks at for one room."""

    model_usable: bool
    validated_rmse_3h: float | None  # from the model's own validation
    recent_rmse_3h: float | None  # shadow scores of the last 24 hours
    recent_scored_3h: int
    room_stale: bool
    trv_missing_minutes: float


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
    return issues
