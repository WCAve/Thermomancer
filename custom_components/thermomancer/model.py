"""Learned room model: fit, validate and predict. Pure Python plus numpy, no HA imports.

The model has two temperatures per room, the room air and the radiator (as the TRV's
own sensor sees it), and steps them forward in 5-minute steps:

    room:      dT_room/dt = a (T_rad - T_room) + b (T_out - T_room) + c P + d
                            + h A_heat - k A_cool
    radiator:  dT_rad/dt  = e u - f (T_rad - T_room) + g

with u the valve opening (0..1), P the other heat sources in kW, rates per hour.
A_heat and A_cool are an air conditioner's heating and cooling, in kW of electrical
power (or 1 while it runs, when its power isn't measured). Both lines are linear in
their coefficients, so each is a least-squares fit with non-negative physical
coefficients (a, b, c, e, f, h, k).

The air conditioner terms are a candidate: they are used only when blocked
cross-validation says they predict better than the same model without them
(ModelFit.airco_status says which happened). Steps with a defrost running, and the
ten minutes after one, are left out of every fit.

The room line can use every recorded minute, because it only needs the radiator
temperature. The radiator line needs the real valve position, which is known whenever
Thermomancer holds the valve: during a séance, and while heating control runs (the
TRV is then set to 30 °C and the valve opening is what Thermomancer wrote). When the
TRV regulates by itself, the number means nothing and those minutes are left out.

Learning is continual: every fit uses everything recorded in the learning window, and
recent steps weigh more (a half-life of HALF_LIFE_DAYS), so the model follows the
seasons. Séances add the varied data everyday control rarely produces; they help but
aren't required.

Validation is honest: the known-valve data is cut into blocks in time order, each
block is predicted by a model fitted without it, and 1-hour and 3-hour forecasts are
scored against "the temperature stays the same" (persistence), the baseline to beat.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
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

ROOM_TERMS = ("a", "b", "c", "d", "h", "k")
RADIATOR_TERMS = ("e", "f", "g")
NON_NEGATIVE = {"a", "b", "c", "e", "f", "h", "k"}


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

    @property
    def known(self) -> np.ndarray:
        """Steps where the valve position is known (séance or heating control)."""
        return ~np.isnan(self.u)

    def __len__(self) -> int:
        """Number of steps."""
        return len(self.step)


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
    # Hours of known-valve data per regime (see coverage.py).
    coverage: dict[str, float] = field(default_factory=dict)
    # What became of the air conditioner terms: none (no airco data), waiting (not
    # enough data to validate), rejected (validated, no better), used.
    airco_status: str = "none"
    airco_rmse_3h: float | None = None  # validated error with the airco terms
    airco_base_rmse_3h: float | None = None  # and without

    @property
    def usable(self) -> bool:
        """True when there is a model to predict with at all."""
        return self.status == "fitted" and bool(self.coefficients)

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

    def step(
        self,
        t_room: float,
        t_rad: float,
        u: float,
        t_out: float | None,
        p_kw: float,
        p_air: float = 0.0,
    ) -> tuple[float, float]:
        """Advance one 5-minute step. p_air: air conditioner kW, + heating, - cooling."""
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
        )
        d_rad = k.get("e", 0.0) * u - k.get("f", 0.0) * (t_rad - t_room) + k.get("g", 0.0)
        return t_room + DT_HOURS * d_room, t_rad + DT_HOURS * d_rad

    def warmup_minutes(
        self,
        t_room: float,
        t_rad: float,
        target: float,
        t_out: float | None,
        p_kw: float = 0.0,
    ) -> int | None:
        """Minutes with the valve fully open until the room reaches target, or None."""
        if not self.usable:
            return None
        if t_room >= target:
            return 0
        for n in range(1, MAX_WARMUP_STEPS + 1):
            t_room, t_rad = self.step(t_room, t_rad, 1.0, t_out, p_kw)
            if not math.isfinite(t_room):
                return None
            if t_room >= target:
                return n * STEP_SECONDS // 60
        return None


# ---------------------------------------------------------------- preparation


def _nan(value: float | None) -> float:
    return float("nan") if value is None else float(value)


def resample(rows: Iterable[Row]) -> Series:
    """Average minutes into 5-minute steps. Steps with an open window are unusable."""
    buckets: dict[int, list[Row]] = {}
    for row in rows:
        buckets.setdefault(int(row.ts // STEP_SECONDS), []).append(row)
    steps = sorted(buckets)
    n = len(steps)
    t_room, t_rad, t_out, u, p_kw = (np.full(n, np.nan) for _ in range(5))
    p_air = np.zeros(n)
    has_airco = False
    defrost: set[int] = set()
    usable = np.zeros(n, dtype=bool)
    in_seance = np.zeros(n, dtype=bool)
    for i, s in enumerate(steps):
        group = buckets[s]

        def mean(values: list[float | None]) -> float:
            vals = [v for v in values if v is not None]
            return sum(vals) / len(vals) if vals else float("nan")

        t_room[i] = mean([r.t_room for r in group])
        t_rad[i] = mean([r.t_radiator for r in group])
        t_out[i] = mean([r.t_outdoor for r in group])
        p_kw[i] = mean([r.heat_power for r in group]) / 1000.0
        # Only trust the valve if Thermomancer held it for every minute of the step.
        if all(r.mode.startswith(KNOWN_VALVE_MODES) for r in group):
            u[i] = mean([r.valve for r in group]) / 100.0
        in_seance[i] = all(r.mode.startswith("seance") for r in group)
        for r in group:
            if r.airco_dir is not None:
                has_airco = True
                watts = r.airco_power
                p_air[i] += r.airco_dir * (1.0 if watts is None else watts / 1000.0) / len(group)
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
    x: np.ndarray, y: np.ndarray, names: Sequence[str], w: np.ndarray | None = None
) -> dict[str, float]:
    """Weighted least squares, dropping physical coefficients that come out negative."""
    if w is not None:
        root = np.sqrt(w)
        x, y = x * root[:, None], y * root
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


def _fit_room(
    series: Series,
    mask: np.ndarray,
    default_outdoor: float | None,
    w: np.ndarray,
    airco: bool = True,
) -> dict[str, float]:
    idx = _pairs(series, mask)
    if len(idx) < 12:
        return {}
    tr, trad, tout, p = series.t_room, series.t_rad, series.t_out, series.p_kw
    fallback = np.nan if default_outdoor is None else default_outdoor
    out = np.where(np.isnan(tout[idx]), fallback, tout[idx])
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
    air = series.p_air[idx] if airco and series.p_air is not None else None
    for name, values in (
        ("h", None if air is None else np.maximum(air, 0.0)),
        ("k", None if air is None else np.maximum(-air, 0.0)),
    ):
        if values is not None and np.ptp(values) >= MIN_POWER_SPREAD_KW:
            cols.append(values)
            names.append(name)
    coef = _nnls(np.column_stack(cols), y, names, w[idx])
    for name in ("c", "h", "k"):
        coef.setdefault(name, 0.0)
    return coef


def _fit_radiator(series: Series, mask: np.ndarray, w: np.ndarray) -> dict[str, float]:
    idx = _pairs(series, mask & series.known)
    if len(idx) < 12:
        return {}
    tr, trad, u = series.t_room, series.t_rad, series.u
    y = (trad[idx + 1] - trad[idx]) / DT_HOURS
    x = np.column_stack([u[idx], -(trad[idx] - tr[idx]), np.ones(len(idx))])
    return _nnls(x, y, RADIATOR_TERMS, w[idx])


def _fit(
    series: Series,
    mask: np.ndarray,
    default_outdoor: float | None,
    w: np.ndarray,
    airco: bool = True,
) -> dict[str, float]:
    room = _fit_room(series, mask, default_outdoor, w, airco)
    radiator = _fit_radiator(series, mask, w)
    if not room or not radiator:
        return {}
    return room | radiator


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
    fit: ModelFit, series: Series, start: int, end: int
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Squared errors at 1 h and 3 h for the model and persistence, within one run."""
    m1, m3, p1, p3 = [], [], [], []
    for s in range(start, end - H3, FORECAST_EVERY):
        t_room, t_rad = series.t_room[s], series.t_rad[s]
        for k in range(1, H3 + 1):
            i = s + k - 1
            out = series.t_out[i]
            t_room, t_rad = fit.step(
                t_room,
                t_rad,
                float(series.u[i]),
                None if math.isnan(out) else float(out),
                float(series.p_kw[i]),
                0.0 if series.p_air is None else float(series.p_air[i]),
            )
            if k == H1:
                m1.append((t_room - series.t_room[s + k]) ** 2)
                p1.append((series.t_room[s] - series.t_room[s + k]) ** 2)
            if k == H3:
                m3.append((t_room - series.t_room[s + k]) ** 2)
                p3.append((series.t_room[s] - series.t_room[s + k]) ** 2)
    return m1, m3, p1, p3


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


