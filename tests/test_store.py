"""Observation store: pruning and recovery from a damaged file."""

from __future__ import annotations

from pathlib import Path

import pytest

from custom_components.thermomancer.store import ObservationStore, Sample

DAY = 86400.0
NOW = 1_800_000_000.0  # a multiple of 300


def _minutes(room: str, start: float, n: int, mode: str = "observe", t: float = 20.0):
    return [
        Sample(room, start + 60 * i, t + i * 0.1, 30.0, 5.0, 50.0, None, False, mode)
        for i in range(n)
    ]


@pytest.fixture
def store(tmp_path: Path) -> ObservationStore:
    db = ObservationStore(tmp_path / "observations.db")
    assert db.open() is None
    yield db
    db.close()


def test_old_minutes_are_merged_into_five_minute_rows(store: ObservationStore) -> None:
    old = NOW - 100 * DAY
    store.add(_minutes("a", old, 10) + _minutes("a", NOW - DAY, 10))
    result = store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    assert result.merged_minutes == 10
    assert result.merged_rows == 2
    rows = store.fetch("a", 0)
    merged = [r for r in rows if r.ts < NOW - 90 * DAY]
    assert [r.ts for r in merged] == [old, old + 300]
    assert merged[0].t_room == pytest.approx(20.2)  # mean of 20.0 .. 20.4
    assert merged[0].mode == "observe"
    assert len([r for r in rows if r.ts >= NOW - 90 * DAY]) == 10  # recent minutes untouched


def test_seance_minutes_are_kept_longer(store: ObservationStore) -> None:
    old = NOW - 200 * DAY
    store.add(_minutes("a", old, 5, mode="seance_experimenting"))
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    assert len(store.fetch("a", 0)) == 5
    later = NOW + 200 * DAY
    store.prune(later, minute_days=90, seance_days=365, keep_days=730)
    rows = store.fetch("a", 0)
    assert len(rows) == 1
    assert rows[0].mode == "seance_experimenting"


def test_a_step_with_a_seance_minute_waits_and_is_marked_mixed(store: ObservationStore) -> None:
    old = NOW - 200 * DAY
    store.add(_minutes("a", old, 3) + _minutes("a", old + 180, 2, mode="seance_recovering"))
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    assert len(store.fetch("a", 0)) == 5
    store.prune(NOW + 200 * DAY, minute_days=90, seance_days=365, keep_days=730)
    rows = store.fetch("a", 0)
    assert len(rows) == 1
    assert rows[0].mode == "mixed"


def test_a_window_minute_marks_the_merged_row(store: ObservationStore) -> None:
    old = NOW - 100 * DAY
    samples = _minutes("a", old, 5)
    samples[2] = Sample("a", old + 120, 20.0, 30.0, 5.0, 50.0, None, True, "observe")
    store.add(samples)
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    assert store.fetch("a", 0)[0].window_open is True


def test_rows_past_the_retention_are_deleted(store: ObservationStore) -> None:
    store.add(_minutes("a", NOW - 800 * DAY, 5) + _minutes("a", NOW - DAY, 5))
    result = store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    assert result.deleted == 1  # the merged old row
    assert all(r.ts > NOW - 730 * DAY for r in store.fetch("a", 0))


def test_keep_forever_deletes_nothing(store: ObservationStore) -> None:
    store.add(_minutes("a", NOW - 3000 * DAY, 5))
    result = store.prune(NOW, minute_days=90, seance_days=365, keep_days=None)
    assert result.deleted == 0
    assert len(store.fetch("a", 0)) == 1


def test_pruning_picks_up_where_it_stopped(store: ObservationStore) -> None:
    store.add(_minutes("a", NOW - 100 * DAY, 10))
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    again = store.prune(NOW + 60, minute_days=90, seance_days=365, keep_days=730)
    assert again.merged_minutes == 0
    assert len(store.fetch("a", 0)) == 2
    # Minutes that only now pass 90 days are merged the next night.
    store.add(_minutes("a", NOW - 89.5 * DAY, 5))
    later = store.prune(NOW + DAY, minute_days=90, seance_days=365, keep_days=730)
    assert later.merged_minutes == 5


def test_rooms_are_merged_separately(store: ObservationStore) -> None:
    old = NOW - 100 * DAY
    store.add(_minutes("a", old, 5, t=18.0) + _minutes("b", old, 5, t=22.0))
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=730)
    assert store.fetch("a", 0)[0].t_room == pytest.approx(18.2)
    assert store.fetch("b", 0)[0].t_room == pytest.approx(22.2)


def test_a_damaged_database_is_moved_aside(tmp_path: Path) -> None:
    path = tmp_path / "observations.db"
    path.write_bytes(b"this is not a database" * 100)
    db = ObservationStore(path)
    moved = db.open()
    try:
        assert moved is not None
        assert moved.exists()
        assert moved.read_bytes().startswith(b"this is not")
        db.add(_minutes("a", NOW, 3))
        assert len(db.fetch("a", 0)) == 3
    finally:
        db.close()


