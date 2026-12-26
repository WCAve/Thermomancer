"""Heating control: schedule, predictive planner, PI fallback and safety. No HA imports.

The planner (model predictive control) looks 6 hours ahead in 5-minute steps. The
valve is held for 30-minute blocks at one of a few levels; coordinate descent picks
the levels that keep the room on its schedule (pre-heating included), weighing
overshoot above undershoot and both above energy and valve movement. Only the first
block is applied; the plan is redone every 5 minutes. A correction for how far the
model has lately been off is added to its forecasts, so a model that is a little wrong
still brings the room to its target instead of settling just short of it.

When the model isn't trusted, a PI controller with feed-forward from other heat
sources takes over. Safety rules wrap whichever one runs.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from typing import Any

from .model import (
    DOOR_HOLD_STEPS,
    DT_HOURS,
    SHOWER_HOLD_STEPS,
    STEP_SECONDS,
    ModelFit,
    follow_wall,
)

PRESET_COMFORT = "comfort"
PRESET_ECO = "eco"
PRESET_AWAY = "away"
PRESETS = (PRESET_COMFORT, PRESET_ECO, PRESET_AWAY)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

HORIZON_STEPS = 72  # 6 hours
BLOCK_STEPS = 6  # 30 minutes
LEVELS = (0.0, 0.1, 0.2, 0.35, 0.6, 1.0)
SWEEPS = 3
DEADBAND = 0.1  # °C either side of target that costs nothing
W_UNDER = 10.0
W_OVER = 20.0
W_ENERGY = 0.02
W_MOVE = 0.05

# Valve used when the room temperature can't be trusted: some heat, never a lot.
# Heat share (percent of full heat) held while the room sensor is silent or dead.
SAFE_HEAT = 30.0
# The valve curve: no heat up to the dead band (percent open), then heat share =
# 1 - (1 - x)^n over the rest of the travel (x = 0 at the dead band, 1 fully open). Real
# radiator valves pass nothing below 12-15% and nearly all their heat by 25%; a room's
# own dead band comes from the séance's opening test.
DEFAULT_DEAD_BAND = 12.0
DEFAULT_CURVE_N = 6.0


def valve_for_heat(
    heat: float, n: float = DEFAULT_CURVE_N, dead_band: float = DEFAULT_DEAD_BAND
) -> float:
    """Valve opening (percent) that gives `heat` percent of full heat."""
    share = min(1.0, max(0.0, heat / 100))
    if share <= 0.0:
        return 0.0
    if share >= 1.0:
        return 100.0
    dead = min(90.0, max(0.0, dead_band))
    x = 1.0 - (1.0 - share) ** (1.0 / max(n, 1.0))
    # The TRV takes whole percents; any heat at all needs at least one past the dead band.
    return float(max(round(dead + (100.0 - dead) * x), math.floor(dead) + 1))


SAFE_VALVE = valve_for_heat(SAFE_HEAT)
# A room's own curve is trusted once it has this many hours at small openings.
CURVE_MIN_HOURS = 4.0


def curve_from_fit(fit: ModelFit | None, proven: bool = False) -> float:
    """The room's learned valve curve once its model has passed shadow mode and has seen
    enough small openings, else the default. A curve learned mostly from big openings
    says little about the small ones, which is where the heat is decided, and an
    unproven model can get it badly wrong (one fitted 20% open as a third of full heat
    in a room where 20% gave all of it)."""
    if (
        fit is None
        or not fit.usable
        or not proven
        or fit.coverage.get("part_open", 0.0) < CURVE_MIN_HOURS
        or not math.isfinite(n := fit.coefficients.get("n", float("nan")))
    ):
        return DEFAULT_CURVE_N
    return n


# ------------------------------------------------------------------- schedule


@dataclass(frozen=True)
class ScheduleEntry:
    """From this time on these days, use this preset."""

    days: tuple[int, ...]  # 0 = Monday
    at: time
    preset: str

    def as_dict(self) -> dict[str, Any]:
        """For storage and services."""
        return {
            "days": [WEEKDAYS[d] for d in self.days],
            "time": self.at.strftime("%H:%M"),
            "preset": self.preset,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScheduleEntry:
        """Parse {"days": ["mon", ...], "time": "07:00", "preset": "comfort"}."""
        days = data.get("days") or list(WEEKDAYS)
        if isinstance(days, str):
            days = [days]
        indexes = tuple(sorted({WEEKDAYS.index(str(d).lower()[:3]) for d in days}))
        raw = data["time"]
        at = raw if isinstance(raw, time) else time.fromisoformat(str(raw))
        preset = str(data["preset"])
        if preset not in PRESETS:
            raise ValueError(f"unknown preset {preset!r}")
        return cls(indexes, at.replace(second=0, microsecond=0), preset)


DEFAULT_SCHEDULE = (
    ScheduleEntry(tuple(range(7)), time(7, 0), PRESET_COMFORT),
    ScheduleEntry(tuple(range(7)), time(23, 0), PRESET_ECO),
)


@dataclass
class Schedule:
    """A weekly schedule of presets."""

    entries: list[ScheduleEntry] = field(default_factory=lambda: list(DEFAULT_SCHEDULE))

    def _events(self, start: datetime, days: int) -> list[tuple[datetime, str]]:
        """Switch moments from the day before start, for `days` days, in order."""
        out = []
        base = start.replace(hour=0, minute=0, second=0, microsecond=0)
        for offset in range(-7, days + 1):
            day = base + timedelta(days=offset)
            for e in self.entries:
                if day.weekday() in e.days:
                    out.append((day.replace(hour=e.at.hour, minute=e.at.minute), e.preset))
        out.sort(key=lambda x: x[0])
        return out

    def preset_at(self, when: datetime) -> str:
        """The preset in force at a moment."""
        current = PRESET_ECO
        for at, preset in self._events(when, 1):
            if at > when:
                break
            current = preset
        return current

    def next_change(self, when: datetime) -> datetime | None:
        """The next moment the preset changes after `when`."""
        now = self.preset_at(when)
        for at, preset in self._events(when, 8):
            if at > when and preset != now:
                return at
        return None


# ------------------------------------------------------------------ planning


@dataclass(frozen=True)
class PlanInput:
    """What the planner needs, captured on the event loop and handed to the executor."""

    t_room: float
    t_rad: float
    t_out: float | None
    p_kw: float
    targets: Sequence[float]  # one per step, HORIZON_STEPS long
    previous: Sequence[float] = ()  # last plan's block levels, for a warm start
    previous_age_steps: int = 0  # how many 5-minute steps ago that plan was made
    # °C per hour to add to the model's room temperature: how far reality has lately
    # been from the model's predictions (see ShadowScorer.correction).
    correction: float = 0.0
    # The local hour of each step ahead (night setback), an inside door open and a
    # shower running now (held for a while, see model), and the supply-pipe probe.
    hours: Sequence[float] = ()
    door: float = 0.0
    shower: float = 0.0
    t_supply: float | None = None
    # The walls' temperature now (see model); the room's own when unknown.
    t_wall: float | None = None


@dataclass(frozen=True)
class Plan:
    """The chosen valve levels per 30-minute block, and what the model expects."""

    blocks: tuple[float, ...]
    temperatures: tuple[float, ...]
    cost: float

    @property
    def valve(self) -> float:
        """Valve percentage to apply now."""
        return round(100 * self.blocks[0])


def _rollout(fit: ModelFit, inp: PlanInput, blocks: Sequence[float]) -> tuple[float, list[float]]:
    t_room, t_rad = inp.t_room, inp.t_rad
    wall = t_room if inp.t_wall is None else inp.t_wall
    cost = 0.0
    temps = []
    prev = blocks[0]
    for b, u in enumerate(blocks):
        cost += W_MOVE * abs(u - prev) * 100 if b else 0.0
        prev = u
        for k in range(b * BLOCK_STEPS, (b + 1) * BLOCK_STEPS):
            before = t_room
            t_room, t_rad = fit.step(
                t_room,
                t_rad,
                u,
                inp.t_out,
                inp.p_kw,
                hour=inp.hours[k] if k < len(inp.hours) else None,
                door=inp.door if k < DOOR_HOLD_STEPS else 0.0,
                shower=inp.shower if k < SHOWER_HOLD_STEPS else 0.0,
                t_supply=inp.t_supply,
                t_wall=wall,
            )
            wall = follow_wall(wall, before)
            t_room += inp.correction * DT_HOURS
            if not math.isfinite(t_room):
                return math.inf, temps
            temps.append(t_room)
            err = t_room - inp.targets[k]
            if err > DEADBAND:
                cost += W_OVER * (err - DEADBAND) ** 2
            elif err < -DEADBAND:
                cost += W_UNDER * (err + DEADBAND) ** 2
            cost += W_ENERGY * u * 100 * DT_HOURS
    return cost, temps


def plan(fit: ModelFit, inp: PlanInput) -> Plan:
    """Pick valve levels for the next 6 hours. CPU-bound: run in the executor."""
    n_blocks = HORIZON_STEPS // BLOCK_STEPS
    if len(inp.previous) == n_blocks:
        # Start from the last plan, moved on by the time since it was made.
        shift = max(0, inp.previous_age_steps)
        blocks = [
            float(inp.previous[min(n_blocks - 1, (shift + b * BLOCK_STEPS) // BLOCK_STEPS)])
            for b in range(n_blocks)
        ]
    else:
        blocks = [0.0] * n_blocks
    best, _ = _rollout(fit, inp, blocks)
    for _ in range(SWEEPS):
        improved = False
        for b in range(n_blocks):
            for level in LEVELS:
                if level == blocks[b]:
                    continue
                trial = [*blocks[:b], level, *blocks[b + 1 :]]
                cost, _ = _rollout(fit, inp, trial)
                if cost < best - 1e-9:
                    best, blocks, improved = cost, trial, True
        if not improved:
            break
    _, temps = _rollout(fit, inp, blocks)
    return Plan(tuple(blocks), tuple(temps), best)


# ---------------------------------------------------------------- PI fallback


@dataclass
class PIController:
    """Proportional-integral control on the room temperature, in percent of full heat.

    Its output goes through the valve curve (valve_for_heat) to become an opening, so
    each percent asks for the same extra heat whether the valve is nearly shut or open.

    The integral ends up holding the valve opening the room needs to stay at its target
    (its heat loss), so it is kept across restarts and séances rather than learned anew
    each time. With an integral time of 2.5 hours (kp / ki) a lasting shortfall is made
    up within a few hours instead of most of a day.
    """

    kp: float = 40.0  # % of full heat per °C below target
    ki: float = 16.0  # % of full heat per °C·hour
    feed_forward: float = 25.0  # % less per kW of other heat (an oven, a PC) ...
    feed_forward_max: float = 30.0  # ... but never more than this, so none blocks heating
    integral: float = 0.0

    def other_heat(self, p_kw: float) -> float:
        """How much less heat to ask for because of other heat in the room (percent)."""
        return min(self.feed_forward_max, self.feed_forward * max(0.0, p_kw))

    def update(self, target: float, t_room: float, p_kw: float, minutes: float) -> float:
        """New heat share (percent of full heat) after `minutes` minutes."""
        error = target - t_room
        raw = self.kp * error + self.integral - self.other_heat(p_kw)
        # Anti-windup: only integrate when not pushing against a limit, or when the
        # error points away from it.
        at_floor = raw <= 0.0
        at_ceiling = raw >= 100.0
        if not (at_floor or at_ceiling) or (at_floor and error > 0) or (at_ceiling and error < 0):
            self.integral += self.ki * error * minutes / 60
            self.integral = min(100.0, max(-50.0, self.integral))
        return min(100.0, max(0.0, self.kp * error + self.integral - self.other_heat(p_kw)))


# --------------------------------------------------------------------- safety


@dataclass(frozen=True)
class SafetyInput:
    """What the safety rules look at."""

    t_room: float | None
    room_stale: bool
    window_open: bool
    frost: float
    hard_max: float
    safe_valve: float = SAFE_VALVE  # the opening that gives SAFE_HEAT


def apply_safety(valve: float, s: SafetyInput) -> tuple[float, str | None]:
    """Clamp a valve wish by the hard rules. Returns the valve and the rule that won."""
    # Frost protection wins even over an open window: frozen pipes cost more than heat.
    if s.t_room is not None and not s.room_stale and s.t_room < s.frost:
        return 100.0, "frost"
    if s.window_open:
        return 0.0, "window_open"
    if s.room_stale or s.t_room is None:
        return s.safe_valve, "sensor_stale"
    if s.t_room > s.hard_max:
        return 0.0, "too_hot"
    return min(100.0, max(0.0, valve)), None


def targets(
    start: datetime, target_at: Callable[[datetime], float], steps: int = HORIZON_STEPS
) -> list[float]:
    """Target temperature for each of the next steps."""
    return [target_at(start + timedelta(seconds=STEP_SECONDS * (k + 1))) for k in range(steps)]


def forecast_pi(
    fit: ModelFit,
    pi: PIController,
    t_room: float,
    t_rad: float,
    t_out: float | None,
    p_kw: float,
    goals: Sequence[float],
    correction: float = 0.0,
    *,
    hours: Sequence[float] = (),
    door: float = 0.0,
    shower: float = 0.0,
    t_supply: float | None = None,
    t_wall: float | None = None,
    curve_n: float = DEFAULT_CURVE_N,
    dead_band: float = DEFAULT_DEAD_BAND,
) -> list[float]:
    """Room temperature per step ahead with the PI controller doing what it will do.

    The controller is copied, so the real one isn't touched. One entry per target.
    `correction` (°C per hour) is added as in the planner.
    """
    pi = replace(pi)
    wall = t_room if t_wall is None else t_wall
    out = []
    for k, target in enumerate(goals):
        heat = pi.update(target, t_room, p_kw, STEP_SECONDS / 60)
        u = valve_for_heat(heat, curve_n, dead_band) / 100
        before = t_room
        t_room, t_rad = fit.step(
            t_room,
            t_rad,
            u,
            t_out,
            p_kw,
            hour=hours[k] if k < len(hours) else None,
            door=door if k < DOOR_HOLD_STEPS else 0.0,
            shower=shower if k < SHOWER_HOLD_STEPS else 0.0,
            t_supply=t_supply,
            t_wall=wall,
        )
        wall = follow_wall(wall, before)
        t_room += correction * DT_HOURS
        if not math.isfinite(t_room):
            break
        out.append(t_room)
    return out
