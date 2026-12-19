"""Observation store: one SQLite file with a row per room per minute.

Kept separate from Home Assistant's recorder so the learning data survives
recorder purges and stays in a shape the model fitter can read directly.
All database work runs in the executor.

Pruning keeps it from growing forever: minutes are merged into 5-minute rows once
they are older than the model ever reads, séance minutes a while later, and
everything past the retention period is deleted.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import astuple, dataclass
from pathlib import Path

from .model import Row

_LOGGER = logging.getLogger(__name__)

STEP = 300  # seconds in a merged row

# Columns added after the first release; older databases get them on opening.
ADDED_COLUMNS = (
    ("airco_dir", "REAL"),
    ("airco_power", "REAL"),
    ("airco_hz", "REAL"),
    ("airco_defrost", "INTEGER"),
    ("door_open", "INTEGER"),
    ("shower", "INTEGER"),
    ("humidity", "REAL"),
    ("t_supply", "REAL"),
)
COLUMNS = (
    "room_id, ts, t_room, t_radiator, t_outdoor, valve, heat_power, window_open, mode, "
    "airco_dir, airco_power, airco_hz, airco_defrost, door_open, shower, humidity, t_supply"
)
PLACEHOLDERS = ", ".join("?" * 17)

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    room_id TEXT NOT NULL,
    ts REAL NOT NULL,
    t_room REAL,
    t_radiator REAL,
    t_outdoor REAL,
    valve REAL,
    heat_power REAL,
    window_open INTEGER,
    mode TEXT,
    airco_dir REAL,
    airco_power REAL,
    airco_hz REAL,
    airco_defrost INTEGER,
    door_open INTEGER,
    shower INTEGER,
    humidity REAL,
    t_supply REAL,
    PRIMARY KEY (room_id, ts)
);
CREATE TABLE IF NOT EXISTS sensor_values (
    room_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    ts REAL NOT NULL,
    value REAL,
    PRIMARY KEY (room_id, entity_id, ts)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL
);
"""


@dataclass(frozen=True)
class PruneResult:
    """What one pruning pass did."""

    merged_minutes: int  # minute rows merged away
    merged_rows: int  # 5-minute rows written in their place
    deleted: int  # rows past the retention period


@dataclass(frozen=True)
class Sample:
    """One minute of observations for one room."""

    room_id: str
    ts: float  # unix seconds
    t_room: float | None
    t_radiator: float | None
    t_outdoor: float | None
    valve: float | None
    heat_power: float | None
    window_open: bool
    mode: str  # "observe", "seance_experimenting", "seance_recovering", ...
    # Air conditioner (all unknown when the room has none): direction +1 heating, -1
    # cooling, 0 idle or fan only; electrical watts; compressor Hz; defrost running.
    airco_dir: float | None = None
    airco_power: float | None = None
    airco_hz: float | None = None
    airco_defrost: bool = False
    # Inside doors open, a shower running (None when the room has none), the humidity,
    # and the supply-pipe probe's water temperature.
    door_open: bool | None = None
    shower: bool | None = None
    humidity: float | None = None
    t_supply: float | None = None


def _bit(value: bool | None) -> int | None:
    return None if value is None else int(value)


