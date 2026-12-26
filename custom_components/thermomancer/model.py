"""Learned room model: fit, validate and predict. Pure Python plus numpy, no HA imports.

The model has two temperatures per room, the room air and the radiator (as the TRV's
own sensor sees it), and steps them forward in 5-minute steps:

    room:      dT_room/dt = a (T_rad - T_room) + b (T_out - T_room) + c P + d
                            + h A_heat - k A_cool
    radiator:  dT_rad/dt  = (e + w (T_REF - T_out)) phi(u) - f (T_rad - T_room) + g
    phi(u)    = 1 - (1 - u)^n

with u the valve opening (0..1), P the other heat sources in kW, rates per hour.

A room may also get a second store of heat, its walls and furniture (the "walls" term):

    room:      dT_room/dt = ... + m (T_wall - T_room) + q phi(u)
    walls:     dT_wall/dt = (T_room - T_wall) / WALL_HOURS

Room air warms within minutes of the valve opening and then levels off while the walls
soak the heat up; one store can only be right about one of the two. q is the valve's heat
reaching the air directly, without waiting for the TRV's slow reading. T_wall isn't
measured: it follows the room temperature with a lag of WALL_HOURS.

- phi is the valve curve: a radiator valve passes most of its water in the first part of
  its travel, so n > 1 makes small openings count for more. n = 1 is a straight line.
- w lets the heat a fully open valve brings depend on the outdoor temperature: a building
  boiler sends hotter water when it is colder outside (weather compensation).
- A_heat and A_cool are an air conditioner's heating and cooling, in kW of electrical
  power (or 1 while it runs, when its power isn't measured).

Fitting has two stages. First each line is fitted on 5-minute changes by least squares
with non-negative physical coefficients (a, b, c, e, f, h, k, w), trying a few valve
curves. The loss to outside (b) is weakly pulled towards a 30-hour time constant: in
winter the outdoor temperature varies too little to tell it apart from the constant
term d, and without the pull it collapses to zero. Then the whole model is refined on
what it is judged by: rolled forward for 3 hours from many starting points, its errors
against what really happened are minimised (Levenberg-Marquardt, numpy only).

The air conditioner terms and the outdoor term w are candidates: they are used only when
blocked cross-validation says they predict better than the model without them
(ModelFit.airco_status and supply_status say which happened). Steps with a defrost
running, and the ten minutes after one, are left out of every fit.

The room line's first stage can use every recorded minute, because it only needs the
radiator temperature. Everything else needs the real valve position, which is known
whenever Thermomancer holds the valve: during a séance, and while heating control runs.
When the TRV regulates by itself, the number means nothing and those minutes are left out.

Learning is continual: every fit uses everything recorded in the learning window, and
recent steps weigh more (a half-life of HALF_LIFE_DAYS), so the model follows the
seasons. Séances add the varied data everyday control rarely produces; they help but
aren't required.

Validation is honest: the known-valve data is cut into blocks in time order, each
block is predicted by a model fitted without it, and 1-hour and 3-hour forecasts are
scored against "the temperature stays the same" (persistence), the baseline to beat.
A model that can't say how the valve heats the room isn't used (see _valve_heats).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, tzinfo
from typing import Any

import numpy as np

from .coverage import measure as measure_coverage

STEP_SECONDS = 300
DT_HOURS = STEP_SECONDS / 3600
H1 = 12  # steps in one hour
H3 = 36  # steps in three hours

# Validation needs this much known-valve data (séance or heating control) first.
MIN_LEARNING_HOURS = 8.0
# Full marks for data volume: a day of séances, or three days of everyday control
# (whose data varies less, so an hour of it is worth a third of a séance hour).
FULL_VOLUME_HOURS = 24.0
CONTROL_HOUR_WORTH = 1.0 / 3.0
# A step this many days old counts half as much as one from today.
HALF_LIFE_DAYS = 21.0
# Each held-out block must be longer than the 3-hour horizon.
BLOCK_HOURS = 4.0
MAX_BLOCKS = 4
FORECAST_EVERY = 6  # start a forecast every 30 minutes
# The roadmap gate: 3-hour predictions within this many °C on unseen data.
GATE_RMSE_3H = 0.3
# A heat source only says something about heat loss if its power actually varied.
MIN_POWER_SPREAD_KW = 0.02
# Steps this long after a defrost still count as defrost: the coil is recovering.
DEFROST_MARGIN_STEPS = 2
MAX_WARMUP_STEPS = 12 * H1

# Recorded modes in which Thermomancer wrote the valve, so its position is real.
KNOWN_VALVE_MODES = ("seance", "control")

ROOM_TERMS = ("a", "b", "c", "d", "h", "k", "o", "s")
RADIATOR_TERMS = ("e", "f", "g", "w", "n", "z", "x")
NON_NEGATIVE = {"a", "b", "c", "e", "f", "h", "k", "w", "s", "z", "x", "m", "q"}
# Coefficients that aren't fitted numbers: the night window, in local hours.
SETTINGS = ("n", "night_start", "night_end")

# The outdoor temperature at which e alone is the heat of a fully open valve.
T_REF = 15.0
# Valve curves tried in the first stage (n in phi), and the range refinement may use.
VALVE_SHAPES = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)
VALVE_SHAPE_MAX = 12.0
# The pull on b, the loss to outside: towards a 30-hour time constant, about as strong
# as a day of data, and never outside 3 to 200 hours.
B_PRIOR = 1.0 / 30.0
B_PRIOR_STEPS = 288
B_MIN, B_MAX = 1.0 / 200.0, 1.0 / 3.0
# Refinement: a forecast from every hour of known-valve data, at most this many rounds.
REFINE_EVERY = 12
REFINE_ITERATIONS = 15
# The radiator's own errors count for this much against the room's in refinement.
RADIATOR_WEIGHT = 0.3
# In the first stage, 5-minute changes this many robust standard deviations away from
# the fit are left out (sensor jumps).
OUTLIER_MADS = 10.0
# The outdoor term is only tried when the outdoor temperature varied this much (°C).
MIN_OUTDOOR_SPREAD = 3.0
# Night windows tried for the building's night setback (local hours, start to end).
NIGHT_WINDOWS = ((22, 6), (23, 6), (23, 7), (0, 6), (1, 5))
# The night term needs this many hours with the valve open at night and by day.
MIN_NIGHT_HOURS = 2.0
# A supply-pipe probe is used once it reported for this share of the known-valve steps.
MIN_PROBE_SHARE = 0.8
# An inside door or showers need this much of the data before they are tried (hours).
MIN_DOOR_HOURS = 1.0
MIN_SHOWER_HOURS = 0.5
# Forecasts hold an open inside door this long, and a shower this long (steps).
DOOR_HOLD_STEPS = H1
SHOWER_HOLD_STEPS = 3
# Steps after a shower or the air conditioner running that are still left out of
# training while the model has no term for it (the heat lingers).
UNEXPLAINED_AFTER_STEPS = 6
# The walls follow the room temperature with this lag (hours).
WALL_HOURS = 24.0
# The walls term needs this much known-valve data: enough heating and cooling to tell the
# two stores apart.
MIN_WALLS_HOURS = 72.0
# With the valve open past its dead band for this long: a room that was never heated says
# nothing about the heat reaching the air, and q would keep its starting value.
MIN_WALLS_OPEN_HOURS = 4.0
# And it must beat the simpler model clearly: at most this share of its 3-hour error.
WALLS_MAX_ERROR_SHARE = 0.95
# Its fit has no 5-minute first stage to start from (the walls hardly show in 5 minutes),
# so it starts from a typical room. Large errors count linearly beyond WALLS_HUBER °C:
# an unnoticed airing shouldn't bend everything else.
WALLS_START = {"a": 0.05, "b": 0.02, "d": 0.0, "f": 0.6, "g": 0.0, "n": 4.0, "m": 0.3, "q": 0.3}
WALLS_HUBER = 0.5
WALLS_RADIATOR_WEIGHT = 0.15
WALLS_ITERATIONS = 40
WALLS_RATE_MAX = 5.0  # per hour, for m and q
# Less heat to the air than this (q, °C per hour at full valve) is a rounding error of the
# fit, not a sign that the valve heats the room.
MIN_DIRECT_HEAT = 0.1
# The candidate terms, in the order they are tried. "probe" replaces "supply" and "night";
# "walls" comes last, on top of whatever the others left.
CANDIDATES = ("probe", "airco", "supply", "night", "door", "shower", "walls")


@dataclass(frozen=True)
class Row:
    """One stored minute, as the observation store returns it."""

    ts: float
    t_room: float | None
    t_radiator: float | None
    t_outdoor: float | None
    valve: float | None
    heat_power: float | None
    window_open: bool
    mode: str
    airco_dir: float | None = None  # +1 heating, -1 cooling, 0 idle or fan only
    airco_power: float | None = None  # W
    airco_hz: float | None = None
    airco_defrost: bool = False
    # An inside door open, a shower running (None when the room has neither), the
    # bathroom humidity, and the building's water from a supply-pipe probe (°C).
    door_open: bool | None = None
    shower: bool | None = None
    humidity: float | None = None
    t_supply: float | None = None


@dataclass
class Series:
    """Rows averaged into 5-minute steps, as arrays. NaN where nothing was known."""

    step: np.ndarray  # integer step index (ts // 300)
    t_room: np.ndarray
    t_rad: np.ndarray
    t_out: np.ndarray
    u: np.ndarray  # valve 0..1, NaN when the TRV regulated by itself
    p_kw: np.ndarray
    usable: np.ndarray  # bool: window closed, room and radiator known
    in_seance: np.ndarray  # bool: every minute of the step was a séance
    p_air: np.ndarray | None = None  # air conditioner kW, + heating, - cooling
    door: np.ndarray | None = None  # share of the step an inside door was open
    shower: np.ndarray | None = None  # share of the step a shower ran
    t_sup: np.ndarray | None = None  # supply water °C (NaN when not reported)
    hour: np.ndarray | None = None  # local hour the step started
    wall: np.ndarray | None = None  # the walls' temperature at each step (follow_wall)

    @property
    def known(self) -> np.ndarray:
        """Steps where the valve position is known (séance or heating control)."""
        return ~np.isnan(self.u)

    def __len__(self) -> int:
        """Number of steps."""
        return len(self.step)


def follow_wall(wall: float | None, t_room: float | None, steps: int = 1) -> float | None:
    """The walls' temperature after `steps` 5-minute steps with the room at t_room.

    Starts at the room temperature when nothing is known yet.
    """
    if t_room is None:
        return wall
    if wall is None:
        return t_room
    return wall + (1.0 - math.exp(-max(0, steps) * DT_HOURS / WALL_HOURS)) * (t_room - wall)


def _walls(series: Series) -> np.ndarray:
    """The walls' temperature at every step, from the room temperatures up to it."""
    out = np.empty(len(series))
    wall: float | None = None
    last = 0
    for i, (step, t_room) in enumerate(zip(series.step, series.t_room, strict=True)):
        if not np.isnan(t_room):
            wall = follow_wall(wall, float(t_room), int(step) - last)
            last = int(step)
        out[i] = np.nan if wall is None else wall
    return out