def _airco_present(series: Series, coefficients: dict[str, float]) -> bool:
    """True when the full fit gave the air conditioner a term worth validating."""
    return series.p_air is not None and (
        coefficients.get("h", 0.0) > 0 or coefficients.get("k", 0.0) > 0
    )


def _cross_validate(
    series: Series,
    blocks: list[np.ndarray],
    default_outdoor: float | None,
    w: np.ndarray,
    airco: bool,
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Squared 1 h and 3 h errors of the model and persistence over held-out blocks."""
    m1: list[float] = []
    m3: list[float] = []
    p1: list[float] = []
    p3: list[float] = []
    for block in blocks:
        lo, hi = int(block[0]), int(block[-1]) + 1
        held_out = np.zeros(len(series), dtype=bool)
        held_out[lo:hi] = True
        train = _fit(series, ~held_out, default_outdoor, w, airco)
        if not train:
            continue
        probe = ModelFit(coefficients=train, status="fitted", default_outdoor=default_outdoor)
        for start, end in _runs(series):
            s, e = max(start, lo), min(end, hi)
            if e - s > H3:
                a, b, c, d = _forecast_errors(probe, series, s, e)
                m1 += a
                m3 += b
                p1 += c
                p3 += d
    return m1, m3, p1, p3


def fit_room(rows: Iterable[Row], now: float | None = None) -> ModelFit:
    """Fit and validate one room's model from its stored rows."""
    series = resample(rows)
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
    known_out = series.t_out[~np.isnan(series.t_out)]
    result.default_outdoor = float(np.median(known_out)) if len(known_out) else None

    everything = np.ones(len(series), dtype=bool)
    coefficients = _fit(series, everything, result.default_outdoor, w)
    if not coefficients:
        result.status = "need_data"
        return result
    result.coefficients = {k: round(v, 6) for k, v in coefficients.items()}
    result.status = "fitted"

    if _airco_present(series, coefficients):
        # Not validated yet, so the model runs without the airco terms until it is.
        result.airco_status = "waiting"
        plain = _fit(series, everything, result.default_outdoor, w, False)
        result.coefficients = {k: round(v, 6) for k, v in plain.items()}
    if result.learning_hours < MIN_LEARNING_HOURS:
        return result

    # Blocked cross-validation over the known-valve steps, in time order.
    known_idx = np.nonzero(known)[0]
    n_blocks = max(2, min(MAX_BLOCKS, int(result.learning_hours // BLOCK_HOURS)))
    blocks = [b for b in np.array_split(known_idx, n_blocks) if len(b)]
    m1, m3, p1, p3 = _cross_validate(series, blocks, result.default_outdoor, w, True)
    if _airco_present(series, coefficients):
        # The airco terms are only kept when they forecast better than the same
        # model without them, on the same held-out blocks.
        base = _cross_validate(series, blocks, result.default_outdoor, w, False)
        with_rmse, base_rmse = _rmse(m3), _rmse(base[1])
        result.airco_rmse_3h = None if with_rmse is None else round(with_rmse, 3)
        result.airco_base_rmse_3h = None if base_rmse is None else round(base_rmse, 3)
        if with_rmse is not None and base_rmse is not None and with_rmse < base_rmse:
            result.airco_status = "used"
            result.coefficients = {k: round(v, 6) for k, v in coefficients.items()}
        else:
            result.airco_status = "rejected"
            plain = _fit(series, everything, result.default_outdoor, w, False)
            result.coefficients = {k: round(v, 6) for k, v in plain.items()}
            m1, m3, p1, p3 = base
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
