"""The per-room settings that are entities: their defaults, ranges and checks.

They are stored in the room's subentry next to the devices picked in the form. Changing
one applies right away, without a reload (except Only record, which changes who
regulates the TRV). No HA imports.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .const import (
    CONF_COMFORT_MAX,
    CONF_COMFORT_MIN,
    CONF_COMFORT_TEMPERATURE,
    CONF_DEAD_BAND_STEP,
    CONF_ECO_TEMPERATURE,
    CONF_EXERCISE_VALVE,
    CONF_LEARN_ONLY,
    CONF_PREHEAT,
    CONF_USE_SCHEDULE,
    CONF_VALVE_DEAD_BAND,
    CONF_VALVE_IDLE,
    CONF_VALVE_MAX,
    CONF_VALVE_MIN,
    CONF_WARN_UNREACHABLE,
    CONF_WINDOW_DETECTION,
    FROST_PROTECTION,
    HARD_MAX_TEMPERATURE,
)
from .controller import DEFAULT_DEAD_BAND


@dataclass(frozen=True)
class NumberSetting:
    """A setting with a range."""

    default: float
    low: float
    high: float
    step: float
    unit: str
    icon: str | None = None


NUMBERS: dict[str, NumberSetting] = {
    CONF_COMFORT_TEMPERATURE: NumberSetting(21, FROST_PROTECTION, HARD_MAX_TEMPERATURE, 0.5, "°C"),
    CONF_ECO_TEMPERATURE: NumberSetting(18, FROST_PROTECTION, HARD_MAX_TEMPERATURE, 0.5, "°C"),
    CONF_COMFORT_MIN: NumberSetting(17, FROST_PROTECTION, 22, 0.5, "°C"),
    CONF_COMFORT_MAX: NumberSetting(24, 18, HARD_MAX_TEMPERATURE, 0.5, "°C"),
    CONF_VALVE_DEAD_BAND: NumberSetting(DEFAULT_DEAD_BAND, 0, 40, 1, "%", "mdi:valve"),
    CONF_VALVE_IDLE: NumberSetting(0, 0, 100, 1, "%", "mdi:valve"),
    CONF_VALVE_MIN: NumberSetting(0, 0, 100, 1, "%", "mdi:valve"),
    CONF_VALVE_MAX: NumberSetting(100, 10, 100, 1, "%", "mdi:valve-open"),
    CONF_DEAD_BAND_STEP: NumberSetting(20, 5, 120, 5, "min", "mdi:timer-outline"),
    CONF_PREHEAT: NumberSetting(0, 0, 360, 15, "min", "mdi:clock-start"),
}
# Each switch: on or off by default, and its icon.
SWITCHES: dict[str, tuple[bool, str]] = {
    CONF_USE_SCHEDULE: (False, "mdi:calendar-clock"),
    CONF_WINDOW_DETECTION: (True, "mdi:window-open-variant"),
    CONF_EXERCISE_VALVE: (True, "mdi:arm-flex-outline"),
    CONF_WARN_UNREACHABLE: (True, "mdi:bell-outline"),
    CONF_LEARN_ONLY: (False, "mdi:eye-outline"),
}
SETTINGS = frozenset((*NUMBERS, *SWITCHES))
# Applied by the running room; any other change reloads Thermomancer.
LIVE_SETTINGS = SETTINGS - {CONF_LEARN_ONLY}
# Changing these doesn't change what the valve should do now.
QUIET_SETTINGS = frozenset(
    (CONF_DEAD_BAND_STEP, CONF_EXERCISE_VALVE, CONF_WARN_UNREACHABLE, CONF_WINDOW_DETECTION)
)


def number(data: Mapping[str, Any], key: str) -> float:
    """A number setting's value, or its default."""
    value = data.get(key)
    return float(NUMBERS[key].default if value is None else value)


def switch(data: Mapping[str, Any], key: str) -> bool:
    """A switch setting's value, or its default."""
    return bool(data.get(key, SWITCHES[key][0]))


def structure(data: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a room's configuration that needs a reload when it changes."""
    return {k: v for k, v in data.items() if k not in LIVE_SETTINGS}


def problems(data: Mapping[str, Any]) -> set[str]:
    """What is wrong with these settings together, as translation keys."""
    found = set()
    low, high = number(data, CONF_COMFORT_MIN), number(data, CONF_COMFORT_MAX)
    if low >= high:
        found.add("comfort_band")
    elif not all(
        low <= number(data, key) <= high for key in (CONF_COMFORT_TEMPERATURE, CONF_ECO_TEMPERATURE)
    ):
        found.add("preset_outside_band")
    largest = number(data, CONF_VALVE_MAX)
    if max(number(data, CONF_VALVE_MIN), number(data, CONF_VALVE_IDLE)) > largest:
        found.add("valve_limits")
    if largest <= number(data, CONF_VALVE_DEAD_BAND):
        found.add("valve_max_in_dead_band")
    return found