def is_night(hour: float, start: float, end: float) -> bool:
    """True when a local hour falls in the night window [start, end)."""
    if start > end:
        return hour >= start or hour < end
    return start <= hour < end


@dataclass
class ModelFit:
    """Everything learned about one room, plus how well it predicts."""

    coefficients: dict[str, float] = field(default_factory=dict)
    seance_hours: float = 0.0
    control_hours: float = 0.0
    total_hours: float = 0.0
    rmse_1h: float | None = None
    rmse_3h: float | None = None
    persistence_1h: float | None = None
    persistence_3h: float | None = None
    forecasts: int = 0
    confidence: int = 0
    status: str = "no_data"  # no_data, need_data, fitted
    fitted_at: float | None = None
    default_outdoor: float | None = None
    default_supply: float | None = None
    # Hours of known-valve data per regime (see coverage.py).
    coverage: dict[str, float] = field(default_factory=dict)
    # What became of each candidate term: none (no data for it), waiting (not enough
    # data to validate), rejected (validated, no better), used; probe_used for the
    # outdoor and night terms once a supply-pipe probe replaces them.
    airco_status: str = "none"
    airco_rmse_3h: float | None = None  # validated error with the airco terms
    airco_base_rmse_3h: float | None = None  # and without
    supply_status: str = "none"  # the outdoor-dependent water temperature (w)
    night_status: str = "none"  # the building's night setback (z)
    probe_status: str = "none"  # the supply-pipe probe (x)
    door_status: str = "none"  # an open inside door (o)
    shower_status: str = "none"  # a shower (s)
    walls_status: str = "none"  # walls and furniture as a second store of heat (m, q)
    # The walls' temperature at the end of the training data, and that 5-minute step.
    wall: float | None = None
    wall_step: int | None = None
    # Whether the coefficients were refined on 3-hour forecasts (kept only when that
    # validated better than the 5-minute fit alone).
    refined: bool = False

    @property
    def usable(self) -> bool:
        """True when there is a model that knows how the valve heats the room."""
        k = self.coefficients
        return self.status == "fitted" and _valve_heats(k, self.default_outdoor)

    @property
    def learning_hours(self) -> float:
        """Hours with the valve position known: séances plus heating control."""
        return round(self.seance_hours + self.control_hours, 1)

    @property
    def gate_passed(self) -> bool:
        """The roadmap gate: within ±0.3 °C at 3 hours and better than persistence."""
        return (
            self.rmse_3h is not None
            and self.persistence_3h is not None
            and self.rmse_3h <= GATE_RMSE_3H
            and self.rmse_3h < self.persistence_3h
        )

    @property
    def heat_loss_w_per_k(self) -> float | None:
        """Heat lost to outside in W/°C. Needs a heat source whose watts are known."""
        b = self.coefficients.get("b", 0.0)
        c = self.coefficients.get("c", 0.0)
        if b <= 0 or c <= 0:
            return None
        # c is °C per hour per kW, so 1/c is the room's heat capacity in kWh/°C.
        return 1000.0 * b / c

    @property
    def outdoor_time_constant_h(self) -> float | None:
        """Hours for the room to cover 63% of the gap to outside with no heating."""
        b = self.coefficients.get("b", 0.0)
        return 1.0 / b if b > 0 else None

    @property
    def radiator_time_constant_h(self) -> float | None:
        """Hours for the room to cover 63% of the gap to the radiator."""
        a = self.coefficients.get("a", 0.0)
        return 1.0 / a if a > 0 else None

    def as_dict(self) -> dict[str, Any]:
        """Plain data for storage and diagnostics."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelFit:
        """Load what as_dict wrote, ignoring unknown keys."""
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    # ------------------------------------------------------------- prediction

    def valve_gain(
        self,
        t_out: float | None,
        t_rad: float,
        hour: float | None = None,
        t_supply: float | None = None,
    ) -> float:
        """°C per hour a fully open valve adds to the radiator now.

        With a supply-pipe probe: in proportion to how much hotter the water is than
        the radiator. Without: e, more when it is colder outside (w), less in the
        building's night setback (z).
        """
        k = self.coefficients
        if k.get("x", 0.0) > 0:
            supply = t_supply if t_supply is not None else self.default_supply
            return k["x"] * (supply - t_rad) if supply is not None else 0.0
        out = t_out if t_out is not None else self.default_outdoor
        gain = k.get("e", 0.0) + (k.get("w", 0.0) * (T_REF - out) if out is not None else 0.0)
        if (
            hour is not None
            and k.get("z", 0.0) > 0
            and is_night(hour, k.get("night_start", 0.0), k.get("night_end", 0.0))
        ):
            gain -= k["z"]
        return gain

    def valve_helps(
        self,
        t_out: float | None,
        t_rad: float,
        hour: float | None = None,
        t_supply: float | None = None,
    ) -> bool:
        """True when the model expects an open valve to warm the room right now."""
        k = self.coefficients
        through_radiator = k.get("a", 0.0) > 0 and self.valve_gain(t_out, t_rad, hour, t_supply) > 0
        return through_radiator or k.get("q", 0.0) >= MIN_DIRECT_HEAT

    def step(
        self,
        t_room: float,
        t_rad: float,
        u: float,
        t_out: float | None,
        p_kw: float,
        p_air: float = 0.0,
        *,
        hour: float | None = None,
        door: float = 0.0,
        shower: float = 0.0,
        t_supply: float | None = None,
        t_wall: float | None = None,
    ) -> tuple[float, float]:
        """Advance one 5-minute step.

        p_air: air conditioner kW, + heating, - cooling. hour: local hour (for the night
        setback). door, shower: share of the step an inside door was open or a shower ran.
        t_supply: the supply-pipe probe's reading. t_wall: the walls' temperature, which
        the caller moves along with follow_wall (without it, the walls are as warm as the
        room).
        """
        k = self.coefficients
        out = t_out if t_out is not None else self.default_outdoor
        gap_out = (out - t_room) if out is not None else 0.0
        d_room = (
            k.get("a", 0.0) * (t_rad - t_room)
            + k.get("b", 0.0) * gap_out
            + k.get("c", 0.0) * p_kw
            + k.get("d", 0.0)
            + k.get("h", 0.0) * max(p_air, 0.0)
            - k.get("k", 0.0) * max(-p_air, 0.0)
            + k.get("o", 0.0) * door
            + k.get("s", 0.0) * shower
        )
        u = float(open_share(u, k.get("u0", 0.0)))
        phi = 1.0 - (1.0 - min(1.0, max(0.0, u))) ** k.get("n", 1.0)
        d_room += k.get("q", 0.0) * phi
        if t_wall is not None:
            d_room += k.get("m", 0.0) * (t_wall - t_room)
        d_rad = (
            self.valve_gain(t_out, t_rad, hour, t_supply) * phi
            - k.get("f", 0.0) * (t_rad - t_room)
            + k.get("g", 0.0)
        )
        return t_room + DT_HOURS * d_room, t_rad + DT_HOURS * d_rad

    def valve_for(self, phi: float) -> float:
        """The valve opening (0..1) that gives this share of a fully open valve's heat."""
        n = self.coefficients.get("n", 1.0)
        u0 = self.coefficients.get("u0", 0.0)
        phi = min(1.0, max(0.0, phi))
        if phi <= 0:
            return 0.0
        return u0 + (1.0 - u0) * (1.0 - (1.0 - phi) ** (1.0 / n))

    def warmup_minutes(
        self,
        t_room: float,
        t_rad: float,
        target: float,
        t_out: float | None,
        p_kw: float = 0.0,
        t_supply: float | None = None,
        t_wall: float | None = None,
    ) -> int | None:
        """Minutes with the valve fully open until the room reaches target, or None."""
        if not self.usable:
            return None
        if t_room >= target:
            return 0
        wall = t_room if t_wall is None else t_wall
        for n in range(1, MAX_WARMUP_STEPS + 1):
            before = t_room
            t_room, t_rad = self.step(
                t_room, t_rad, 1.0, t_out, p_kw, t_supply=t_supply, t_wall=wall
            )
            wall = follow_wall(wall, before)
            if not math.isfinite(t_room):
                return None
            if t_room >= target:
                return n * STEP_SECONDS // 60
        return None


