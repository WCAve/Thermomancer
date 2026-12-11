"""Constants for Thermomancer."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "thermomancer"
NAME: Final = "Thermomancer"

SUBENTRY_ROOM: Final = "room"

# Hub options
CONF_OUTDOOR_SENSOR: Final = "outdoor_sensor"

# Room options
CONF_NAME: Final = "name"
CONF_TEMPERATURE_SENSOR: Final = "temperature_sensor"
CONF_TRV: Final = "trv"
CONF_VALVE_OPENING: Final = "valve_opening"
CONF_VALVE_CLOSING: Final = "valve_closing"
CONF_HEAT_SOURCES: Final = "heat_sources"
CONF_WINDOW_SENSORS: Final = "window_sensors"
CONF_COMFORT_MIN: Final = "comfort_min"
CONF_COMFORT_MAX: Final = "comfort_max"
CONF_RETURN_TEMPERATURE: Final = "return_temperature"
CONF_RECOVERY_LEAD: Final = "recovery_lead_minutes"
CONF_CONTROL_ENABLED: Final = "control_enabled"
CONF_WINDOW_DETECTION: Final = "window_detection"
CONF_COMFORT_TEMPERATURE: Final = "comfort_temperature"
CONF_ECO_TEMPERATURE: Final = "eco_temperature"

DEFAULT_COMFORT_MIN: Final = 17.0
DEFAULT_COMFORT_MAX: Final = 24.0
DEFAULT_RETURN_TEMPERATURE: Final = 21.0
DEFAULT_COMFORT_TEMPERATURE: Final = 21.0
DEFAULT_ECO_TEMPERATURE: Final = 18.0
# Comfort control uses the predictive planner from this model confidence on.
PLANNER_MIN_CONFIDENCE: Final = 60
# Plan every this many minutes.
CONTROL_EVERY_MINUTES: Final = 5
# Until the model knows how fast a room warms up, start reheating this long before "back by".
DEFAULT_RECOVERY_LEAD: Final = 180

# Absolute safety limits, never configurable past these.
FROST_PROTECTION: Final = 12.0
HARD_MAX_TEMPERATURE: Final = 27.0

TICK_INTERVAL: Final = timedelta(minutes=1)
# A sensor that has not reported for this long counts as stale.
STALE_AFTER: Final = timedelta(minutes=60)
# While the séance runs, the TRV's own setpoint is pushed here so its internal
# regulation never closes the valve on its own.
TRV_SEANCE_SETPOINT: Final = 30.0

# Learning: fit on this much history, and refit daily at this time.
LEARN_WINDOW: Final = timedelta(days=60)
LEARN_HOUR: Final = 3
LEARN_MINUTE: Final = 17
# A learned reheat lead is padded and kept within these bounds (minutes).
LEARNED_LEAD_FACTOR: Final = 1.2
LEARNED_LEAD_MARGIN: Final = 15
LEARNED_LEAD_MIN: Final = 60
LEARNED_LEAD_MAX: Final = 360

STORAGE_DIR: Final = "thermomancer"
DB_FILENAME: Final = "observations.db"