def test_airco_columns_roundtrip_and_survive_merging(store: ObservationStore) -> None:
    start = NOW - 200 * DAY
    store.add(
        [
            Sample(
                "r", start + 60 * i, 20, 30, 5, 50, None, False, "observe", 1.0, 700.0, 30.0, i == 3
            )
            for i in range(5)
        ]
    )
    row = store.fetch("r", 0)[0]
    assert (row.airco_dir, row.airco_power, row.airco_hz, row.airco_defrost) == (
        1.0,
        700.0,
        30.0,
        False,
    )
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=None)
    (merged,) = store.fetch("r", 0)
    assert merged.airco_dir == 1.0 and merged.airco_power == 700.0 and merged.airco_defrost


def test_rooms_without_an_airco_store_unknowns(store: ObservationStore) -> None:
    store.add(_minutes("r", NOW - 3600, 2))
    row = store.fetch("r", 0)[0]
    assert row.airco_dir is None and row.airco_power is None and not row.airco_defrost


def test_a_database_from_before_the_airco_columns_is_upgraded(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE samples (room_id TEXT NOT NULL, ts REAL NOT NULL, t_room REAL, "
        "t_radiator REAL, t_outdoor REAL, valve REAL, heat_power REAL, window_open INTEGER, "
        "mode TEXT, PRIMARY KEY (room_id, ts)); "
        "INSERT INTO samples VALUES ('r', 1000, 20, 30, 5, 50, NULL, 0, 'observe');"
    )
    conn.commit()
    conn.close()
    db = ObservationStore(path)
    assert db.open() is None
    assert db.fetch("r", 0)[0].airco_dir is None
    db.add([Sample("r", 2000, 20, 30, 5, 50, None, False, "observe", -1.0, 400.0, 20.0, False)])
    assert db.fetch("r", 1500)[0].airco_dir == -1.0
    db.close()


def test_sensor_readings_roundtrip_with_the_one_that_still_holds(store: ObservationStore) -> None:
    store.add_sensor_values(
        [
            ("a", "sensor.desk", NOW - 600, 23.0),
            ("a", "sensor.desk", NOW - 300, 23.5),
            ("a", "sensor.desk", NOW - 300, 99.0),  # a duplicate is ignored
            ("a", "sensor.desk", NOW, None),  # unavailable from here
            ("a", "sensor.far", NOW - 100, 21.0),
            ("b", "sensor.desk", NOW, 18.0),
        ]
    )
    got = store.fetch_sensor_values("a", NOW - 400)
    assert got == {
        "sensor.desk": [(NOW - 600, 23.0), (NOW - 300, 23.5), (NOW, None)],
        "sensor.far": [(NOW - 100, 21.0)],
    }
    assert store.fetch_sensor_values("a", NOW - 400, ["sensor.far", "sensor.gone"]) == {
        "sensor.far": [(NOW - 100, 21.0)],
        "sensor.gone": [],
    }
    assert store.first_sensor_value("a", "sensor.desk") == NOW - 600
    assert store.first_sensor_value("a", "sensor.gone") is None


def test_sensor_readings_are_kept_as_long_as_learning_reads_them(
    store: ObservationStore,
) -> None:
    store.add_sensor_values([("a", "s", NOW - 61 * DAY, 20.0), ("a", "s", NOW - DAY, 21.0)])
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=None, sensor_days=60)
    assert store.fetch_sensor_values("a", 0) == {"s": [(NOW - DAY, 21.0)]}


def test_meta_values(store: ObservationStore) -> None:
    assert store.get_meta("x") is None
    store.set_meta("x", 1.5)
    assert store.get_meta("x") == 1.5
    store.add(_minutes("a", NOW, 3))
    assert store.first_sample("a") == NOW
    assert store.first_sample("b") is None


def test_old_sensor_readings_are_thinned_to_one_per_five_minutes(store: ObservationStore) -> None:
    old = NOW - 30 * DAY  # a multiple of 300
    store.add_sensor_values(
        [("a", "s", old + 10 * i, 20.0 + i / 100) for i in range(60)]  # 10 minutes of readings
        + [("a", "s", NOW - DAY + 10 * i, 21.0 + i / 100) for i in range(5)]  # recent
    )
    store.prune(NOW, minute_days=90, seance_days=365, keep_days=730, sensor_minute_days=7)
    got = store.fetch_sensor_values("a", 0)["s"]
    assert got[:2] == [(old + 290, 20.29), (old + 590, 20.59)]  # the last of each 5 minutes
    assert len(got) == 2 + 5  # recent readings untouched
    store.prune(NOW + DAY, minute_days=90, seance_days=365, keep_days=730)
    assert len(store.fetch_sensor_values("a", 0)["s"]) == 7