def _valve_heats(k: dict[str, float], default_outdoor: float | None) -> bool:
    """True when the coefficients say an open valve heats the radiator.

    The heat may reach the air directly (q). Otherwise it goes through the radiator, which
    must then warm the room (a), and may sit in e, in the supply-pipe term x, or all of it
    in the outdoor term w (with e at zero), as long as it is cold enough outside for that
    one to give heat.
    """
    if k.get("q", 0.0) >= MIN_DIRECT_HEAT:
        return True
    if k.get("a", 0.0) <= 0:
        return False
    if k.get("e", 0.0) > 0 or k.get("x", 0.0) > 0:
        return True
    return k.get("w", 0.0) > 0 and default_outdoor is not None and default_outdoor < T_REF


def open_share(u: float | np.ndarray, u0: float) -> float | np.ndarray:
    """How far past its dead band u0 (0..1) the valve is: 0 up to u0, 1 fully open.

    A radiator valve passes nothing below some opening; the model's valve curve starts
    there. u0 is the room's measured dead band (the opening test), 0 when unmeasured.
    """
    if u0 <= 0:
        return u
    return np.clip((u - u0) / (1.0 - u0), 0.0, 1.0)


def valve_curve(u: float | np.ndarray, n: float) -> float | np.ndarray:
    """Share of a fully open valve's heat at opening u (0..1): 1 - (1 - u)^n."""
    return 1.0 - (1.0 - np.clip(u, 0.0, 1.0)) ** n


