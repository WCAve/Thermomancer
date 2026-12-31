"""Measure a radiator valve's dead band: the largest opening that gives no heat.

A valve passes nothing at all below some opening (between about 10% and 25% on the
radiators measured so far). The test shuts the valve until the TRV's own reading has
settled, then opens it a little further every so often (20 minutes by default) until that
reading rises: heat came through, so the step before gave none. No HA imports.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

# Settled: changed no more than SETTLE_CHANGE over SETTLE_WINDOW, and within SETTLE_ABOVE of
# the room. After SETTLE_MAX the test goes on regardless.
SETTLE_WINDOW = timedelta(minutes=15)
SETTLE_CHANGE = 0.3  # °C
SETTLE_ABOVE = 4.0  # °C
SETTLE_MAX = timedelta(minutes=90)
FIRST = 4  # percent open
STEP = 2
LAST = 40
RISE = 1.0  # °C above the lowest reading since the steps began


@dataclass
class DeadBandTest:
    """One run of the test. Call `step` every minute until `finished`."""

    last: int = LAST  # never opens further than this
    hold: timedelta = timedelta(minutes=20)  # how long it waits at each opening
    finished: bool = field(default=False, init=False)
    # The dead band in percent; None when the reading never rose.
    result: int | None = field(default=None, init=False)
    level: int = field(default=0, init=False)
    _began: datetime | None = field(default=None, init=False)
    _baseline: float | None = field(default=None, init=False)
    _level_since: datetime | None = field(default=None, init=False)
    _history: deque[tuple[datetime, float]] = field(
        default_factory=lambda: deque(maxlen=30), init=False
    )

    @property
    def settling(self) -> bool:
        """True while the valve is shut and the radiator still has to cool down."""
        return self._baseline is None

    def step(self, now: datetime, room: float, radiator: float, valve: float | None) -> int:
        """The opening for this minute. `valve` is the last opening that reached the TRV."""
        if self._baseline is None:
            return self._settle(now, room, radiator)
        assert self._level_since is not None
        self._baseline = min(self._baseline, radiator)
        if radiator - self._baseline >= RISE:
            self.result = self.level - STEP
            return self._finish()
        if valve != self.level:
            self._level_since = now  # not there yet: this step's wait starts later
        elif now - self._level_since >= self.hold:
            if self.level + STEP > self.last:
                return self._finish()
            self.level += STEP
            self._level_since = now
        return self.level

    def _settle(self, now: datetime, room: float, radiator: float) -> int:
        self._began = self._began or now
        self._history.append((now, radiator))
        waited = now - self._began
        window = [v for t, v in self._history if now - t <= SETTLE_WINDOW]
        settled = (
            waited >= SETTLE_WINDOW
            and max(window) - min(window) <= SETTLE_CHANGE
            and radiator - room <= SETTLE_ABOVE
        )
        if not settled and waited < SETTLE_MAX:
            return 0
        if self.last < FIRST:
            return self._finish()
        self._baseline = radiator
        self._level_since = now
        self.level = FIRST
        return self.level

    def _finish(self) -> int:
        self.finished = True
        self.level = 0
        return 0
