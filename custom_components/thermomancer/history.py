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


def airco_runs(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Runs of the air conditioner heating, cooling or defrosting: {start, end, kind}."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.airco_defrost:
            kind = "defrost"
        elif row.airco_dir:
            kind = "heat" if row.airco_dir > 0 else "cool"
        else:
            continue
        last = out[-1] if out else None
        if last and last["kind"] == kind and row.ts - last["end"] <= GAP_SECONDS:
            last["end"] = row.ts
        else:
            out.append({"start": row.ts, "end": row.ts, "kind": kind})
    return out


def flag_runs(rows: Sequence[Row], attr: str, kind: str) -> list[dict[str, Any]]:
    """Runs of minutes where a flag (an inside door open, a shower) was on: {start, end, kind}."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if not getattr(row, attr):
            continue
        last = out[-1] if out else None
        if last and row.ts - last["end"] <= GAP_SECONDS:
            last["end"] = row.ts
        else:
            out.append({"start": row.ts, "end": row.ts, "kind": kind})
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


# Optional CSV columns, written only when some row has a value for them.
EXTRA_CSV = ("door_open", "shower", "humidity", "t_supply")


def _csv(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(int(value))
    return f"{value:g}"


def to_csv(rows: Sequence[Row]) -> str:
    """Raw minutes as CSV; optional columns (airco, doors, ...) only when a row has one."""
    airco = any(r.airco_dir is not None for r in rows)
    extra = [name for name in EXTRA_CSV if any(getattr(r, name) is not None for r in rows)]
    head = "ts,t_room,t_radiator,t_outdoor,valve,heat_power,window_open,mode"
    head += ",airco_dir,airco_power,airco_hz,airco_defrost" if airco else ""
    lines = [head + "".join(f",{name}" for name in extra)]
    for r in rows:
        vals = [r.t_room, r.t_radiator, r.t_outdoor, r.valve, r.heat_power]
        # The timestamp in full: "%g" would turn it into 1.797e+09.
        line = (
            f"{r.ts:.0f},"
            + ",".join("" if v is None else f"{v:g}" for v in vals)
            + f",{int(r.window_open)},{r.mode}"
        )
        if airco:
            air = [r.airco_dir, r.airco_power, r.airco_hz]
            line += "," + ",".join("" if v is None else f"{v:g}" for v in air)
            line += f",{int(r.airco_defrost)}"
        line += "".join(f",{_csv(getattr(r, name))}" for name in extra)
        lines.append(line)
    return "\n".join(lines) + "\n"
