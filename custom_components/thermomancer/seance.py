"""Séance mode: the experiment planner.

Pure logic, no Home Assistant imports, so it is easy to test. Every minute the
room runtime calls :meth:`SeancePlanner.decide` with the current readings and
applies the returned valve position.

A séance has three phases:

* ``experimenting``: a sequence of valve steps (closed, partly open, fully
  open) with varied durations. Step changes are what make a room's thermal
  behaviour identifiable; the steady closed-loop data a normal thermostat
  produces is not. Steps are random, but lean towards what the model still
  lacks: given the hours short per kind of data (valve shut, partly open, full
  heat), most steps go to the kind that is furthest behind, long enough to
  count, until the séance has made up the shortfall.
* ``recovering``: from ``back_by - recovery_lead`` the valve opens fully until
  the room reaches the return temperature. A room that is still warmer than that
  at the reheat time needs no reheating: it keeps experimenting until it cools to
  the return temperature (then the séance is done) or back-by arrives.
* ``finished``: the planner hands the room back.

The comfort band always wins over the experiment: above ``comfort_max`` the
valve closes, below ``comfort_min`` it opens fully. An open window closes it.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

# Valve levels used in experiments (percent). Radiator valves pass most of their flow
# in the first part of their travel (on real radiators 20% already gives about full
# heat), so experiments look closely at small openings and only check 100% now and then.
LEVELS: tuple[int, ...] = (0, 2, 4, 6, 8, 10, 12, 15, 20, 25, 30, 100)
# A step this far from the previous one carries a lot of information.
FAR_STEP = 8
# Warm rooms only get these openings or less; cold rooms at least the cold one.
WARM_LEVEL = 4
COLD_LEVEL = 20
MIN_STEP = timedelta(minutes=30)
MAX_STEP = timedelta(minutes=120)
# A step aimed at missing data lasts at least this long: data coverage only counts
# stretches of 30 minutes, and the radiator takes a while to settle after a change.
MIN_TARGET_STEP = timedelta(minutes=45)
# Past the reheat time, a room still this far above the return temperature keeps
# experimenting; once it cools to within this margin, the séance is done.
EXTENSION_MARGIN = 0.2
# Once the comfort band has closed (or opened) the valve, the room must come this far
# back inside the band before the experiment carries on, so the valve doesn't flip
# every minute with sensor noise at the edge.
BAND_MARGIN = 0.3
# How often a step goes to missing data rather than anywhere.
TARGET_SHARE = 0.75
# Which kind of data each level produces (the coverage regimes).
LEVEL_REGIME: dict[int, str] = {
    level: "valve_closed" if level == 0 else "full_heat" if level == 100 else "part_open"
    for level in LEVELS
}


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
    # Hours of data still missing per coverage regime ("valve_closed", ...). Empty: no
    # preference, every level equally likely.
    shortfall: dict[str, float] = field(default_factory=dict)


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
    target: str | None = None  # the coverage regime this step fills, if aimed


@dataclass
class SeancePlanner:
    """Plans and runs one séance."""

    settings: SeanceSettings
    started: datetime
    seed: int | None = None
    _rng: random.Random = field(init=False, repr=False)
    _step: Step | None = field(default=None, init=False)
    _phase: Phase = field(default=Phase.EXPERIMENTING, init=False)
    _remaining: dict[str, float] = field(init=False)
    _clamp: Reason | None = field(default=None, init=False)
    # Experimenting past the reheat time, because the room was still warm enough.
    extended: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        """Set up the random source and what is still missing."""
        self._rng = random.Random(self.seed)
        self._remaining = {k: v for k, v in self.settings.shortfall.items() if v > 0}

    @property
    def remaining(self) -> dict[str, float]:
        """Hours still missing per regime, less what this séance has collected."""
        return {k: round(v, 2) for k, v in self._remaining.items() if v > 0}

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
        # Don't plan heating steps when already warm, or closed steps when cold.
        if room >= self.settings.comfort_max - 0.5:
            choices = [level for level in choices if level <= WARM_LEVEL] or [0]
        elif room <= self.settings.comfort_min + 0.5:
            choices = [level for level in choices if level >= COLD_LEVEL] or [100]
        # Most steps go to data the model still lacks ...
        target = self._pick_target(choices)
        if target is not None:
            choices = [level for level in choices if LEVEL_REGIME[level] == target]
        # ... and big jumps are favoured: they carry the most information.
        if previous is not None:
            far = [level for level in choices if abs(level - previous) >= FAR_STEP]
            if far and self._rng.random() < 0.7:
                choices = far
        level = self._rng.choice(choices)
        shortest = MIN_TARGET_STEP if target is not None else MIN_STEP
        minutes = self._rng.randint(
            int(shortest.total_seconds() // 60), int(MAX_STEP.total_seconds() // 60)
        )
        end = self.settings.back_by if self.extended else self.recovery_start
        until = min(now + timedelta(minutes=minutes), end)
        return Step(level=level, until=until, target=target)

    def _pick_target(self, choices: list[int]) -> str | None:
        """Most of the time, a regime that is still short, weighted by how short."""
        open_regimes = {
            k: v
            for k, v in self._remaining.items()
            if v > 0 and any(LEVEL_REGIME[level] == k for level in choices)
        }
        if not open_regimes or self._rng.random() >= TARGET_SHARE:
            return None
        keys = sorted(open_regimes)
        return self._rng.choices(keys, weights=[open_regimes[k] for k in keys])[0]

    def decide(self, now: datetime, room: float, window_open: bool = False) -> Decision:
        """Return the valve position for this minute."""
        s = self.settings

        if self._phase is Phase.FINISHED:
            return Decision(Phase.FINISHED, 0, Reason.DONE)

        if now >= s.back_by:
            self._phase = Phase.FINISHED
            return Decision(Phase.FINISHED, 0, Reason.DONE)

        if now >= self.recovery_start and self._phase is Phase.EXPERIMENTING:
            if room < s.return_temperature:
                self._phase = Phase.RECOVERING
            elif room < s.return_temperature + EXTENSION_MARGIN:
                # Experimented on past the reheat time until the room cooled to the
                # return temperature: it is warm enough, so the séance is done.
                self._phase = Phase.FINISHED
                return Decision(Phase.FINISHED, 0, Reason.DONE)
            elif not self.extended:
                # Still warm enough: nothing to reheat, so keep experimenting until the
                # room cools to the return temperature or back-by arrives.
                self.extended = True
                self._step = None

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
            self._clamp = Reason.TOO_WARM
        elif room <= s.comfort_min:
            self._clamp = Reason.TOO_COLD
        elif (self._clamp is Reason.TOO_WARM and room <= s.comfort_max - BAND_MARGIN) or (
            self._clamp is Reason.TOO_COLD and room >= s.comfort_min + BAND_MARGIN
        ):
            self._clamp = None
        if self._clamp is Reason.TOO_WARM:
            return Decision(self._phase, 0, Reason.TOO_WARM)
        if self._clamp is Reason.TOO_COLD:
            return Decision(self._phase, 100, Reason.TOO_COLD)
        regime = LEVEL_REGIME[self._step.level]
        if regime in self._remaining:
            self._remaining[regime] -= 1 / 60  # decide() runs once a minute
        return Decision(self._phase, self._step.level, Reason.EXPERIMENT)
