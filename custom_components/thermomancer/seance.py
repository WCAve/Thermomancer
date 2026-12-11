"""Séance mode: the experiment planner.

Pure logic, no Home Assistant imports, so it is easy to test. Every minute the
room runtime calls :meth:`SeancePlanner.decide` with the current readings and
applies the returned valve position.

A séance has three phases:

* ``experimenting``: a sequence of valve steps (closed, partly open, fully
  open) with varied durations. Step changes are what make a room's thermal
  behaviour identifiable; the steady closed-loop data a normal thermostat
  produces is not.
* ``recovering``: from ``back_by - recovery_lead`` the valve opens fully until
  the room reaches the return temperature.
* ``finished``: the planner hands the room back.

The comfort band always wins over the experiment: above ``comfort_max`` the
valve closes, below ``comfort_min`` it opens fully. An open window closes it.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

# Valve levels used in experiments (percent). Small openings matter because
# radiator valves pass most of their flow in the first part of their travel.
LEVELS: tuple[int, ...] = (0, 10, 20, 35, 60, 100)
MIN_STEP = timedelta(minutes=30)
MAX_STEP = timedelta(minutes=120)


class Phase(StrEnum):
    """Séance phase."""

    EXPERIMENTING = "experimenting"
    RECOVERING = "recovering"
    FINISHED = "finished"


class Reason(StrEnum):
    """Why the valve got the position it got."""

    EXPERIMENT = "experiment"
    TOO_WARM = "too_warm"
    TOO_COLD = "too_cold"
    WINDOW_OPEN = "window_open"
    RECOVERY = "recovery"
    DONE = "done"


@dataclass(frozen=True)
class SeanceSettings:
    """Limits for one séance."""

    back_by: datetime
    return_temperature: float
    comfort_min: float
    comfort_max: float
    recovery_lead: timedelta


@dataclass(frozen=True)
class Decision:
    """What the planner wants right now."""

    phase: Phase
    valve: int
    reason: Reason


@dataclass
class Step:
    """One planned experiment step."""

    level: int
    until: datetime


@dataclass
class SeancePlanner:
    """Plans and runs one séance."""

    settings: SeanceSettings
    started: datetime
    seed: int | None = None
    _rng: random.Random = field(init=False, repr=False)
    _step: Step | None = field(default=None, init=False)
    _phase: Phase = field(default=Phase.EXPERIMENTING, init=False)

    def __post_init__(self) -> None:
        """Set up the random source."""
        self._rng = random.Random(self.seed)

    @property
    def phase(self) -> Phase:
        """Current phase."""
        return self._phase

    @property
    def recovery_start(self) -> datetime:
        """When reheating starts."""
        return self.settings.back_by - self.settings.recovery_lead

    @property
    def current_step(self) -> Step | None:
        """The experiment step in progress, if any."""
        return self._step

    def _next_step(self, now: datetime, room: float) -> Step:
        previous = self._step.level if self._step else None
        choices = [level for level in LEVELS if level != previous]
        # Favour big jumps: they carry the most information.
        if previous is not None:
            far = [level for level in choices if abs(level - previous) >= 35]
            if far and self._rng.random() < 0.7:
                choices = far
        # Don't plan heating steps when already warm, or closed steps when cold.
        if room >= self.settings.comfort_max - 0.5:
            choices = [level for level in choices if level <= 20] or [0]
        elif room <= self.settings.comfort_min + 0.5:
            choices = [level for level in choices if level >= 35] or [100]
        level = self._rng.choice(choices)
        minutes = self._rng.randint(
            int(MIN_STEP.total_seconds() // 60), int(MAX_STEP.total_seconds() // 60)
        )
        until = min(now + timedelta(minutes=minutes), self.recovery_start)
        return Step(level=level, until=until)

    def decide(self, now: datetime, room: float, window_open: bool = False) -> Decision:
        """Return the valve position for this minute."""
        s = self.settings

        if self._phase is Phase.FINISHED:
            return Decision(Phase.FINISHED, 0, Reason.DONE)

        if now >= s.back_by:
            self._phase = Phase.FINISHED
            return Decision(Phase.FINISHED, 0, Reason.DONE)

        if now >= self.recovery_start:
            self._phase = Phase.RECOVERING

        if self._phase is Phase.RECOVERING:
            if window_open:
                return Decision(self._phase, 0, Reason.WINDOW_OPEN)
            if room >= s.return_temperature:
                self._phase = Phase.FINISHED
                return Decision(Phase.FINISHED, 0, Reason.DONE)
            return Decision(self._phase, 100, Reason.RECOVERY)

        if self._step is None or now >= self._step.until:
            self._step = self._next_step(now, room)

        if window_open:
            return Decision(self._phase, 0, Reason.WINDOW_OPEN)
        if room >= s.comfort_max:
            return Decision(self._phase, 0, Reason.TOO_WARM)
        if room <= s.comfort_min:
            return Decision(self._phase, 100, Reason.TOO_COLD)
        return Decision(self._phase, self._step.level, Reason.EXPERIMENT)
