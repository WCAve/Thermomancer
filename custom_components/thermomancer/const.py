"""Constants for Thermomancer."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "thermomancer"
NAME: Final = "Thermomancer"

SUBENTRY_ROOM: Final = "room"

# Hub options
CONF_OUTDOOR_SENSOR: Final = "outdoor_sensor"
CONF_KEEP_DAYS: Final = "keep_days"
CONF_SUPPLY_SENSOR: Final = "supply_sensor"

# Room options
CONF_NAME: Final = "name"
CONF_TEMPERATURE_SENSOR: Final = "temperature_sensor"
CONF_TRV: Final = "trv"
CONF_VALVE_OPENING: Final = "valve_opening"
CONF_VALVE_CLOSING: Final = "valve_closing"
CONF_HEAT_SOURCES: Final = "heat_sources"
CONF_AIRCO: Final = "airco"
CONF_AIRCO_FREQUENCY: Final = "airco_frequency"
CONF_AIRCO_POWER: Final = "airco_power"
CONF_AIRCO_DEFROST: Final = "airco_defrost"
CONF_WINDOW_SENSORS: Final = "window_sensors"
CONF_INSIDE_DOORS: Final = "inside_doors"
CONF_HUMIDITY_SENSOR: Final = "humidity_sensor"
CONF_COMFORT_MIN: Final = "comfort_min"
CONF_COMFORT_MAX: Final = "comfort_max"
CONF_RETURN_TEMPERATURE: Final = "return_temperature"
CONF_RECOVERY_LEAD: Final = "recovery_lead_minutes"
CONF_LEARN_ONLY: Final = "learn_only"
# Off by default: Heat holds the temperature you set until you change it.
CONF_USE_SCHEDULE: Final = "use_schedule"
# On by default. Off: heating uses the PI controller with the default valve curve and
# never the learned model (which is still learned and shown).
CONF_USE_MODEL: Final = "use_model"
# Percent open below which the valve gives no heat. Empty: what a séance's opening test
# measured, or the standard one.
CONF_VALVE_DEAD_BAND: Final = "valve_dead_band"
# On by default. Off: no Repairs issue or notification when the room can't reach its
# target; heating is the same.
CONF_WARN_UNREACHABLE: Final = "warn_unreachable"
CONF_WINDOW_DETECTION: Final = "window_detection"
CONF_COMFORT_TEMPERATURE: Final = "comfort_temperature"
CONF_ECO_TEMPERATURE: Final = "eco_temperature"

DEFAULT_COMFORT_MIN: Final = 17.0
DEFAULT_COMFORT_MAX: Final = 24.0
DEFAULT_RETURN_TEMPERATURE: Final = 21.0
DEFAULT_COMFORT_TEMPERATURE: Final = 21.0
DEFAULT_ECO_TEMPERATURE: Final = 18.0
# Control uses the predictive planner from this model confidence on.
PLANNER_MIN_CONFIDENCE: Final = 60
# Plan every this many minutes.
CONTROL_EVERY_MINUTES: Final = 5
# Until the model knows how fast a room warms up, start reheating this long before "back by".
DEFAULT_RECOVERY_LEAD: Final = 180

# Absolute safety limits, never configurable past these.
FROST_PROTECTION: Final = 12.0
HARD_MAX_TEMPERATURE: Final = 27.0

# An air conditioner without a compressor-frequency sensor counts as running above this
# many watts (fan only draws far less).
AIRCO_ACTIVE_WATTS: Final = 150.0

TICK_INTERVAL: Final = timedelta(minutes=1)
# A sensor that has not reported for this long counts as stale.
# A room sensor that reports only when the temperature changes can stay silent for hours
# in a steady room. After QUIET_AFTER without a report, and only if the TRV's own reading
# has moved QUIET_RADIATOR_CHANGE since the sensor's last report (the room is probably
# changing, so a silent sensor is suspect), the valve is kept at no more than QUIET_HEAT;
# a live sensor reports as soon as that changes the temperature. After STALE_AFTER the
# sensor counts as dead either way.
QUIET_AFTER: Final = timedelta(minutes=60)
QUIET_RADIATOR_CHANGE: Final = 1.0  # °C
QUIET_HEAT: Final = 30.0  # percent of full heat (through the valve curve)
STALE_AFTER: Final = timedelta(hours=3)
# While Thermomancer holds the valve, the TRV's own setpoint is pushed so its internal
# regulation can't move the valve. A TRV with only an opening-degree entity is set high,
# so it always wants to heat and the valve sits at the opening degree Thermomancer writes.
TRV_SEANCE_SETPOINT: Final = 30.0
# A TRV with both degrees (Sonoff TRVZB) is set this low instead. It then never wants to
# heat and the valve sits at 100 - closing degree, which Thermomancer writes; the opening
# degree stays 100. If Home Assistant dies and the TRV's own sensor drops below this, the
# TRV opens fully by itself: a frost backstop.
TRV_FROST_BACKSTOP: Final = 7.0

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

# Pruning, nightly after learning. Minutes are kept as they are this long (the model
# only reads LEARN_WINDOW), 5-minute steps with a séance minute in them longer, and
# then merged into one row per 5 minutes. Rows older than keep_days are deleted.
KEEP_DAYS_OPTIONS: Final = ("365", "730", "1825", "0")  # 0: keep everything
DEFAULT_KEEP_DAYS: Final = 730
MINUTE_DAYS: Final = 90
SEANCE_MINUTE_DAYS: Final = 365
# Samples held in memory while the database can't be written (one day of 10 rooms).
MAX_PENDING_SAMPLES: Final = 14400
