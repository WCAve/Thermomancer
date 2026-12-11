"""Shape stored rows for the dashboard: buckets, séance segments, gaps. Pure Python."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .model import Row

MAX_POINTS = 720
GAP_SECONDS = 10 * 60


def bucket_seconds(hours: float, max_points: int = MAX_POINTS) -> int:
    """Bucket width so a range fits in about max_points points (whole minutes)."""
    minutes = max(1, int(-(-hours * 60 // max_points)))
    return minutes * 60


def _mean(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 3) if vals else None


def aggregate(rows: Sequence[Row], bucket: int) -> dict[str, list[Any]]:
    """Average rows into buckets of `bucket` seconds, as parallel lists."""
    out: dict[str, list[Any]] = {
        k: [] for k in ("t", "room", "radiator", "outdoor", "valve", "power", "window", "mode")
    }
    group: list[Row] = []
    key = None

    def flush() -> None:
        if not group:
            return
        out["t"].append(int(group[0].ts // bucket * bucket))
        out["room"].append(_mean([r.t_room for r in group]))
        out["radiator"].append(_mean([r.t_radiator for r in group]))
        out["outdoor"].append(_mean([r.t_outdoor for r in group]))
        out["valve"].append(_mean([r.valve for r in group]))
        out["power"].append(_mean([r.heat_power for r in group]))
        out["window"].append(any(r.window_open for r in group))
        modes = [r.mode for r in group]
        out["mode"].append(max(set(modes), key=modes.count))

    for row in rows:
        k = int(row.ts // bucket)
        if k != key:
            flush()
            group = []
            key = k
        group.append(row)
    flush()
    return out


def segments(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Runs of the same séance or control mode: {start, end, mode, minutes}."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.mode in ("observe", "mixed"):
            continue
        last = out[-1] if out else None
        if last and last["mode"] == row.mode and row.ts - last["end"] <= GAP_SECONDS:
            # Old data is merged into 5-minute rows, so count the time, not the rows.
            last["minutes"] += max(1, round((row.ts - last["end"]) / 60))
            last["end"] = row.ts
        else:
            out.append({"start": row.ts, "end": row.ts, "mode": row.mode, "minutes": 1})
    return out


def gaps(rows: Sequence[Row], start: float, end: float) -> list[dict[str, float]]:
    """Stretches longer than 10 minutes with no row at all, or no room temperature."""
    out: list[dict[str, float]] = []
    prev = start
    for row in rows:
        if row.t_room is None:
            continue
        if row.ts - prev > GAP_SECONDS:
            out.append({"start": prev, "end": row.ts})
        prev = row.ts
    if end - prev > GAP_SECONDS:
        out.append({"start": prev, "end": end})
    return out


def to_csv(rows: Sequence[Row]) -> str:
    """Raw minutes as CSV."""
    lines = ["ts,t_room,t_radiator,t_outdoor,valve,heat_power,window_open,mode"]
    for r in rows:
        vals = [r.ts, r.t_room, r.t_radiator, r.t_outdoor, r.valve, r.heat_power]
        lines.append(
            ",".join("" if v is None else f"{v:g}" for v in vals)
            + f",{int(r.window_open)},{r.mode}"
        )
    return "\n".join(lines) + "\n"