class ObservationStore:
    """Thin wrapper around the SQLite file. Call methods from the executor."""

    def __init__(self, path: Path) -> None:
        """Remember where the database lives."""
        self._path = path
        self._conn: sqlite3.Connection | None = None
        # One connection shared by executor threads: serialise every use of it.
        self._lock = threading.Lock()

    def open(self) -> Path | None:
        """Create the folder, the file and the tables.

        A file SQLite can't read is moved aside and a fresh one started, so a corrupt
        database costs the history but never stops Thermomancer from loading. Returns
        where the damaged file went, or None.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            try:
                self._conn = self._connect()
                return None
            except sqlite3.DatabaseError as err:
                if self._conn is not None:
                    self._conn.close()
                    self._conn = None
                moved = self._path.with_name(
                    f"{self._path.stem}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}{self._path.suffix}"
                )
                _LOGGER.error(
                    "The observation database is unreadable (%s); moving it to %s and "
                    "starting a new one",
                    err,
                    moved,
                )
                self._path.rename(moved)
                for suffix in ("-wal", "-shm"):
                    side = self._path.with_name(self._path.name + suffix)
                    if side.exists():
                        side.rename(moved.with_name(moved.name + suffix))
                self._conn = self._connect()
                return moved

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, check_same_thread=False, timeout=10)
        self._conn = conn
        conn.execute("PRAGMA journal_mode=WAL")
        if (result := conn.execute("PRAGMA quick_check").fetchone()[0]) != "ok":
            raise sqlite3.DatabaseError(f"quick_check: {result}")
        conn.executescript(SCHEMA)
        # Databases from before a column existed get it added.
        have = {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
        for column, kind in ADDED_COLUMNS:
            if column not in have:
                conn.execute(f"ALTER TABLE samples ADD COLUMN {column} {kind}")
        conn.commit()
        return conn

    def close(self) -> None:
        """Close the connection."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def add(self, samples: list[Sample]) -> None:
        """Insert samples, ignoring duplicates."""
        if not samples:
            return
        rows = [
            (
                *astuple(s)[:7],
                int(s.window_open),  # bool -> int
                s.mode,
                s.airco_dir,
                s.airco_power,
                s.airco_hz,
                None if s.airco_dir is None else int(s.airco_defrost),
                _bit(s.door_open),
                _bit(s.shower),
                s.humidity,
                s.t_supply,
            )
            for s in samples
        ]
        with self._lock:
            if self._conn is None:
                return
            self._conn.executemany(
                f"INSERT OR IGNORE INTO samples ({COLUMNS}) VALUES ({PLACEHOLDERS})", rows
            )
            self._conn.commit()

    def add_sensor_values(self, values: list[tuple[str, str, float, float | None]]) -> None:
        """Store sensor readings (room id, entity id, unix time, value), ignoring
        duplicates. Only changes need storing: a reading holds until the next one, and
        None marks the sensor unavailable."""
        if not values:
            return
        with self._lock:
            if self._conn is None:
                return
            self._conn.executemany(
                "INSERT OR IGNORE INTO sensor_values (room_id, entity_id, ts, value) "
                "VALUES (?, ?, ?, ?)",
                values,
            )
            self._conn.commit()

    def fetch_sensor_values(
        self, room_id: str, since: float, entities: list[str] | None = None
    ) -> dict[str, list[tuple[float, float | None]]]:
        """Each sensor's readings from a unix time on, oldest first, plus the last one
        before it (which still holds at `since`)."""
        with self._lock:
            if self._conn is None:
                return {}
            out: dict[str, list[tuple[float, float | None]]] = {}
            names = entities
            if names is None:
                names = [
                    r[0]
                    for r in self._conn.execute(
                        "SELECT DISTINCT entity_id FROM sensor_values WHERE room_id = ?",
                        (room_id,),
                    )
                ]
            for entity in names:
                before = self._conn.execute(
                    "SELECT ts, value FROM sensor_values WHERE room_id = ? AND entity_id = ? "
                    "AND ts < ? ORDER BY ts DESC LIMIT 1",
                    (room_id, entity, since),
                ).fetchall()
                rows = self._conn.execute(
                    "SELECT ts, value FROM sensor_values WHERE room_id = ? AND entity_id = ? "
                    "AND ts >= ? ORDER BY ts",
                    (room_id, entity, since),
                ).fetchall()
                out[entity] = [
                    (float(t), None if v is None else float(v)) for t, v in before + rows
                ]
            return out

    def first_sensor_value(self, room_id: str, entity_id: str) -> float | None:
        """When the store's readings of a sensor start (unix time), or None."""
        with self._lock:
            if self._conn is None:
                return None
            row = self._conn.execute(
                "SELECT MIN(ts) FROM sensor_values WHERE room_id = ? AND entity_id = ?",
                (room_id, entity_id),
            ).fetchone()
            return None if row is None or row[0] is None else float(row[0])

    def first_sample(self, room_id: str) -> float | None:
        """When the room's recordings start (unix time), or None."""
        with self._lock:
            if self._conn is None:
                return None
            row = self._conn.execute(
                "SELECT MIN(ts) FROM samples WHERE room_id = ?", (room_id,)
            ).fetchone()
            return None if row is None or row[0] is None else float(row[0])

    def count(self, room_id: str, mode_prefix: str = "") -> int:
        """Number of samples for a room, optionally only modes with a prefix."""
        with self._lock:
            if self._conn is None:
                return 0
            if not mode_prefix:
                # The primary key's index answers this without reading the rows.
                cur = self._conn.execute(
                    "SELECT COUNT(*) FROM samples WHERE room_id = ?", (room_id,)
                )
            else:
                cur = self._conn.execute(
                    "SELECT COUNT(*) FROM samples WHERE room_id = ? AND mode LIKE ?",
                    (room_id, f"{mode_prefix}%"),
                )
            return int(cur.fetchone()[0])

    def fetch(self, room_id: str, since: float) -> list[Row]:
        """All samples for a room from a unix time on, oldest first."""
        with self._lock:
            if self._conn is None:
                return []
            cur = self._conn.execute(
                "SELECT ts, t_room, t_radiator, t_outdoor, valve, heat_power, window_open, mode, "
                "airco_dir, airco_power, airco_hz, airco_defrost, door_open, shower, humidity, "
                "t_supply FROM samples WHERE room_id = ? AND ts >= ? ORDER BY ts",
                (room_id, since),
            )
            return [
                Row(
                    ts,
                    t_room,
                    t_rad,
                    t_out,
                    valve,
                    power,
                    bool(window),
                    mode or "",
                    air_dir,
                    air_power,
                    air_hz,
                    bool(defrost),
                    None if door is None else bool(door),
                    None if shower is None else bool(shower),
                    humidity,
                    t_supply,
                )
                for (
                    ts,
                    t_room,
                    t_rad,
                    t_out,
                    valve,
                    power,
                    window,
                    mode,
                    air_dir,
                    air_power,
                    air_hz,
                    defrost,
                    door,
                    shower,
                    humidity,
                    t_supply,
                ) in cur.fetchall()
            ]

    # ------------------------------------------------------------------ pruning

    def get_meta(self, key: str) -> float | None:
        """A stored number, or None."""
        with self._lock:
            if self._conn is None:
                return None
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return float(row[0]) if row else None

    def set_meta(self, key: str, value: float) -> None:
        """Store a number under a key."""
        with self._lock:
            if self._conn is None:
                return
            self._conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))
            self._conn.commit()

    def _meta(self, key: str) -> float:
        assert self._conn is not None
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return float(row[0]) if row else 0.0

    def prune(
        self,
        now: float,
        minute_days: float,
        seance_days: float,
        keep_days: float | None,
        sensor_days: float = 60,
        sensor_minute_days: float = 7,
    ) -> PruneResult:
        """Merge old minutes into 5-minute rows and delete what is past `keep_days`.

        Ordinary minutes are merged once they are `minute_days` old, 5-minute steps
        holding a séance minute only at `seance_days`. `keep_days` None keeps
        everything. Each pass picks up where the last stopped, so it stays quick.

        Separate sensor readings only serve learning, which reads `sensor_days`: they
        are thinned to the last one per 5 minutes after `sensor_minute_days` and deleted
        after `sensor_days`.
        """
        sensor_cut = _align(now - sensor_minute_days * 86400)
        minute_cut = _align(now - minute_days * 86400)
        seance_cut = _align(now - seance_days * 86400)
        with self._lock:
            if self._conn is None:
                return PruneResult(0, 0, 0)
            merged_minutes = merged_rows = 0
            for key, cut, seance in (
                ("merged_until", minute_cut, False),
                ("seance_merged_until", seance_cut, True),
            ):
                start = self._meta(key)
                if cut <= start:
                    continue
                gone, written = self._merge(start, cut, seance)
                merged_minutes += gone
                merged_rows += written
                self._conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, float(cut)))
            # Old sensor readings: the last one per sensor per 5 minutes is enough.
            start = self._meta("sensors_thinned_until")
            if sensor_cut > start:
                self._conn.execute(
                    "DELETE FROM sensor_values WHERE rowid IN (SELECT v.rowid FROM "
                    "sensor_values AS v WHERE v.ts >= ? AND v.ts < ? AND EXISTS ("
                    "SELECT 1 FROM sensor_values AS w WHERE w.room_id = v.room_id "
                    "AND w.entity_id = v.entity_id AND w.ts > v.ts AND w.ts < ? "
                    "AND CAST(w.ts / 300 AS INTEGER) = CAST(v.ts / 300 AS INTEGER)))",
                    (start, sensor_cut, sensor_cut),
                )
                self._conn.execute(
                    "INSERT OR REPLACE INTO meta VALUES (?, ?)",
                    ("sensors_thinned_until", float(sensor_cut)),
                )
            self._conn.execute(
                "DELETE FROM sensor_values WHERE ts < ?", (now - sensor_days * 86400,)
            )
            deleted = 0
            if keep_days is not None:
                cur = self._conn.execute(
                    "DELETE FROM samples WHERE ts < ?", (now - keep_days * 86400,)
                )
                deleted = cur.rowcount
            self._conn.commit()
            return PruneResult(merged_minutes, merged_rows, deleted)

    def _merge(self, start: float, end: float, seance: bool) -> tuple[int, int]:
        """Merge the 5-minute steps in [start, end) with (or without) a séance minute."""
        assert self._conn is not None
        cur = self._conn.execute(
            "SELECT room_id, ts, t_room, t_radiator, t_outdoor, valve, heat_power, "
            "window_open, mode, airco_dir, airco_power, airco_hz, airco_defrost, door_open, "
            "shower, humidity, t_supply FROM samples WHERE ts >= ? AND ts < ? "
            "ORDER BY room_id, ts",
            (start, end),
        )
        groups: dict[tuple[str, int], list[tuple]] = {}
        for row in cur.fetchall():
            groups.setdefault((row[0], int(row[1] // STEP)), []).append(row)
        gone = written = 0
        for (room_id, step), rows in groups.items():
            has_seance = any((r[8] or "").startswith("seance") for r in rows)
            if has_seance != seance:
                continue
            ts0 = float(step * STEP)
            if len(rows) == 1 and rows[0][1] == ts0:
                continue  # already a merged row
            merged = (
                room_id,
                ts0,
                *(_mean([r[i] for r in rows]) for i in range(2, 7)),
                int(any(r[7] for r in rows)),
                rows[0][8] if len({r[8] for r in rows}) == 1 else "mixed",
                *(_mean([r[i] for r in rows]) for i in (9, 10, 11)),
                None if all(r[12] is None for r in rows) else int(any(r[12] for r in rows)),
                *(
                    None if all(r[i] is None for r in rows) else int(any(r[i] for r in rows))
                    for i in (13, 14)
                ),
                *(_mean([r[i] for r in rows]) for i in (15, 16)),
            )
            self._conn.execute(
                "DELETE FROM samples WHERE room_id = ? AND ts >= ? AND ts < ?",
                (room_id, ts0, ts0 + STEP),
            )
            self._conn.execute(f"INSERT INTO samples ({COLUMNS}) VALUES ({PLACEHOLDERS})", merged)
            gone += len(rows)
            written += 1
        return gone, written


def _align(ts: float) -> float:
    return float(int(ts // STEP) * STEP)


def _mean(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None
