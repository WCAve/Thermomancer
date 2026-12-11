"""Observation store: one SQLite file with a row per room per minute.

Kept separate from Home Assistant's recorder so the learning data survives
recorder purges and stays in a shape the model fitter can read directly.
All database work runs in the executor.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import astuple, dataclass
from pathlib import Path

from .model import Row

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
    PRIMARY KEY (room_id, ts)
);
"""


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


class ObservationStore:
    """Thin wrapper around the SQLite file. Call methods from the executor."""

    def __init__(self, path: Path) -> None:
        """Remember where the database lives."""
        self._path = path
        self._conn: sqlite3.Connection | None = None
        # One connection shared by executor threads: serialise every use of it.
        self._lock = threading.Lock()

    def open(self) -> None:
        """Create the folder, the file and the table."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._conn = sqlite3.connect(self._path, check_same_thread=False, timeout=10)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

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
            (*astuple(s)[:7], int(s.window_open), s.mode)  # bool -> int
            for s in samples
        ]
        with self._lock:
            if self._conn is None:
                return
            self._conn.executemany(
                "INSERT OR IGNORE INTO samples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
            self._conn.commit()

    def count(self, room_id: str, mode_prefix: str = "") -> int:
        """Number of samples for a room, optionally only modes with a prefix."""
        with self._lock:
            if self._conn is None:
                return 0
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
                "SELECT ts, t_room, t_radiator, t_outdoor, valve, heat_power, window_open, mode "
                "FROM samples WHERE room_id = ? AND ts >= ? ORDER BY ts",
                (room_id, since),
            )
            return [
                Row(ts, t_room, t_rad, t_out, valve, power, bool(window), mode or "")
                for ts, t_room, t_rad, t_out, valve, power, window, mode in cur.fetchall()
            ]
