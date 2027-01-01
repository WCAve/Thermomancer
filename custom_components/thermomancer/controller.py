"""Heating control: schedule, PI controller, valve curve and safety. No HA imports.

A PI controller decides how much heat a room needs, in percent of full heat; the valve
curve turns that into an opening. Safety rules wrap it.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

PRESET_COMFORT = "comfort"
PRESET_ECO = "eco"
PRESET_AWAY = "away"
PRESETS = (PRESET_COMFORT, PRESET_ECO, PRESET_AWAY)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Valve used when the room temperature can't be trusted: some heat, never a lot.
# Heat share (percent of full heat) held while the room sensor is silent or dead.
SAFE_HEAT = 30.0
# The valve curve: no heat up to the dead band (percent open), then heat share =
# 1 - (1 - x)^n over the rest of the travel (x = 0 at the dead band, 1 fully open). Real
# radiator valves pass nothing below 12-15% and nearly all their heat by 25%; a room's
# own dead band is a setting.
DEFAULT_DEAD_BAND = 12.0
CURVE_N = 6.0


def valve_for_heat(heat: float, dead_band: float = DEFAULT_DEAD_BAND) -> float:
    """Valve opening (percent) that gives `heat` percent of full heat."""
    share = min(1.0, max(0.0, heat / 100))
    if share <= 0.0:
        return 0.0
    if share >= 1.0:
        return 100.0
    dead = min(90.0, max(0.0, dead_band))
    x = 1.0 - (1.0 - share) ** (1.0 / CURVE_N)
    # The TRV takes whole percents; any heat at all needs at least one past the dead band.
    return float(max(round(dead + (100.0 - dead) * x), math.floor(dead) + 1))


SAFE_VALVE = valve_for_heat(SAFE_HEAT)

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


# ------------------------------------------------------------- PI controller


# The PI's integral waits while the room gets to its target within this many hours at the
# pace of the last half hour (and at least 10 minutes of it).
ON_ITS_WAY = 3.0
PACE_MINUTES = 30.0
PACE_MINUTES_MIN = 10.0
# At or above the target and still warming up faster than this (°C per hour): valve shut.
# Just over one 0.1 °C step of a coarse sensor in half an hour. Much lower, and the valve
# would keep opening and shutting instead of holding the room with a small, steady flow.
COASTING = 0.25
# Above the target the integral shrinks this many times as fast as it grows below it.
SHRINK = 4.0


@dataclass
class PIController:
    """Proportional-integral control on the room temperature, in percent of full heat.

    Its output goes through the valve curve (valve_for_heat) to become an opening, so
    each percent asks for the same extra heat whether the valve is nearly shut or open.

    The integral ends up holding the valve opening the room needs to stay at its target
    (its heat loss), so it is kept across restarts rather than learned anew
    each time. With an integral time of 2.5 hours (kp / ki) a lasting shortfall is made
    up within a few hours instead of most of a day.

    It doesn't grow while the room is on its way to the target (see ON_ITS_WAY): a warm-up
    says nothing about the heat the room needs to stay there, and what it added used to keep
    the valve open past the target. A little short and slow is better than too warm.

    For the same reason the valve shuts when the room gets to the target and is still warming
    up (see COASTING): the last few percent of the valve are enough to heat a small room on.
    """

    kp: float = 40.0  # % of full heat per °C below target
    ki: float = 16.0  # % of full heat per °C·hour
    feed_forward: float = 25.0  # % less per kW of other heat (an oven, a PC) ...
    feed_forward_max: float = 30.0  # ... but never more than this, so none blocks heating
    integral: float = 0.0
    # The last half hour: (minutes on the controller's own clock, room temperature).
    _recent: deque[tuple[float, float]] = field(default_factory=deque, init=False, repr=False)
    coasting: bool = field(default=False, init=False)  # shut, because the room is still rising

    def _pace(self, t_room: float, minutes: float) -> float:
        """How fast the room warmed up in the last half hour (°C per hour, 0 if unknown)."""
        clock = self._recent[-1][0] + minutes if self._recent else 0.0
        self._recent.append((clock, t_room))
        while clock - self._recent[0][0] > PACE_MINUTES:
            self._recent.popleft()
        since, before = self._recent[0]
        if clock - since < PACE_MINUTES_MIN:
            return 0.0
        return (t_room - before) / (clock - since) * 60

    def other_heat(self, p_kw: float) -> float:
        """How much less heat to ask for because of other heat in the room (percent)."""
        return min(self.feed_forward_max, self.feed_forward * max(0.0, p_kw))

    def update(self, target: float, t_room: float, p_kw: float, minutes: float) -> float:
        """New heat share (percent of full heat) after `minutes` minutes."""
        error = target - t_room
        pace = self._pace(t_room, minutes)
        on_its_way = 0 < error < pace * ON_ITS_WAY
        self.coasting = error <= 0 and pace > COASTING
        raw = self.kp * error + self.integral - self.other_heat(p_kw)
        # Anti-windup: only integrate when not pushing against a limit, or when the
        # error points away from it.
        at_floor = raw <= 0.0
        at_ceiling = raw >= 100.0
        pushing = (at_floor and error < 0) or (at_ceiling and error > 0)
        if not pushing and not on_its_way:
            ki = self.ki * (SHRINK if error < 0 else 1.0)
            self.integral += ki * error * minutes / 60
            self.integral = min(100.0, max(-50.0, self.integral))
        if self.coasting:
            return 0.0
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
    airco_cooling: bool = False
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
    if s.airco_cooling:
        # Never heat against the air conditioner, not even to hold the lowest temperature.
        return 0.0, "airco_cooling"
    return min(100.0, max(0.0, valve)), None
