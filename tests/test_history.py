"""Tests for shaping stored rows for the dashboard."""

from __future__ import annotations

from custom_components.thermomancer.history import (
    aggregate,
    bucket_seconds,
    gaps,
    segments,
    to_csv,
)
from custom_components.thermomancer.model import Row


def row(minute: int, mode: str = "observe", t: float | None = 20.0) -> Row:
    return Row(minute * 60.0, t, 30.0, 5.0, 50.0, 100.0, False, mode)


def test_bucket_seconds() -> None:
    assert bucket_seconds(1) == 60
    assert bucket_seconds(24) == 120
    assert bucket_seconds(168) == 14 * 60


def test_aggregate() -> None:
    seance = [row(m, "seance_experimenting", 22.0) for m in range(10, 15)]
    rows = [row(m) for m in range(10)] + seance
    out = aggregate(rows, 300)
    assert out["t"] == [0, 300, 600]
    assert out["room"] == [20.0, 20.0, 22.0]
    assert out["mode"][2] == "seance_experimenting"


def test_segments_and_gaps() -> None:
    rows = (
        [row(m) for m in range(5)]
        + [row(m, "seance_experimenting") for m in range(5, 65)]
        + [row(m, "seance_recovering") for m in range(65, 80)]
        + [row(m) for m in range(120, 130)]
    )
    segs = segments(rows)
    assert [s["mode"] for s in segs] == ["seance_experimenting", "seance_recovering"]
    assert segs[0]["minutes"] == 60
    g = gaps(rows, 0, 140 * 60)
    assert g == [{"start": 79 * 60, "end": 120 * 60}, {"start": 129 * 60, "end": 140 * 60}]


def test_csv() -> None:
    text = to_csv([row(0), Row(60.0, None, None, None, None, None, True, "observe")])
    lines = text.splitlines()
    assert lines[0].startswith("ts,")
    assert lines[1] == "0,20,30,5,50,100,0,observe"
    assert lines[2] == "60,,,,,,1,observe"


def test_csv_keeps_real_timestamps_whole() -> None:
    """A real unix time must not come out as 1.797e+09."""
    text = to_csv([Row(1797193526.6, 20.0, 30.0, 5.0, 50.0, None, False, "control_pi")])
    assert text.splitlines()[1].startswith("1797193527,")
