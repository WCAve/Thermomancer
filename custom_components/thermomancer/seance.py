"""Séance mode: targeted tests while you're out.

Pure logic, no Home Assistant imports, so it is easy to test. Every minute the
room runtime calls :meth:`SeancePlanner.decide` with the current readings and
applies the returned valve position.

A séance runs up to three short tests, each with a clear answer, instead of random
valve steps (which never settle and carry heat over from one step to the next):

* **Opening test** (``opening``), when the room's valve hasn't been measured yet:
  with the valve shut until the radiator has settled, it then opens the valve in
  small steps (4%, 6%, 8% ... up to 40%, 20 minutes each) until the TRV's reading
  rises. Radiator valves pass nothing at all below some opening (on the radiators
  measured so far between 12% and 25%); below that, asking for "a little heat" does
  nothing. The result is the room's dead band: the largest opening that gave no heat.
* **Cool-down test** (``cooldown``): the valve stays shut and the room cools. Gives
  how fast the room loses heat (its time constant against the outdoor temperature).
* **Warm-up test** (``warmup``): the reheat itself. From ``back_by`` minus the time it
  needs, the valve opens fully until the room is back at the return temperature.
  Gives the delay before the room starts to warm and how fast it then warms, which
  times the next reheat: once known, the reheat starts as late as it can, judged
  every minute from the room's temperature, instead of a fixed time before back-by.

A room still warmer than the return temperature when reheating would start has
nothing to reheat: it keeps cooling until it reaches the return temperature (then the
séance is done) or back-by arrives.

While a séance experiments, something outside (an AI assistant, say) may **guide** it:
:meth:`SeancePlanner.guide` holds a valve opening for a limited time instead of the
scripted tests. An instruction always expires, after which the scripted tests carry on,
so a guide that disappears leaves an ordinary séance. The reheat can't be guided.

The comfort band always wins: above ``comfort_max`` the valve closes, below
``comfort_min`` it opens fully. An open window closes it.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

# Opening test: the valve is shut until the TRV's reading has settled (changed no more
# than SETTLE_CHANGE over SETTLE_WINDOW, and is within SETTLE_ABOVE of the room), for at
# most SETTLE_MAX. Then it steps up from OPENING_FIRST by OPENING_STEP every
# OPENING_HOLD, up to OPENING_LAST, until the reading rises OPENING_RISE above where it
# settled.
SETTLE_WINDOW = timedelta(minutes=15)
SETTLE_CHANGE = 0.3
SETTLE_ABOVE = 4.0
SETTLE_MAX = timedelta(minutes=90)
OPENING_FIRST = 4
OPENING_STEP = 2
OPENING_LAST = 40
OPENING_HOLD = timedelta(minutes=20)
OPENING_RISE = 1.0
# The opening test needs about this long; with less time before the reheat it waits
# for another séance.
OPENING_BUDGET = timedelta(hours=3)
# A cool-down shorter than this, or cooling less than this, says too little.
COOLDOWN_MIN = timedelta(hours=2)
COOLDOWN_MIN_DROP = 0.3
# Warm-up: the room counts as warming once it is this far above where reheating
# started; a warm-up rising less than WARMUP_MIN_RISE in total says too little.
WARMUP_START_RISE = 0.2
WARMUP_MIN_RISE = 0.5
# Reheat timing from a measured warm-up: the time it should take, times this factor,
# plus this margin.
REHEAT_FACTOR = 1.25
REHEAT_MARGIN = timedelta(minutes=15)
# Past the reheat time, a room still this far above the return temperature keeps
# cooling; once it cools to within this margin, the séance is done.
EXTENSION_MARGIN = 0.2
# Once the comfort band has closed (or opened) the valve, the room must come this far
# back inside the band before the test carries on, so the valve doesn't flip every
# minute with sensor noise at the edge.
BAND_MARGIN = 0.3
# How long one guided instruction may hold the valve before it must be renewed.
GUIDE_MIN = timedelta(minutes=5)
GUIDE_MAX = timedelta(minutes=60)


class Phase(StrEnum):
    """Séance phase."""

    EXPERIMENTING = "experimenting"  # the opening and cool-down tests
    RECOVERING = "recovering"  # the reheat, which is the warm-up test
    FINISHED = "finished"


class SeanceTest(StrEnum):
    """The test in progress."""

    OPENING = "opening"
    COOLDOWN = "cooldown"
    WARMUP = "warmup"
    GUIDED = "guided"  # an outside instruction holds the valve


class Reason(StrEnum):
    """Why the valve got the position it got."""

    EXPERIMENT = "experiment"
    GUIDED = "guided"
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
    # Hours of data still missing per coverage regime ("valve_closed", ...), shown
    # while the séance runs.
    shortfall: dict[str, float] = field(default_factory=dict)
    # Run the opening test first (the room's valve hasn't been measured yet).
    measure_opening: bool = True
    # A measured warm-up: °C per hour once warming, and the delay before that.
    warmup_rate: float | None = None
    warmup_delay: timedelta | None = None


@dataclass(frozen=True)
class Decision:
    """What the planner wants right now."""

    phase: Phase
    valve: int
    reason: Reason


@dataclass(frozen=True)
class Guide:
    """One outside instruction: hold this opening until then."""

    valve: int
    since: datetime
    until: datetime
    reason: str = ""


def regime_of(valve: float) -> str:
    """Which kind of data (coverage regime) a valve position produces."""
    if valve <= 0:
        return "valve_closed"
    if valve >= 80:
        return "full_heat"
    return "part_open"


@dataclass
class SeancePlanner:
    """Plans and runs one séance."""

    settings: SeanceSettings
    started: datetime
    _phase: Phase = field(default=Phase.EXPERIMENTING, init=False)
    test: SeanceTest = field(default=SeanceTest.COOLDOWN, init=False)
    _remaining: dict[str, float] = field(init=False)
    _clamp: Reason | None = field(default=None, init=False)
    # Cooling past the reheat time, because the room was still warm enough.
    extended: bool = field(default=False, init=False)
    # What the tests found, filled in as each one finishes (see the module docstring):
    # dead_band (percent, or None when the reading never rose), opening_found, cool_tau_h,
    # warmup_rate, warmup_delay_min.
    results: dict[str, float | bool | None] = field(default_factory=dict, init=False)
    # Opening test state.
    _settle_since: datetime | None = field(default=None, init=False)
    _rad_history: deque[tuple[datetime, float]] = field(
        default_factory=lambda: deque(maxlen=120), init=False
    )
    _baseline: float | None = field(default=None, init=False)
    _level: int = field(default=0, init=False)
    _level_since: datetime | None = field(default=None, init=False)
    # Cool-down and warm-up measurements: (time, room, outdoor) at the start.
    _cool_start: tuple[datetime, float, float | None] | None = field(default=None, init=False)
    _outdoor_sum: float = field(default=0.0, init=False)
    _outdoor_n: int = field(default=0, init=False)
    _warm_start: tuple[datetime, float] | None = field(default=None, init=False)
    _warm_moving: tuple[datetime, float] | None = field(default=None, init=False)
    _last_room: float | None = field(default=None, init=False)
    # The outside instruction in force, and whether it cut the opening test short.
    guidance: Guide | None = field(default=None, init=False)
    _opening_cut_short: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        """Set up what is still missing and the first test."""
        self._remaining = {k: v for k, v in self.settings.shortfall.items() if v > 0}
        if (
            self.settings.measure_opening
            and self.settings.back_by - self.settings.recovery_lead - self.started >= OPENING_BUDGET
        ):
            self.test = SeanceTest.OPENING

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
        """When reheating starts (an estimate while it depends on the room's cooling)."""
        return self.settings.back_by - self._reheat_needs(self._last_room)

    def _reheat_needs(self, room: float | None) -> timedelta:
        """How long before back-by the reheat must start, from the room as it is now."""
        s = self.settings
        if s.warmup_rate is None or s.warmup_rate <= 0 or room is None:
            return s.recovery_lead
        deficit = max(0.0, s.return_temperature - room)
        hours = deficit / s.warmup_rate * REHEAT_FACTOR
        delay = s.warmup_delay or timedelta()
        return delay + timedelta(hours=hours) + REHEAT_MARGIN

    # --------------------------------------------------------------- guidance

    def guide(self, now: datetime, valve: int, hold: timedelta, reason: str = "") -> str | None:
        """Hold `valve` for `hold` instead of the scripted tests; a new call replaces it.

        Returns why it can't, or None. The comfort band and an open window still win,
        and the reheat starts when it is due whatever the instruction says.
        """
        if self._phase is not Phase.EXPERIMENTING or now >= self.recovery_start:
            return "the experiments are over; the séance is reheating or finishing"
        if not 0 <= valve <= 100:
            return "the valve must be between 0 and 100%"
        if not GUIDE_MIN <= hold <= GUIDE_MAX:
            return "the hold must be between 5 and 60 minutes"
        if self.test is SeanceTest.OPENING:
            self._opening_cut_short = True
        self.guidance = Guide(valve, now, now + hold, reason)
        self.test = SeanceTest.GUIDED
        self._cool_start = None  # the cool-down measurement needs an undisturbed room
        return None

    def _end_guidance(self, now: datetime) -> None:
        """Back to the scripted tests: the opening test from the start if it still fits."""
        self.guidance = None
        self.test = SeanceTest.COOLDOWN
        if self._opening_cut_short and self.recovery_start - now >= OPENING_BUDGET:
            self.test = SeanceTest.OPENING
            self._settle_since = self._baseline = self._level_since = None
            self._level = 0
            self._rad_history.clear()
        self._opening_cut_short = False

    # ------------------------------------------------------------------ tests

    def _opening_valve(self, now: datetime, room: float, radiator: float | None) -> int:
        """The opening test's valve for this minute (moves on to cooling when done)."""
        if radiator is None:
            self._finish_opening(now, room, found=None)
            return 0
        self._rad_history.append((now, radiator))
        if self._baseline is None:
            if self._settle_since is None:
                self._settle_since = now
            window = [v for t, v in self._rad_history if now - t <= SETTLE_WINDOW]
            settled = (
                now - self._settle_since >= SETTLE_WINDOW
                and max(window) - min(window) <= SETTLE_CHANGE
                and radiator - room <= SETTLE_ABOVE
            )
            if settled or now - self._settle_since >= SETTLE_MAX:
                self._baseline = radiator
                self._level = OPENING_FIRST
                self._level_since = now
            else:
                return 0
        assert self._level_since is not None
        if radiator - self._baseline >= OPENING_RISE:
            # Heat came through at this opening; the last step below it gave none.
            self._finish_opening(now, room, found=max(0, self._level - OPENING_STEP))
            return 0
        if now - self._level_since >= OPENING_HOLD:
            if self._level >= OPENING_LAST:
                self._finish_opening(now, room, found=None)
                return 0
            self._level += OPENING_STEP
            self._level_since = now
        return self._level

    def _finish_opening(self, now: datetime, room: float, found: int | None) -> None:
        self.results["dead_band"] = found
        self.results["opening_found"] = found is not None
        self.test = SeanceTest.COOLDOWN
        self._cool_start = None

    def _track_cooldown(self, now: datetime, room: float, outdoor: float | None) -> None:
        if self._cool_start is None:
            self._cool_start = (now, room, outdoor)
            self._outdoor_sum, self._outdoor_n = 0.0, 0
        if outdoor is not None:
            self._outdoor_sum += outdoor
            self._outdoor_n += 1

    def _finish_cooldown(self, now: datetime, room: float) -> None:
        """Turn the cool-down into a time constant against the outdoor temperature."""
        start = self._cool_start
        self._cool_start = None
        if start is None or self._outdoor_n == 0:
            return
        t0, room0, _ = start
        outdoor = self._outdoor_sum / self._outdoor_n
        if now - t0 < COOLDOWN_MIN or room0 - room < COOLDOWN_MIN_DROP:
            return
        if room0 - outdoor <= 1.0 or room - outdoor <= 0.5:
            return
        ratio = (room0 - outdoor) / (room - outdoor)
        if ratio <= 1.0:
            return
        hours = (now - t0).total_seconds() / 3600
        self.results["cool_tau_h"] = round(hours / math.log(ratio), 1)

    def _track_warmup(self, now: datetime, room: float) -> None:
        if self._warm_start is None:
            self._warm_start = (now, room)
        if self._warm_moving is None and room >= self._warm_start[1] + WARMUP_START_RISE:
            self._warm_moving = (now, room)

    def _finish_warmup(self, now: datetime, room: float) -> None:
        start, moving = self._warm_start, self._warm_moving
        if start is None or moving is None or room - start[1] < WARMUP_MIN_RISE:
            return
        hours = (now - moving[0]).total_seconds() / 3600
        if hours < 0.25:
            return
        self.results["warmup_rate"] = round((room - moving[1]) / hours, 2)
        self.results["warmup_delay_min"] = round((moving[0] - start[0]).total_seconds() / 60)

    # ------------------------------------------------------------------ decide

    def decide(
        self,
        now: datetime,
        room: float,
        window_open: bool = False,
        radiator: float | None = None,
        outdoor: float | None = None,
    ) -> Decision:
        """Return the valve position for this minute."""
        s = self.settings
        self._last_room = room

        if self._phase is Phase.FINISHED:
            return Decision(Phase.FINISHED, 0, Reason.DONE)

        if now >= s.back_by:
            return self._finish(now, room)

        if self.guidance is not None and (now >= self.guidance.until or now >= self.recovery_start):
            self._end_guidance(now)

        if self._phase is Phase.EXPERIMENTING and now >= self.recovery_start:
            if room < s.return_temperature:
                if self.test is SeanceTest.OPENING:
                    self._finish_opening(now, room, found=None)
                    self.results.pop("dead_band", None)  # not finished: no answer
                    self.results.pop("opening_found", None)
                self._finish_cooldown(now, room)
                self._phase = Phase.RECOVERING
                self.test = SeanceTest.WARMUP
            elif room < s.return_temperature + EXTENSION_MARGIN:
                # Cooled on past the reheat time to the return temperature: warm
                # enough, so the séance is done.
                return self._finish(now, room)
            elif not self.extended:
                # Still warm enough: nothing to reheat. Keep cooling until the room
                # reaches the return temperature or back-by arrives.
                self.extended = True

        if self._phase is Phase.RECOVERING:
            if window_open:
                return Decision(self._phase, 0, Reason.WINDOW_OPEN)
            self._track_warmup(now, room)
            if room >= s.return_temperature:
                return self._finish(now, room)
            return self._count(Decision(self._phase, 100, Reason.RECOVERY))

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
        if self._clamp is Reason.TOO_COLD:
            self._cool_start = None  # heating spoils the cool-down measurement
            return Decision(self._phase, 100, Reason.TOO_COLD)

        if self.test is SeanceTest.OPENING:
            if self._clamp is Reason.TOO_WARM or room >= s.comfort_max - 0.5:
                # Too warm to open the valve further: no answer this time.
                self.test = SeanceTest.COOLDOWN
                self._cool_start = None
            else:
                valve = self._opening_valve(now, room, radiator)
                if self.test is SeanceTest.OPENING:
                    return self._count(Decision(self._phase, valve, Reason.EXPERIMENT))
        if self._clamp is Reason.TOO_WARM:
            return Decision(self._phase, 0, Reason.TOO_WARM)
        if self.guidance is not None:
            return self._count(Decision(self._phase, self.guidance.valve, Reason.GUIDED))
        self._track_cooldown(now, room, outdoor)
        return self._count(Decision(self._phase, 0, Reason.EXPERIMENT))

    def _count(self, decision: Decision) -> Decision:
        regime = regime_of(decision.valve)
        if regime in self._remaining:
            self._remaining[regime] -= 1 / 60  # decide() runs once a minute
        return decision

    def _finish(self, now: datetime, room: float) -> Decision:
        if self._phase is Phase.RECOVERING:
            self._finish_warmup(now, room)
        elif self.test is SeanceTest.COOLDOWN:
            self._finish_cooldown(now, room)
        self._phase = Phase.FINISHED
        return Decision(Phase.FINISHED, 0, Reason.DONE)
