"""Shower detection from the bathroom humidity. Pure Python, no HA imports.

A shower drives the humidity up by tens of percent within a minute or two (in this
bathroom from about 40 % to 60-77 %), far faster than anything else does. It counts as
started when the humidity rose RISE points within RISE_MINUTES and stands at least
ABOVE points over the lowest reading of the hour before. It counts as over as soon as
the humidity has dropped PEAK_DROP points below its peak (the water stopped; with the
door shut the humidity then falls only slowly), once it is back below the line (the fast
drop when the door opens), or after MAX_MINUTES. So a bathroom that stays humid
afterwards doesn't count as one long shower.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

RISE = 8.0
RISE_MINUTES = 5
ABOVE = 12.0
BASELINE_MINUTES = 60
MAX_MINUTES = 45
PEAK_DROP = 3.0


@dataclass
class ShowerDetector:
    """Feed it one humidity reading per minute; `running` says whether a shower runs."""

    history: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=90))
    started_at: float | None = None
    line: float | None = None  # the humidity a running shower stays above
    peak: float | None = None  # the highest humidity of the running shower

    @property
    def running(self) -> bool:
        """True while a shower is running."""
        return self.started_at is not None

    def update(self, ts: float, humidity: float | None) -> bool:
        """Add a reading and return whether a shower is running now."""
        if humidity is None:
            return self.running
        before = [h for when, h in self.history if ts - when <= BASELINE_MINUTES * 60]
        recent = [h for when, h in self.history if ts - when <= RISE_MINUTES * 60]
        self.history.append((ts, humidity))
        if self.started_at is not None:
            assert self.line is not None and self.peak is not None
            self.peak = max(self.peak, humidity)
            if (
                humidity < self.line
                or humidity <= self.peak - PEAK_DROP
                or ts - self.started_at >= MAX_MINUTES * 60
            ):
                self.started_at = None
            return self.running
        if not before or not recent:
            return False
        baseline = min(before)
        if humidity - min(recent) >= RISE and humidity >= baseline + ABOVE:
            self.started_at = ts
            self.line = baseline + ABOVE
            self.peak = humidity
        return self.running
