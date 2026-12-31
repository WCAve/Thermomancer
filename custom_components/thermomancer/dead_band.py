"""Measure a radiator valve's dead band: the largest opening that gives no heat.

A valve passes nothing at all below some opening. The test shuts the valve until the
radiator has cooled down, then opens it a little further every so often (40 minutes by
default) until the TRV's own reading rises: heat came through, so the step before gave none.

How a Sonoff TRVZB reports (from recordings): in steps of 0.1 °C, but by itself only once the
reading has moved 0.5 °C. It also reports 1-2 seconds after every valve change. So the
threshold is 0.5 °C, silence says little for the first half hour, and what a step did may only
show just after the next one began. Heat takes 10-30 minutes to reach the sensor. No HA imports.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

# Settled: changed no more than SETTLE_CHANGE over SETTLE_WINDOW, and within SETTLE_ABOVE of
# the room. After SETTLE_MAX the test goes on regardless.
SETTLE_WINDOW = timedelta(minutes=40)
SETTLE_CHANGE = 0.5  # °C
SETTLE_ABOVE = 2.0  # °C
SETTLE_MAX = timedelta(hours=3)
LAST = 40  # percent open
# One percent at a time where a small, steady flow is found, two above that.
LEVELS = (*range(1, 6), *range(6, LAST + 1, 2))
RISE = 0.5  # °C above the lowest reading since the steps began
# The rise compared with the room, which may warm a little too. Less than RISE, because the
# TRV reports per 0.5 °C: a real rise of exactly that much was missed over 0.03 °C.
RISE_ABOVE = 0.3
# A rise this soon after a step is from the step before: the TRV reports right after a valve
# change, and new heat takes minutes to reach it.
TOO_SOON = timedelta(seconds=90)
# Recorded minutes further apart than this don't show that the valve stayed shut in between.
MAX_GAP = timedelta(minutes=10)


@dataclass
class DeadBandTest:
    """One run of the test. Call `step` every minute until `finished`."""

    last: int = LAST  # never opens further than this
    hold: timedelta = timedelta(minutes=40)  # how long it waits at each opening
    finished: bool = field(default=False, init=False)
    # The dead band in percent; None when the reading never rose.
    result: int | None = field(default=None, init=False)
    level: int = field(default=0, init=False)
    _began: datetime | None = field(default=None, init=False)
    # The lowest reading since the steps began, and the lowest difference with the room.
    _low: float | None = field(default=None, init=False)
    _low_above: float = field(default=0.0, init=False)
    # The last reading, and its difference with the room when it came in: a reading can be
    # an hour old, so it is only compared with the room of that moment.
    _reading: float | None = field(default=None, init=False)
    _above: float = field(default=0.0, init=False)
    _level_since: datetime | None = field(default=None, init=False)
    _history: deque[tuple[datetime, float]] = field(
        default_factory=lambda: deque(maxlen=60), init=False
    )

    def cooled_before(
        self, now: datetime, rows: Iterable[tuple[datetime, float | None, float | None]]
    ) -> None:
        """Count the cooling from before the test: recorded (time, radiator, valve), oldest first.

        Only the last stretch with the valve shut counts. Minutes in which the TRV was
        offline (after a restart) are skipped, as long as they are few.
        """
        since: datetime | None = None
        for t, radiator, valve in rows:
            if t > now or radiator is None or valve is None:
                continue
            if valve >= 0.5 or (since is not None and t - since > MAX_GAP):
                self._history.clear()
                self._began = None
            since = t
            if valve < 0.5:
                self._began = self._began or t
                self._history.append((t, radiator))
        if since is None or now - since > MAX_GAP:
            self._history.clear()
            self._began = None

    @property
    def settling(self) -> bool:
        """True while the valve is shut and the radiator still has to cool down."""
        return self._low is None

    def step(self, now: datetime, room: float, radiator: float, valve: float | None) -> int:
        """The opening for this minute. `valve` is the last opening that reached the TRV."""
        if radiator != self._reading:
            self._reading, self._above = radiator, radiator - room
        if self._low is None:
            return self._settle(now, room, radiator)
        assert self._level_since is not None
        too_soon = valve != self.level or now - self._level_since <= TOO_SOON
        if too_soon and self.level == LEVELS[0]:
            # The first step brings a fresh reading: start from that.
            self._low, self._low_above = radiator, self._above
        self._low = min(self._low, radiator)
        self._low_above = min(self._low_above, self._above)
        # Both: sunshine warms the room and the TRV alike, and a cooling room isn't heat.
        at = LEVELS.index(self.level)
        if (
            radiator - self._low >= RISE - 0.01
            and self._above - self._low_above >= RISE_ABOVE - 0.01
        ):
            before = at - (2 if too_soon else 1)
            self.result = LEVELS[before] if before >= 0 else 0
            return self._finish()
        if valve != self.level:
            self._level_since = now  # not there yet: this step's wait starts later
        elif now - self._level_since >= self.hold:
            if at + 1 == len(LEVELS) or LEVELS[at + 1] > self.last:
                return self._finish()
            self.level = LEVELS[at + 1]
            self._level_since = now
        return self.level

    def _settle(self, now: datetime, room: float, radiator: float) -> int:
        self._began = self._began or now
        self._history.append((now, radiator))
        waited = now - self._began
        window = [v for t, v in self._history if now - t <= SETTLE_WINDOW]
        settled = (
            waited >= SETTLE_WINDOW
            and max(window) - min(window) <= SETTLE_CHANGE + 0.01
            and radiator - room <= SETTLE_ABOVE
        )
        if not settled and waited < SETTLE_MAX:
            return 0
        if self.last < LEVELS[0]:
            return self._finish()
        self._low, self._low_above = radiator, self._above
        self._level_since = now
        self.level = LEVELS[0]
        return self.level

    def _finish(self) -> int:
        self.finished = True
        self.level = 0
        return 0
