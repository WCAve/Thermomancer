"""A room temperature from several sensors with weights. Pure Python, no HA imports.

A room can have more than one temperature sensor (one by the desk, one halfway, one
at the far end) with a weight each. Thermomancer works on their weighted average and
stores each sensor's readings separately, so a change of weights recalculates the whole
history instead of making the model start over.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

# Below this share of the total weight (sensors missing or silent), the weighted
# temperature says too little about the room and counts as unknown.
MIN_WEIGHT_SHARE = 0.5


class WeightsError(ValueError):
    """The weights text doesn't fit the sensors."""


def parse_weights(text: str | None, sensors: Sequence[str]) -> dict[str, float]:
    """Weights per sensor from text like "60, 30, 10" (in the sensors' order).

    Empty text: all sensors count equally. The numbers needn't add up to 100: they
    are scaled to shares of 1.
    """
    if not sensors:
        return {}
    if text is None or not text.strip():
        return {s: 1.0 / len(sensors) for s in sensors}
    parts = [p.strip() for p in text.replace(";", ",").split(",") if p.strip()]
    if len(parts) != len(sensors):
        raise WeightsError(f"{len(parts)} weights for {len(sensors)} sensors")
    try:
        numbers = [float(p.rstrip("%")) for p in parts]
    except ValueError as err:
        raise WeightsError(str(err)) from err
    if any(n < 0 for n in numbers) or sum(numbers) <= 0:
        raise WeightsError("weights must be 0 or more, and not all 0")
    total = sum(numbers)
    return {s: n / total for s, n in zip(sensors, numbers, strict=True)}


def weighted(values: Mapping[str, float | None], weights: Mapping[str, float]) -> float | None:
    """The weighted average of the sensors that have a value.

    A sensor without a value drops out and the others' weights are scaled up, unless
    less than MIN_WEIGHT_SHARE of the weight is left: then None.
    """
    have = [(weights[s], v) for s, v in values.items() if v is not None and s in weights]
    share = sum(w for w, _ in have)
    if not have or share < MIN_WEIGHT_SHARE - 1e-9:
        return None
    return sum(w * v for w, v in have) / share


def reweight[R](
    rows: Sequence[R],
    history: Mapping[str, Sequence[tuple[float, float | None]]],
    weights: Mapping[str, float],
) -> list[R]:
    """Recalculate each row's room temperature from the sensors' stored readings.

    `history` holds each sensor's readings as (unix time, value), oldest first. Only
    changes are stored, so a reading holds until the next one; None marks the sensor
    unavailable from then on. Rows where too little of the weight has readings keep
    their recorded temperature (the old combined value, from before the sensors were
    stored separately). Rows need `ts` and `t_room` and are dataclasses.
    """
    times = {s: [t for t, _ in pts] for s, pts in history.items()}
    out = []
    for row in rows:
        ts = row.ts  # type: ignore[attr-defined]
        values: dict[str, float | None] = {}
        for sensor in weights:
            pts = history.get(sensor)
            if not pts:
                values[sensor] = None
                continue
            i = bisect.bisect_right(times[sensor], ts) - 1
            values[sensor] = pts[i][1] if i >= 0 else None
        t_room = weighted(values, weights)
        out.append(row if t_room is None else replace(row, t_room=round(t_room, 3)))  # type: ignore[type-var]
    return out


def changes(
    points: Iterable[tuple[float, float | None]],
) -> list[tuple[float, float | None]]:
    """Only the readings that differ from the one before (oldest first)."""
    out: list[tuple[float, float | None]] = []
    for ts, value in sorted(points, key=lambda p: p[0]):
        if not out or value != out[-1][1]:
            out.append((ts, value))
    return out