# ---------------------------------------------------------------- preparation


def _nan(value: float | None) -> float:
    return float("nan") if value is None else float(value)


def resample(rows: Iterable[Row], tz: tzinfo | None = None) -> Series:
    """Average minutes into 5-minute steps. Steps with an open window are unusable.

    With `tz`, each step also gets its local hour (for the night setback).
    """
    buckets: dict[int, list[Row]] = {}
    for row in rows:
        buckets.setdefault(int(row.ts // STEP_SECONDS), []).append(row)
    steps = sorted(buckets)
    n = len(steps)
    t_room, t_rad, t_out, u, p_kw, t_sup = (np.full(n, np.nan) for _ in range(6))
    p_air, door, shower = np.zeros(n), np.zeros(n), np.zeros(n)
    has_airco = has_door = has_shower = has_supply = False
    defrost: set[int] = set()
    usable = np.zeros(n, dtype=bool)
    in_seance = np.zeros(n, dtype=bool)

    def mean(values: list[float | None]) -> float:
        vals = [v for v in values if v is not None]
        return sum(vals) / len(vals) if vals else float("nan")

    for i, s in enumerate(steps):
        group = buckets[s]
        t_room[i] = mean([r.t_room for r in group])
        t_rad[i] = mean([r.t_radiator for r in group])
        t_out[i] = mean([r.t_outdoor for r in group])
        p_kw[i] = mean([r.heat_power for r in group]) / 1000.0
        t_sup[i] = mean([r.t_supply for r in group])
        has_supply = has_supply or not math.isnan(t_sup[i])
        # Only trust the valve if Thermomancer held it for every minute of the step.
        if all(r.mode.startswith(KNOWN_VALVE_MODES) for r in group):
            u[i] = mean([r.valve for r in group]) / 100.0
        in_seance[i] = all(r.mode.startswith("seance") for r in group)
        for r in group:
            if r.airco_dir is not None:
                has_airco = True
                watts = r.airco_power
                p_air[i] += r.airco_dir * (1.0 if watts is None else watts / 1000.0) / len(group)
        doors = [float(r.door_open) for r in group if r.door_open is not None]
        if doors:
            has_door = True
            door[i] = sum(doors) / len(doors)
        showers = [float(r.shower) for r in group if r.shower is not None]
        if showers:
            has_shower = True
            shower[i] = sum(showers) / len(showers)
        if any(r.airco_defrost for r in group):
            defrost.update(s + k for k in range(DEFROST_MARGIN_STEPS + 1))
        usable[i] = (
            not any(r.window_open for r in group)
            and not math.isnan(t_room[i])
            and not math.isnan(t_rad[i])
        )
    p_kw = np.where(np.isnan(p_kw), 0.0, p_kw)
    for i, s in enumerate(steps):
        if s in defrost:
            usable[i] = False
    hour = None
    if tz is not None and n:
        hour = np.array(
            [datetime.fromtimestamp(s * STEP_SECONDS, tz).hour for s in steps], dtype=float
        )
    return Series(
        np.array(steps, dtype=np.int64),
        t_room,
        t_rad,
        t_out,
        u,
        p_kw,
        usable,
        in_seance,
        p_air if has_airco else None,
        door if has_door else None,
        shower if has_shower else None,
        t_sup if has_supply else None,
        hour,
    )


def _pairs(series: Series, mask: np.ndarray) -> np.ndarray:
    """Indices i where step i and i+1 are consecutive, usable and both in mask."""
    if len(series) < 2:
        return np.array([], dtype=np.int64)
    consecutive = np.diff(series.step) == 1
    ok = series.usable[:-1] & series.usable[1:] & mask[:-1] & mask[1:] & consecutive
    return np.nonzero(ok)[0]


# --------------------------------------------------------------------- fitting


def recency_weights(series: Series, now: float | None) -> np.ndarray:
    """Per-step weights: 1 for now, halving every HALF_LIFE_DAYS back."""
    if len(series) == 0:
        return np.ones(0)
    newest = series.step.max() * STEP_SECONDS if now is None else now
    age_days = np.maximum(0.0, newest - series.step * STEP_SECONDS) / 86400.0
    return np.power(0.5, age_days / HALF_LIFE_DAYS)


def _nnls(
    x: np.ndarray,
    y: np.ndarray,
    names: Sequence[str],
    w: np.ndarray | None = None,
    prior: dict[str, tuple[float, float]] | None = None,
) -> dict[str, float]:
    """Weighted least squares, dropping physical coefficients that come out negative.

    `prior` pulls a coefficient towards a value: {name: (value, weight)}, as one extra
    row with that weight.
    """
    if w is not None:
        root = np.sqrt(w)
        x, y = x * root[:, None], y * root
    for name, (value, weight) in (prior or {}).items():
        if name in names:
            row = np.zeros((1, x.shape[1]))
            row[0, list(names).index(name)] = math.sqrt(weight)
            x = np.vstack([x, row])
            y = np.append(y, math.sqrt(weight) * value)
    active = list(range(len(names)))
    while active:
        coef, *_ = np.linalg.lstsq(x[:, active], y, rcond=None)
        bad = [j for j, c in zip(active, coef, strict=True) if names[j] in NON_NEGATIVE and c < 0]
        if not bad:
            out = dict.fromkeys(names, 0.0)
            for j, c in zip(active, coef, strict=True):
                out[names[j]] = float(c)
            return out
        # Drop the most negative one and try again.
        worst = min(bad, key=lambda j: coef[active.index(j)])
        active.remove(worst)
    return dict.fromkeys(names, 0.0)


def _robust(
    x: np.ndarray,
    y: np.ndarray,
    names: Sequence[str],
    w: np.ndarray,
    prior: dict[str, tuple[float, float]] | None = None,
) -> tuple[dict[str, float], np.ndarray]:
    """_nnls, then again without the steps it explains worst (sensor jumps, glitches).

    A single jump (a sensor swapped, a reading that spikes) is a huge 5-minute change
    that least squares bends everything towards. Steps further out than OUTLIER_MADS
    robust standard deviations are left out of the second fit. Returns the
    coefficients and which steps were kept.
    """
    coef = _nnls(x, y, names, w, prior)
    residual = y - x @ np.array([coef[name] for name in names])
    spread = 1.4826 * float(np.median(np.abs(residual - np.median(residual))))
    keep = np.abs(residual - np.median(residual)) <= OUTLIER_MADS * max(spread, 1e-6)
    if keep.all() or keep.sum() < 12:
        return coef, np.ones(len(y), dtype=bool)
    return _nnls(x[keep], y[keep], names, w[keep], prior), keep


def _outdoor(series: Series, default_outdoor: float | None) -> np.ndarray:
    """Outdoor temperature per step, the default where it wasn't recorded (NaN if none)."""
    fallback = np.nan if default_outdoor is None else default_outdoor
    return np.where(np.isnan(series.t_out), fallback, series.t_out)


Terms = frozenset[str]


def _fit_room(
    series: Series,
    mask: np.ndarray,
    default_outdoor: float | None,
    w: np.ndarray,
    terms: Terms = frozenset(),
) -> dict[str, float]:
    idx = _pairs(series, mask)
    if len(idx) < 12:
        return {}
    tr, trad, p = series.t_room, series.t_rad, series.p_kw
    out = _outdoor(series, default_outdoor)[idx]
    has_out = ~np.isnan(out)
    idx, out = idx[has_out], out[has_out]
    if len(idx) < 12:
        return {}
    y = (tr[idx + 1] - tr[idx]) / DT_HOURS
    cols = [trad[idx] - tr[idx], out - tr[idx], p[idx], np.ones(len(idx))]
    names = ["a", "b", "c", "d"]
    if np.ptp(p[idx]) < MIN_POWER_SPREAD_KW:
        cols.pop(2)
        names.remove("c")
    # The air conditioner's heating and cooling each get a term when they varied enough.
    air = series.p_air[idx] if "airco" in terms and series.p_air is not None else None
    for name, values in (
        ("h", None if air is None else np.maximum(air, 0.0)),
        ("k", None if air is None else np.maximum(-air, 0.0)),
        ("o", series.door[idx] if "door" in terms and series.door is not None else None),
        ("s", series.shower[idx] if "shower" in terms and series.shower is not None else None),
    ):
        if values is not None and np.ptp(values) >= MIN_POWER_SPREAD_KW:
            cols.append(values)
            names.append(name)
    # As strong as a day of steps whose outdoor gap varied by 3 °C.
    weight = B_PRIOR_STEPS * 9.0 * float(np.mean(w[idx]))
    coef, _ = _robust(np.column_stack(cols), y, names, w[idx], {"b": (B_PRIOR, weight)})
    for name in ("c", "h", "k", "o", "s"):
        coef.setdefault(name, 0.0)
    coef["b"] = min(B_MAX, max(B_MIN, coef["b"]))
    return coef


def _fit_radiator(
    series: Series,
    mask: np.ndarray,
    w: np.ndarray,
    default_outdoor: float | None,
    default_supply: float | None,
    terms: Terms = frozenset(),
) -> dict[str, float]:
    """The radiator line, with the valve curve (and night window) that fit it best."""
    idx = _pairs(series, mask & series.known)
    probe = "probe" in terms and series.t_sup is not None
    if probe:
        assert series.t_sup is not None
        idx = idx[~np.isnan(series.t_sup[idx])]
    if len(idx) < 12:
        return {}
    tr, trad, u = series.t_room, series.t_rad, series.u
    out = _outdoor(series, default_outdoor)[idx]
    use_out = "supply" in terms and not probe and not np.isnan(out).any()
    nights = (
        NIGHT_WINDOWS if "night" in terms and not probe and series.hour is not None else ((0, 0),)
    )
    y = (trad[idx + 1] - trad[idx]) / DT_HOURS
    best: tuple[float, dict[str, float]] | None = None
    for n in VALVE_SHAPES:
        phi = valve_curve(u[idx], n)
        for start, end in nights:
            if probe:
                assert series.t_sup is not None
                cols = [phi * (series.t_sup[idx] - trad[idx])]
                names = ["x"]
            else:
                cols = [phi]
                names = ["e"]
            cols += [-(trad[idx] - tr[idx]), np.ones(len(idx))]
            names += ["f", "g"]
            if use_out:
                cols.append(phi * (T_REF - out))
                names.append("w")
            if start != end:
                assert series.hour is not None
                night = np.array([is_night(h, start, end) for h in series.hour[idx]])
                cols.append(-phi * night)
                names.append("z")
            x = np.column_stack(cols)
            coef = _nnls(x, y, names, w[idx])
            fitted = x @ np.array([coef[k] for k in names])
            sse = float(np.sum(w[idx] * (y - fitted) ** 2))
            if best is None or sse < best[0] - 1e-12:
                best = (sse, coef | {"n": n, "night_start": start, "night_end": end})
    assert best is not None
    coef = best[1]
    for name in ("e", "w", "z", "x"):
        coef.setdefault(name, 0.0)
    if coef["z"] <= 0:
        coef["night_start"] = coef["night_end"] = 0.0
    return coef


# ------------------------------------------------------------------ simulation


def _starts(series: Series, mask: np.ndarray, every: int) -> np.ndarray:
    """Forecast starting points: every `every` steps, with H3 known steps ahead in mask."""
    out: list[int] = []
    for start, end in _runs(series):
        s = start
        while s + H3 < end:
            if mask[s : s + H3 + 1].all():
                out.append(s)
            s += every
    return np.array(out, dtype=np.int64)


def _simulate(
    k: dict[str, float],
    series: Series,
    starts: np.ndarray,
    out: np.ndarray,
    horizon: int = H3,
    default_supply: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Roll the model forward from every start at once: room and radiator, per step.

    Returns arrays of shape (len(starts), horizon): the prediction for steps 1..horizon.
    Exactly what ModelFit.step does, vectorised.
    """
    a, b, c, d = k.get("a", 0.0), k.get("b", 0.0), k.get("c", 0.0), k.get("d", 0.0)
    h, kk = k.get("h", 0.0), k.get("k", 0.0)
    o, sh = k.get("o", 0.0), k.get("s", 0.0)
    e, f, g = k.get("e", 0.0), k.get("f", 0.0), k.get("g", 0.0)
    wo, n, z, x = k.get("w", 0.0), k.get("n", 1.0), k.get("z", 0.0), k.get("x", 0.0)
    night = None
    if z > 0 and series.hour is not None:
        start, end = k.get("night_start", 0.0), k.get("night_end", 0.0)
        night = np.array([is_night(hr, start, end) for hr in series.hour], dtype=float)
    supply = None
    if x > 0:
        fallback = np.nan if default_supply is None else default_supply
        supply = (
            np.where(np.isnan(series.t_sup), fallback, series.t_sup)
            if series.t_sup is not None
            else np.full(len(series), fallback)
        )
    m, q = k.get("m", 0.0), k.get("q", 0.0)
    tr = series.t_room[starts].copy()
    trad = series.t_rad[starts].copy()
    wall = tr.copy() if series.wall is None else series.wall[starts].copy()
    lag = 1.0 - math.exp(-DT_HOURS / WALL_HOURS)
    room = np.empty((len(starts), horizon))
    rad = np.empty((len(starts), horizon))
    for step in range(horizon):
        i = starts + step
        ob = out[i]
        has_out = ~np.isnan(ob)
        gap = np.where(has_out, ob - tr, 0.0)
        d_room = a * (trad - tr) + b * gap + c * series.p_kw[i] + d
        if series.p_air is not None:
            pa = series.p_air[i]
            d_room = d_room + h * np.maximum(pa, 0.0) - kk * np.maximum(-pa, 0.0)
        if series.door is not None:
            d_room = d_room + o * series.door[i]
        if series.shower is not None:
            d_room = d_room + sh * series.shower[i]
        if supply is not None:
            gain = np.where(np.isnan(supply[i]), 0.0, x * (supply[i] - trad))
        else:
            gain = e + wo * np.where(has_out, T_REF - ob, 0.0)
            if night is not None:
                gain = gain - z * night[i]
        phi = 1.0 - (1.0 - np.clip(series.u[i], 0.0, 1.0)) ** n
        d_room = d_room + q * phi + m * (wall - tr)
        wall = wall + lag * (tr - wall)
        d_rad = gain * phi - f * (trad - tr) + g
        tr = tr + DT_HOURS * d_room
        trad = trad + DT_HOURS * d_rad
        room[:, step] = tr
        rad[:, step] = trad
    return room, rad


# ------------------------------------------------------------------ refinement


def _bounds(name: str) -> tuple[float, float]:
    if name == "n":
        return 1.0, VALVE_SHAPE_MAX
    if name == "b":
        return B_MIN, B_MAX
    if name in ("m", "q"):
        return 0.0, WALLS_RATE_MAX
    if name in NON_NEGATIVE:
        return 0.0, math.inf
    return -math.inf, math.inf


def _refine(
    series: Series,
    mask: np.ndarray,
    coef: dict[str, float],
    w: np.ndarray,
    default_outdoor: float | None,
    free: Sequence[str],
    default_supply: float | None = None,
    *,
    radiator_weight: float = RADIATOR_WEIGHT,
    iterations: int = REFINE_ITERATIONS,
    huber: float | None = None,
) -> dict[str, float]:
    """Refine the coefficients on 3-hour forecasts (Levenberg-Marquardt).

    The first-stage fit is judged on 5-minute changes, where small errors in the
    radiator line hardly show; rolled forward for hours they add up. This minimises
    what validation measures instead. It only ever accepts a step that lowers the
    error, so it can't end up worse than where it started. With `huber`, errors beyond
    that many °C count linearly instead of squared.
    """
    starts = _starts(series, mask & series.known & series.usable, REFINE_EVERY)
    if len(starts) < 3:
        return coef
    out = _outdoor(series, default_outdoor)
    steps = starts[:, None] + np.arange(1, H3 + 1)[None, :]
    room_true = series.t_room[steps]
    rad_true = series.t_rad[steps]
    root = np.sqrt(w[starts])[:, None]
    names = [name for name in free if name in coef]
    lower = np.array([_bounds(name)[0] for name in names])
    upper = np.array([_bounds(name)[1] for name in names])
    # The pull on b, as strong as a 0.05 °C error at every point when b is off by B_PRIOR.
    prior = math.sqrt(room_true.size * 0.05**2) / B_PRIOR

    def residuals(values: np.ndarray) -> np.ndarray:
        k = coef | dict(zip(names, (float(v) for v in values), strict=True))
        room, rad = _simulate(k, series, starts, out, default_supply=default_supply)
        r = np.concatenate(
            [
                ((room - room_true) * root).ravel(),
                ((rad - rad_true) * root * radiator_weight).ravel(),
                [prior * (k.get("b", B_PRIOR) - B_PRIOR)],
            ]
        )
        r = np.where(np.isfinite(r), r, 1e3)
        if huber is not None:
            size = np.abs(r)
            far = np.sqrt(np.maximum(2 * huber * size - huber**2, 0.0))
            r = np.sign(r) * np.where(size <= huber, size, far)
        return r

    values = np.clip(np.array([coef[name] for name in names]), lower, upper)
    r = residuals(values)
    cost = float(r @ r)
    mu = 1e-3
    for _ in range(iterations):
        jac = np.empty((len(r), len(values)))
        for j in range(len(values)):
            step = 1e-4 * max(abs(values[j]), 1e-2)
            if values[j] + step > upper[j]:
                step = -step
            moved = values.copy()
            moved[j] += step
            jac[:, j] = (residuals(moved) - r) / step
        grad = jac.T @ r
        normal = jac.T @ jac
        diag = np.diag(normal) + 1e-12
        improved = False
        gain = 0.0
        for _ in range(8):
            try:
                delta = np.linalg.solve(normal + mu * np.diag(diag), -grad)
            except np.linalg.LinAlgError:
                mu *= 10
                continue
            trial = np.clip(values + delta, lower, upper)
            r_trial = residuals(trial)
            c_trial = float(r_trial @ r_trial)
            if c_trial < cost:
                gain = (cost - c_trial) / cost if cost > 0 else 0.0
                values, r, cost = trial, r_trial, c_trial
                mu = max(mu / 3, 1e-9)
                improved = True
                break
            mu *= 4
        if not improved or gain < 1e-5:
            break
    return coef | dict(zip(names, (float(v) for v in values), strict=True))


def _unexplained(series: Series, terms: Terms) -> np.ndarray:
    """Steps the model can't explain without a term it doesn't have.

    A shower or the air conditioner running, while the fit has no term for it, and the
    half hour after (the heat lingers). A shower can warm a small bathroom by 5 °C in
    20 minutes; fitted without a term for it, the model bends every other coefficient
    to explain that jump.
    """
    bad = np.zeros(len(series), dtype=bool)
    if series.shower is not None and "shower" not in terms:
        bad |= series.shower > 0
    if series.p_air is not None and "airco" not in terms:
        bad |= series.p_air != 0
    if not bad.any():
        return bad
    out = bad.copy()
    for i in np.nonzero(bad)[0]:
        # The following steps, as long as they follow on in time.
        for j in range(i + 1, min(len(series), i + 1 + UNEXPLAINED_AFTER_STEPS)):
            if series.step[j] - series.step[i] > UNEXPLAINED_AFTER_STEPS:
                break
            out[j] = True
    return out


def _fit(
    series: Series,
    mask: np.ndarray,
    default_outdoor: float | None,
    w: np.ndarray,
    terms: Terms = frozenset(),
    default_supply: float | None = None,
) -> dict[str, float]:
    """Fit with the given candidate terms; "refine" adds the 3-hour refinement.

    Steps the terms can't explain (see _unexplained) are left out of the fit.
    """
    mask = mask & ~_unexplained(series, terms)
    room = _fit_room(series, mask, default_outdoor, w, terms)
    radiator = _fit_radiator(series, mask, w, default_outdoor, default_supply, terms)
    if not room or not radiator:
        return {}
    coef = room | radiator
    walls = "walls" in terms
    if walls:
        coef |= WALLS_START
    elif "refine" not in terms:
        return coef
    free = ["a", "b", "d", "f", "g", "n"]
    if walls:
        free += ["m", "q"]
    free.append("x" if coef.get("x", 0.0) > 0 else "e")
    free += [name for name in ("c", "h", "k", "w", "z", "s") if coef.get(name, 0.0) > 0]
    if coef.get("o", 0.0) != 0:
        free.append("o")
    if walls:
        return _refine(
            series,
            mask,
            coef,
            w,
            default_outdoor,
            free,
            default_supply,
            radiator_weight=WALLS_RADIATOR_WEIGHT,
            iterations=WALLS_ITERATIONS,
            huber=WALLS_HUBER,
        )
    return _refine(series, mask, coef, w, default_outdoor, free, default_supply)


# ------------------------------------------------------------------ validation


def _runs(series: Series) -> list[tuple[int, int]]:
    """[start, end) index ranges of consecutive, usable known-valve steps."""
    ok = series.usable & series.known
    runs: list[tuple[int, int]] = []
    start = None
    for i in range(len(series)):
        if ok[i] and start is not None and series.step[i] == series.step[i - 1] + 1:
            continue
        if start is not None:
            runs.append((start, i))
            start = None
        if ok[i]:
            start = i
    if start is not None:
        runs.append((start, len(series)))
    return runs


def _forecast_errors(
    coefficients: dict[str, float],
    series: Series,
    starts: np.ndarray,
    default_outdoor: float | None,
    default_supply: float | None = None,
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Squared errors at 1 h and 3 h for the model and persistence, from each start."""
    if len(starts) == 0:
        return [], [], [], []
    room, _ = _simulate(
        coefficients,
        series,
        starts,
        _outdoor(series, default_outdoor),
        default_supply=default_supply,
    )
    now = series.t_room[starts]
    at1 = series.t_room[starts + H1]
    at3 = series.t_room[starts + H3]
    return (
        list((room[:, H1 - 1] - at1) ** 2),
        list((room[:, H3 - 1] - at3) ** 2),
        list((now - at1) ** 2),
        list((now - at3) ** 2),
    )


def _rmse(sq: list[float]) -> float | None:
    return math.sqrt(sum(sq) / len(sq)) if sq else None


def confidence_parts(fit: ModelFit) -> dict[str, float]:
    """The three parts of confidence, each 0..1: accuracy, skill over persistence, data volume.

    Full marks need 3-hour errors at or under the 0.3 °C gate, beating persistence
    by at least 30%, and enough data: 24 séance hours, or three times as many hours
    of everyday heating control, or a mix. Each part scales down linearly.
    """
    worth = fit.seance_hours + CONTROL_HOUR_WORTH * fit.control_hours
    volume = min(1.0, worth / FULL_VOLUME_HOURS)
    if fit.rmse_3h is None or fit.persistence_3h is None or fit.persistence_3h <= 0:
        return {"accuracy": 0.0, "skill": 0.0, "volume": round(volume, 3)}
    accuracy = min(1.0, max(0.0, (2 * GATE_RMSE_3H - fit.rmse_3h) / GATE_RMSE_3H))
    skill = 1.0 - fit.rmse_3h / fit.persistence_3h
    beats = min(1.0, max(0.0, skill / 0.3))
    return {"accuracy": round(accuracy, 3), "skill": round(beats, 3), "volume": round(volume, 3)}


def confidence(fit: ModelFit) -> int:
    """0..100: the weaker of accuracy and skill, scaled by data volume."""
    parts = confidence_parts(fit)
    return round(100 * min(parts["accuracy"], parts["skill"]) * parts["volume"])


def _present(series: Series, known: np.ndarray, default_outdoor: float | None) -> dict[str, bool]:
    """Which candidate terms the data could say something about."""
    hours = DT_HOURS
    present: dict[str, bool] = {}
    air = series.p_air[known] if series.p_air is not None else np.zeros(0)
    present["airco"] = bool(
        len(air)
        and (
            np.ptp(np.maximum(air, 0.0)) >= MIN_POWER_SPREAD_KW
            or np.ptp(np.maximum(-air, 0.0)) >= MIN_POWER_SPREAD_KW
        )
    )
    out = series.t_out[known]
    out = out[~np.isnan(out)]
    present["supply"] = bool(
        default_outdoor is not None and len(out) and np.ptp(out) >= MIN_OUTDOOR_SPREAD
    )
    present["night"] = False
    if series.hour is not None:
        open_ = known & (np.nan_to_num(series.u) > 0.05)
        night = np.array([is_night(h, 23, 6) for h in series.hour])
        present["night"] = bool(
            (open_ & night).sum() * hours >= MIN_NIGHT_HOURS
            and (open_ & ~night).sum() * hours >= MIN_NIGHT_HOURS
        )
    present["probe"] = bool(
        series.t_sup is not None
        and known.sum()
        and (~np.isnan(series.t_sup[known])).mean() >= MIN_PROBE_SHARE
    )
    present["door"] = bool(
        series.door is not None
        and (series.door[series.usable] > 0.5).sum() * hours >= MIN_DOOR_HOURS
        and (series.door[series.usable] < 0.5).sum() * hours >= MIN_DOOR_HOURS
    )
    present["shower"] = bool(
        series.shower is not None
        and (series.shower[series.usable] > 0).sum() * hours >= MIN_SHOWER_HOURS
    )
    present["walls"] = bool(
        known.sum() * hours >= MIN_WALLS_HOURS
        and (np.nan_to_num(series.u[known]) > 0).sum() * hours >= MIN_WALLS_OPEN_HOURS
    )
    return present


def _cross_validate(
    series: Series,
    blocks: list[np.ndarray],
    default_outdoor: float | None,
    w: np.ndarray,
    terms: Terms,
    default_supply: float | None = None,
) -> tuple[list[float], list[float], list[float], list[float], list[bool]]:
    """Squared 1 h and 3 h errors of the model and persistence over held-out blocks.

    Every forecast is scored, so models with and without a term are compared on the same
    forecasts. The last list says, per forecast, whether its 3 hours were free of
    anything these terms can't explain; the reported errors use only those.
    """
    m1: list[float] = []
    m3: list[float] = []
    p1: list[float] = []
    p3: list[float] = []
    clean: list[bool] = []
    everything = np.ones(len(series), dtype=bool)
    unexplained = _unexplained(series, terms)
    for block in blocks:
        lo, hi = int(block[0]), int(block[-1]) + 1
        held_out = np.zeros(len(series), dtype=bool)
        held_out[lo:hi] = True
        train = _fit(series, ~held_out, default_outdoor, w, terms, default_supply)
        if not train:
            continue
        starts = _starts(series, everything, FORECAST_EVERY)
        starts = starts[(starts >= lo) & (starts + H3 < hi)]
        a, b, c, d = _forecast_errors(train, series, starts, default_outdoor, default_supply)
        m1 += a
        m3 += b
        p1 += c
        p3 += d
        clean += [not unexplained[s : s + H3 + 1].any() for s in starts]
    return m1, m3, p1, p3, clean


def fit_room(
    rows: Iterable[Row],
    now: float | None = None,
    tz: tzinfo | None = None,
    dead_band: float = 0.0,
) -> ModelFit:
    """Fit and validate one room's model from its stored rows.

    `tz` (the home's time zone) lets the model learn the building's night setback.
    `dead_band` (0..1) is the room's measured valve dead band: the valve curve starts
    there, so the model never credits a closed-in-effect valve with heat.
    """
    result = _fit_and_validate(rows, now, tz, dead_band)
    if result.coefficients:
        result.coefficients["u0"] = round(dead_band, 4)
    return result


def _fit_and_validate(
    rows: Iterable[Row], now: float | None, tz: tzinfo | None, dead_band: float
) -> ModelFit:
    series = resample(rows, tz)
    result = ModelFit(fitted_at=now)
    if len(series) == 0:
        return result
    usable = series.usable
    known = usable & series.known
    result.total_hours = round(float(usable.sum()) * DT_HOURS, 1)
    result.seance_hours = round(float((known & series.in_seance).sum()) * DT_HOURS, 1)
    result.control_hours = round(float((known & ~series.in_seance).sum()) * DT_HOURS, 1)
    w = recency_weights(series, now)
    result.coverage = measure_coverage(series.step, series.u, series.usable, DT_HOURS)
    if dead_band > 0:
        series = replace(series, u=open_share(series.u, dead_band))
    series.wall = _walls(series)
    if len(series) and not np.isnan(series.wall[-1]):
        result.wall = round(float(series.wall[-1]), 3)
        result.wall_step = int(series.step[-1])
    known_out = series.t_out[~np.isnan(series.t_out)]
    result.default_outdoor = float(np.median(known_out)) if len(known_out) else None
    out = result.default_outdoor
    if series.t_sup is not None and (~np.isnan(series.t_sup)).any():
        result.default_supply = float(np.nanmedian(series.t_sup))
    supply = result.default_supply

    everything = np.ones(len(series), dtype=bool)
    present = _present(series, known, out)
    for name in CANDIDATES:
        setattr(result, f"{name}_status", "waiting" if present[name] else "none")
    terms: set[str] = set()

    if result.learning_hours >= MIN_LEARNING_HOURS:
        # Blocked cross-validation over the known-valve steps, in time order. The
        # refinement and each candidate term are kept only when they forecast better
        # on the same blocks.
        known_idx = np.nonzero(known)[0]
        n_blocks = max(2, min(MAX_BLOCKS, int(result.learning_hours // BLOCK_HOURS)))
        blocks = [b for b in np.array_split(known_idx, n_blocks) if len(b)]

        def score(trial: set[str]) -> tuple[list[Any], ...]:
            return _cross_validate(series, blocks, out, w, frozenset(trial), supply)

        scores = score(terms)
        refined = score({"refine"})
        r_plain, r_refined = _rmse(scores[1]), _rmse(refined[1])
        if r_refined is not None and (r_plain is None or r_refined < r_plain):
            terms, scores = {"refine"}, refined
        for name in CANDIDATES:
            if not present[name]:
                continue
            if name in ("supply", "night") and "probe" in terms:
                setattr(result, f"{name}_status", "probe_used")
                continue
            trial = score(terms | {name})
            with_rmse, base_rmse = _rmse(trial[1]), _rmse(scores[1])
            share = WALLS_MAX_ERROR_SHARE if name == "walls" else 1.0
            better = with_rmse is not None and (base_rmse is None or with_rmse < share * base_rmse)
            if name == "airco":
                result.airco_rmse_3h = None if with_rmse is None else round(with_rmse, 3)
                result.airco_base_rmse_3h = None if base_rmse is None else round(base_rmse, 3)
            setattr(result, f"{name}_status", "used" if better else "rejected")
            if better:
                terms, scores = terms | {name}, trial
        # Report how well the model predicts what it can explain: forecasts that ran into
        # a shower or the airco while the model has no term for them say little about it.
        keep = scores[4]
        m1, m3, p1, p3 = (
            [v for v, ok in zip(values, keep, strict=True) if ok] for values in scores[:4]
        )
    else:
        m1 = m3 = p1 = p3 = []

    coefficients = _fit(series, everything, out, w, frozenset(terms), supply)
    if not coefficients:
        result.status = "need_data"
        return result
    for name, term in (("h", "airco"), ("k", "airco"), ("o", "door"), ("s", "shower")):
        if term not in terms:
            coefficients[name] = 0.0
    result.refined = "refine" in terms
    result.coefficients = {k: round(v, 6) for k, v in coefficients.items()}
    if not _valve_heats(coefficients, out):
        # Fitted, but it can't say how the valve heats the room (typically: only data
        # with the valve shut). Not something to predict or control with.
        result.status = "need_data"
        return result
    result.status = "fitted"
    if result.learning_hours < MIN_LEARNING_HOURS:
        return result
    result.forecasts = len(m3)
    for name, sq in (
        ("rmse_1h", m1),
        ("rmse_3h", m3),
        ("persistence_1h", p1),
        ("persistence_3h", p3),
    ):
        value = _rmse(sq)
        setattr(result, name, round(value, 3) if value is not None else None)
    result.confidence = confidence(result)
    return result
