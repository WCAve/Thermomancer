"""Open-window detection from the room temperature alone. Pure Python.

A window or door opened in the heating season makes the room temperature fall
faster than anything else does: heating off, a cold evening or a draught take
tens of minutes for half a degree. So a drop of DROP_C within WINDOW_MINUTES
counts as an open window. It counts as closed again once the temperature has
risen RECOVER_C from the lowest point seen, or after MAX_OPEN_MINUTES, so a
false alarm can never keep the valve shut for long.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

DROP_C = 0.5
WINDOW_MINUTES = 6
RECOVER_C = 0.2
MAX_OPEN_MINUTES = 45


@dataclass
class WindowDetector:
    """Feed it one reading per minute; `open` says whether a window seems open."""

    history: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=30))
    opened_at: float | None = None
    lowest: float | None = None

    @property
    def open(self) -> bool:
        """True while a sudden drop is being treated as an open window."""
        return self.opened_at is not None

    def reset(self) -> None:
        """Forget everything: no window open, no history to compare with."""
        self.history.clear()
        self.opened_at = self.lowest = None

    def update(self, ts: float, temperature: float | None) -> bool:
        """Add a reading and return whether a window seems open now."""
        if temperature is None:
            return self.open
        self.history.append((ts, temperature))
        if self.opened_at is not None:
            self.lowest = min(self.lowest if self.lowest is not None else temperature, temperature)
            if (
                temperature >= self.lowest + RECOVER_C
                or ts - self.opened_at >= MAX_OPEN_MINUTES * 60
            ):
                self.opened_at = self.lowest = None
                # Start afresh: the drop that triggered this must not trigger again.
                self.history.clear()
                self.history.append((ts, temperature))
            return self.open
        recent = [t for when, t in self.history if ts - when <= WINDOW_MINUTES * 60]
        if recent and max(recent) - temperature >= DROP_C:
            self.opened_at = ts
            self.lowest = temperature
        return self.open
