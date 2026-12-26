"""Shadow mode: score the room model against what really happens. Pure Python, no HA imports.

Every 5 minutes the scorer closes a step of averaged readings. For the steps that
started 1 and 3 hours earlier it replays the model over the inputs that really
occurred and compares the result with the room temperature now:

- when the valve position was known for the whole stretch (a séance, or Thermomancer
  controlling the room), the full model runs, radiator included;
- otherwise the TRV moved its valve by itself, so the measured radiator temperature
  is fed in and only the room part is tested.

Errors are kept for 7 days, together with the error of "the temperature stays the
same". The shadow gate passes when a full week has been scored, 3-hour errors are
within the roadmap's ±0.3 °C, and the model beats persistence.

The scorer also makes the live forecast shown on the room's sensors: from now, with
the current heating effort, outdoor temperature and heat sources held.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .model import (
    DOOR_HOLD_STEPS,
    DT_HOURS,
    GATE_RMSE_3H,
    H1,
    H3,
    SHOWER_HOLD_STEPS,
    STEP_SECONDS,
    ModelFit,
    follow_wall,
)

GATE_DAYS = 7.0
# Keep a little more than the gate's week, so a full week can actually be seen.
KEEP_SECONDS = GATE_DAYS * 86400 + 3600
# The gate also needs this many 3-hour scores in that week: about half of all the
# 5-minute steps, so a few scores a week apart (after an outage, say) don't pass.
GATE_MIN_SCORED_3H = 1000
# Steps of history kept for replays: 3 hours plus one.
# Steps after a shower or the airco that still count as unexplained (the heat lingers),
# as in the model's training.
LINGER_STEPS = 6
BUFFER_STEPS = H3 + 1 + LINGER_STEPS
# Minutes needed in a step before it counts.
MIN_MINUTES = 3
# The planner's correction: the average 1-hour replay error over this many seconds, from
# at least CORRECTION_MIN_SCORES replays, never more than CORRECTION_MAX °C per hour.
CORRECTION_WINDOW = 2 * 3600
CORRECTION_MIN_SCORES = 6
CORRECTION_MAX = 1.0


@dataclass
class StepObs:
    """Averaged readings for one 5-minute step."""

    step: int
    t_room: float | None
    t_rad: float | None
    t_out: float | None
    u: float | None  # 0..1 when known for the whole step
    p_kw: float
    window_open: bool
    p_air: float = 0.0  # air conditioner kW, + heating, - cooling
    hour: float | None = None  # local hour the step started
    door: float = 0.0  # share of the step an inside door was open
    shower: float = 0.0  # share of the step a shower ran
    t_sup: float | None = None  # supply-pipe probe, °C
    wall: float | None = None  # the walls' temperature (see model)


@dataclass
class _Acc:
    step: int
    n: int = 0
    rooms: list[float] = field(default_factory=list)
    rads: list[float] = field(default_factory=list)
    outs: list[float] = field(default_factory=list)
    us: list[float | None] = field(default_factory=list)
    ps: list[float] = field(default_factory=list)
    airs: list[float] = field(default_factory=list)
    doors: list[float] = field(default_factory=list)
    showers: list[float] = field(default_factory=list)
    sups: list[float] = field(default_factory=list)
    hour: float | None = None
    window: bool = False


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


@dataclass
class ShadowStats:
    """Rolling 7-day scores."""

    rmse_1h: float | None
    rmse_3h: float | None
    persistence_1h: float | None
    persistence_3h: float | None
    scored_1h: int
    scored_3h: int
    days: float  # span of the scores, rounded for display
    seconds: float = 0.0  # the same span, exact

    @property
    def passed(self) -> bool:
        """A week scored, within ±0.3 °C at 3 hours, and better than persistence."""
        return (
            self.seconds >= GATE_DAYS * 86400
            and self.scored_3h >= GATE_MIN_SCORED_3H
            and self.rmse_3h is not None
            and self.persistence_3h is not None
            and self.rmse_3h <= GATE_RMSE_3H
            and self.rmse_3h < self.persistence_3h
        )


def _unknown_input(window: Sequence[StepObs], fit: ModelFit) -> bool:
    """True when something the model hasn't learned yet happened during the window.

    The window passed in starts LINGER_STEPS early, so a shower or airco run that ended
    up to half an hour before the replay starts counts too (the room is still warm).

    A shower, an air conditioner running or an inside door open, while the model has no
    term for it: the replay would miss by however much that warmed or cooled the room
    (a shower once took a small bathroom from 22 to 28 °C). Such replays say nothing
    about whether the model drifted, so they aren't scored. Once the model uses the
    term, they count again.
    """
    k = fit.coefficients
    shower = k.get("s", 0.0) > 0
    door = k.get("o", 0.0) != 0
    airco = k.get("h", 0.0) > 0 or k.get("k", 0.0) > 0
    return any(
        (o.shower > 0 and not shower) or (o.door > 0 and not door) or (o.p_air and not airco)
        for o in window
    )


class ShadowScorer:
    """Collects minutes into steps, replays the model and keeps the errors."""

    def __init__(self) -> None:
        """Start empty."""
        self.buffer: deque[StepObs] = deque(maxlen=BUFFER_STEPS)
        # (ts, horizon steps, predicted, actual, temperature at the start)
        self.errors: deque[tuple[float, int, float, float, float]] = deque()
        self._acc: _Acc | None = None
        # The walls' temperature now, the step it is for, and the fit it started from.
        self.wall: float | None = None
        self._wall_step: int | None = None
        self._wall_fit: float | None = None

    # ---------------------------------------------------------------- storage

    def as_dict(self) -> dict[str, Any]:
        """Errors for the state store (the step buffer is rebuilt after a restart)."""
        return {"errors": [list(e) for e in self.errors]}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ShadowScorer:
        """Load what as_dict wrote."""
        scorer = cls()
        for e in (data or {}).get("errors", []):
            if len(e) != 5:
                continue  # older format without the temperatures themselves
            ts, h, pred, actual, start = e
            scorer.errors.append((float(ts), int(h), float(pred), float(actual), float(start)))
        return scorer

    # ------------------------------------------------------------------ input

    def add_minute(
        self,
        ts: float,
        t_room: float | None,
        t_rad: float | None,
        t_out: float | None,
        valve: float | None,
        p_w: float | None,
        window_open: bool,
        fit: ModelFit | None,
        p_air: float = 0.0,
        *,
        hour: float | None = None,
        door: bool | None = None,
        shower: bool | None = None,
        t_supply: float | None = None,
    ) -> bool:
        """Add one minute. Returns True when a step closed (and was scored)."""
        step = int(ts // STEP_SECONDS)
        closed = False
        if self._acc is not None and self._acc.step != step:
            self._close(self._acc, ts, fit)
            closed = True
            self._acc = None
        if self._acc is None:
            self._acc = _Acc(step, hour=hour)
        acc = self._acc
        acc.n += 1
        if t_room is not None:
            acc.rooms.append(t_room)
        if t_rad is not None:
            acc.rads.append(t_rad)
        if t_out is not None:
            acc.outs.append(t_out)
        acc.us.append(None if valve is None else valve / 100.0)
        acc.ps.append((p_w or 0.0) / 1000.0)
        acc.airs.append(p_air)
        acc.doors.append(float(door or False))
        acc.showers.append(float(shower or False))
        if t_supply is not None:
            acc.sups.append(t_supply)
        acc.window = acc.window or window_open
        return closed

    def _follow_wall(self, step: int, t_room: float | None, fit: ModelFit | None) -> None:
        """Move the walls' temperature along with the room.

        Every new fit knows it from the whole learning window, so it starts there again:
        after a restart nothing has to be remembered.
        """
        if fit is not None and fit.wall is not None and fit.fitted_at != self._wall_fit:
            self.wall, self._wall_step = fit.wall, fit.wall_step
            self._wall_fit = fit.fitted_at
        if t_room is None:
            return
        steps = 1 if self._wall_step is None else step - self._wall_step
        if steps > 0:
            self.wall = follow_wall(self.wall, t_room, steps)
            self._wall_step = step

    def _close(self, acc: _Acc, now: float, fit: ModelFit | None) -> None:
        if acc.n < MIN_MINUTES:
            return
        self._follow_wall(acc.step, _mean(acc.rooms), fit)
        known = [u for u in acc.us if u is not None]
        obs = StepObs(
            step=acc.step,
            t_room=_mean(acc.rooms),
            t_rad=_mean(acc.rads),
            t_out=_mean(acc.outs),
            u=sum(known) / len(known) if len(known) == len(acc.us) else None,
            p_kw=_mean(acc.ps) or 0.0,
            window_open=acc.window,
            p_air=_mean(acc.airs) or 0.0,
            hour=acc.hour,
            door=_mean(acc.doors) or 0.0,
            shower=_mean(acc.showers) or 0.0,
            t_sup=_mean(acc.sups),
            wall=self.wall,
        )
        if self.buffer and self.buffer[-1].step != obs.step - 1:
            self.buffer.clear()  # a gap: replays can't cross it
        self.buffer.append(obs)
        if fit is not None and fit.usable:
            for horizon in (H1, H3):
                self._score(horizon, now, fit)
        self._trim(now)

    # ---------------------------------------------------------------- scoring

    def _score(self, horizon: int, now: float, fit: ModelFit) -> None:
        if len(self.buffer) < horizon + 1:
            return
        steps = list(self.buffer)
        window = steps[-(horizon + 1) :]
        if any(o.window_open or o.t_room is None or o.t_rad is None for o in window):
            return
        if _unknown_input(steps[-(horizon + 1 + LINGER_STEPS) :], fit):
            return
        start, end = window[0], window[-1]
        assert start.t_room is not None and start.t_rad is not None
        assert end.t_room is not None
        full = all(o.u is not None for o in window[:-1])
        if not full and fit.coefficients.get("q", 0.0) > 0:
            return  # the valve heats the air directly, and nobody knows where it was
        t_room, t_rad = start.t_room, start.t_rad
        wall = start.wall if start.wall is not None else start.t_room
        for o in window[:-1]:
            before = t_room
            extra = {"hour": o.hour, "door": o.door, "shower": o.shower, "t_supply": o.t_sup}
            extra["t_wall"] = wall
            if full:
                t_room, t_rad = fit.step(
                    t_room, t_rad, o.u or 0.0, o.t_out, o.p_kw, o.p_air, **extra
                )
            else:
                # Room part only: the radiator follows what was measured.
                assert o.t_rad is not None
                t_room, _ = fit.step(t_room, o.t_rad, 0.0, o.t_out, o.p_kw, o.p_air, **extra)
            wall = follow_wall(wall, before)
            if not math.isfinite(t_room):
                return
        self.errors.append(
            (now, horizon, round(t_room, 3), round(end.t_room, 3), round(start.t_room, 3))
        )

    def _trim(self, now: float) -> None:
        while self.errors and self.errors[0][0] < now - KEEP_SECONDS:
            self.errors.popleft()

    def points(self, since: float) -> list[tuple[float, int, float, float, float]]:
        """Scored replays from `since` on: (ts, horizon steps, predicted, actual, start)."""
        return [e for e in self.errors if e[0] >= since]

    def reset(self) -> None:
        """Forget all scores, for example after the model was reset."""
        self.errors.clear()

    def correction(self, now: float) -> float | None:
        """How much faster (+) or slower (-) the room really warmed than the model said.

        In °C per hour: the average error of the 1-hour replays of the last two hours.
        A model that is a little off (it thinks 20 % holds the target when the room needs
        30 %) is off the same way hour after hour; adding this to its forecasts lets the
        planner still reach the target. None until there are enough replays.
        """
        recent = [e for e in self.errors if e[1] == H1 and e[0] >= now - CORRECTION_WINDOW]
        if len(recent) < CORRECTION_MIN_SCORES:
            return None
        # A 1-hour replay's error is the rate it was off by, in °C per hour.
        mean = sum(actual - predicted for _, _, predicted, actual, _ in recent) / len(recent)
        return min(CORRECTION_MAX, max(-CORRECTION_MAX, mean))

    def stats(self, since: float | None = None) -> ShadowStats:
        """Scores over the last 7 days, or only those from `since` on."""
        errors = [e for e in self.errors if since is None or e[0] >= since]

        def rmse(horizon: int, baseline: bool) -> float | None:
            sq = [((e[4] if baseline else e[2]) - e[3]) ** 2 for e in errors if e[1] == horizon]
            return round(math.sqrt(sum(sq) / len(sq)), 3) if sq else None

        seconds = errors[-1][0] - errors[0][0] if len(errors) > 1 else 0.0
        return ShadowStats(
            rmse_1h=rmse(H1, False),
            rmse_3h=rmse(H3, False),
            persistence_1h=rmse(H1, True),
            persistence_3h=rmse(H3, True),
            scored_1h=sum(1 for e in errors if e[1] == H1),
            scored_3h=sum(1 for e in errors if e[1] == H3),
            days=round(seconds / 86400, 2),
            seconds=seconds,
        )

    # ------------------------------------------------------------- live forecast

    def heating_effort(self, fit: ModelFit) -> float | None:
        """The valve opening the recent radiator temperatures imply, 0..1.

        Used when the TRV regulates by itself and nobody knows its valve: solve the
        radiator equation for u over the last 30 minutes.
        """
        recent = [o for o in list(self.buffer)[-7:] if o.t_room is not None and o.t_rad is not None]
        if len(recent) < 2 or not fit.usable:
            return None
        f = fit.coefficients.get("f", 0.0)
        g = fit.coefficients.get("g", 0.0)
        hours = (recent[-1].step - recent[0].step) * DT_HOURS
        if hours <= 0:
            return None
        assert recent[-1].t_rad is not None and recent[0].t_rad is not None
        slope = (recent[-1].t_rad - recent[0].t_rad) / hours
        gaps = [o.t_rad - o.t_room for o in recent]  # type: ignore[operator]
        last = recent[-1]
        assert last.t_rad is not None
        gain = fit.valve_gain(last.t_out, last.t_rad, last.hour, last.t_sup)
        if gain <= 0:
            return None
        # The share of a fully open valve's heat, then the opening that gives it.
        return fit.valve_for((slope + f * sum(gaps) / len(gaps) - g) / gain)


def forecast(
    fit: ModelFit,
    t_room: float,
    t_rad: float,
    u: float,
    t_out: float | None,
    p_kw: float,
    steps: int,
    p_air: float = 0.0,
    *,
    hours: Sequence[float] = (),
    door: float = 0.0,
    shower: float = 0.0,
    t_supply: float | None = None,
    t_wall: float | None = None,
) -> float | None:
    """Room temperature after `steps` 5-minute steps with all inputs held.

    `hours`: the local hour of each step ahead (for the night setback), when known.
    """
    if not fit.usable:
        return None
    wall = t_room if t_wall is None else t_wall
    for i in range(steps):
        before = t_room
        # The air conditioner and an open door are assumed to stay for an hour, a
        # shower for a quarter of an hour.
        t_room, t_rad = fit.step(
            t_room,
            t_rad,
            u,
            t_out,
            p_kw,
            p_air if i < H1 else 0.0,
            hour=hours[i] if i < len(hours) else None,
            door=door if i < DOOR_HOLD_STEPS else 0.0,
            shower=shower if i < SHOWER_HOLD_STEPS else 0.0,
            t_supply=t_supply,
            t_wall=wall,
        )
        wall = follow_wall(wall, before)
        if not math.isfinite(t_room):
            return None
    return t_room
