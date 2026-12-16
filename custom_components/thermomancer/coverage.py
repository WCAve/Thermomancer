"""Data coverage: which conditions the model has seen enough of. Pure Python, no HA imports.

Everyday heating keeps a room near its target, so it produces plenty of half-open
valve but rarely the extremes that pin down how fast the radiator heats and cools.
Coverage counts, among steps with a known valve, the hours spent in each regime,
only in stretches of at least half an hour (a single step at full power says little
about how the radiator responds). A regime below its target is what a séance would
add, and that is what Thermomancer suggests.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# Only stretches at least this many consecutive 5-minute steps long count.
MIN_RUN_STEPS = 6


@dataclass(frozen=True)
class Regime:
    """A kind of data the model needs, and how to recognise it."""

    key: str
    low: float  # valve 0..1, inclusive
    high: float
    needed_hours: float
    label: str  # what's missing, as a sentence fragment
    why: str  # what a séance adds


REGIMES: tuple[Regime, ...] = (
    Regime(
        "full_heat",
        0.8,
        1.0,
        4.0,
        "the radiator heating at (nearly) full power",
        "how fast the radiator and the room warm up, which times the morning reheat",
    ),
    Regime(
        "valve_closed",
        0.0,
        0.005,
        6.0,
        "the room cooling with the valve shut",
        "how fast the radiator and the room lose heat, which tells when to stop heating",
    ),
    # Up to 35%: above that a radiator valve gives (nearly) full heat anyway.
    Regime(
        "part_open",
        0.01,
        0.35,
        4.0,
        "the valve slightly open (up to a third)",
        "how much heat small valve openings give, which matters most for holding a temperature",
    ),
)
BY_KEY = {r.key: r for r in REGIMES}


def _runs_of(mask: np.ndarray, step: np.ndarray) -> int:
    """Number of steps that sit in runs of at least MIN_RUN_STEPS consecutive steps."""
    total = 0
    run = 0
    for i in range(len(mask)):
        consecutive = i > 0 and step[i] == step[i - 1] + 1
        if mask[i] and (run == 0 or consecutive):
            run += 1
        else:
            if run >= MIN_RUN_STEPS:
                total += run
            run = 1 if mask[i] else 0
    if run >= MIN_RUN_STEPS:
        total += run
    return total


def measure(
    step: np.ndarray, u: np.ndarray, usable: np.ndarray, dt_hours: float
) -> dict[str, float]:
    """Hours of data per regime. `u` is NaN where the valve isn't known."""
    known = usable & ~np.isnan(u)
    filled = np.where(np.isnan(u), -1.0, u)
    hours = {}
    for regime in REGIMES:
        mask = known & (filled >= regime.low) & (filled <= regime.high)
        hours[regime.key] = round(_runs_of(mask, step) * dt_hours, 1)
    return hours


def missing(coverage: dict[str, float]) -> list[str]:
    """Regimes with less data than they need, most lacking first."""
    short = [
        (coverage.get(r.key, 0.0) / r.needed_hours, r.key)
        for r in REGIMES
        if coverage.get(r.key, 0.0) < r.needed_hours
    ]
    return [key for _, key in sorted(short)]


def suggestion(room: str, coverage: dict[str, float]) -> str | None:
    """A plain-language séance suggestion for what's missing, or None if nothing is."""
    keys = missing(coverage)
    if not keys:
        return None
    parts = [
        f"{BY_KEY[k].label} ({coverage.get(k, 0.0):g} of {BY_KEY[k].needed_hours:g} hours)"
        for k in keys
    ]
    first = BY_KEY[keys[0]]
    seen = "; ".join(parts)
    return (
        f"Thermomancer hasn't seen enough of {room} with {seen}. "
        f"A séance would teach it {first.why}. Plan one for when you're out for a few "
        f"hours, in the Séance planner on the Thermomancer panel; it aims at exactly this "
        f"and brings the room back to temperature by the time you set."
    )
