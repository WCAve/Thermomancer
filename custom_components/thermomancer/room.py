"""Per-room runtime: read inputs, record observations, heat the room."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .airco import direction as airco_direction
from .const import (
    AIRCO_ACTIVE_WATTS,
    CONF_AIRCO,
    CONF_AIRCO_DEFROST,
    CONF_AIRCO_FREQUENCY,
    CONF_AIRCO_POWER,
    CONF_COMFORT_MAX,
    CONF_COMFORT_MIN,
    CONF_COMFORT_TEMPERATURE,
    CONF_DEAD_BAND_STEP,
    CONF_ECO_TEMPERATURE,
    CONF_EXERCISE_VALVE,
    CONF_HEAT_SOURCES,
    CONF_HUMIDITY_SENSOR,
    CONF_INSIDE_DOORS,
    CONF_LEARN_ONLY,
    CONF_PREHEAT,
    CONF_TEMPERATURE_SENSOR,
    CONF_TRV,
    CONF_USE_SCHEDULE,
    CONF_VALVE_CLOSING,
    CONF_VALVE_DEAD_BAND,
    CONF_VALVE_IDLE,
    CONF_VALVE_MAX,
    CONF_VALVE_MIN,
    CONF_VALVE_OPENING,
    CONF_WARN_UNREACHABLE,
    CONF_WINDOW_DETECTION,
    CONF_WINDOW_SENSORS,
    CONTROL_EVERY_MINUTES,
    DOMAIN,
    FROST_PROTECTION,
    HARD_MAX_TEMPERATURE,
    QUIET_AFTER,
    QUIET_HEAT,
    QUIET_RADIATOR_CHANGE,
    STALE_AFTER,
    TRV_FROST_BACKSTOP,
    TRV_HOLD_SETPOINT,
)
from .controller import (
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    SAFE_HEAT,
    PIController,
    SafetyInput,
    Schedule,
    apply_safety,
    valve_for_heat,
)
from .dead_band import LAST, SETTLE_MAX, DeadBandTest
from .health import (
    ISSUE_EXTERNAL,
    ISSUE_OFFSET,
    ISSUE_OUT_OF_REACH,
    OUT_OF_REACH_MARGIN,
    TRV_SETTING_ISSUES,
    HealthInput,
    evaluate,
)
from .settings import (
    LIVE_SETTINGS,
    QUIET_SETTINGS,
    SETTINGS,
    number,
    problems,
    switch,
)
from .shower import ShowerDetector
from .store import Row, Sample
from .window import WindowDetector

_LOGGER = logging.getLogger(__name__)

# Valve readings within this many percent of what we wrote count as "ours".
VALVE_TOLERANCE = 2.0
# Warn the user when the TRV still isn't handed back after this many minutes of retries.
RESTORE_WARN_AFTER = 15
# Hand the TRV back when a room's minute tick hasn't completed for this long.
WATCHDOG_AFTER = timedelta(minutes=10)
# How long a restore may take before the watchdog or shutdown gives up on it.
RESTORE_TIMEOUT = 20
# Home Assistant gives all shutdown jobs 20 seconds together; stay inside that.
SHUTDOWN_RESTORE_TIMEOUT = 15
# A valve that hasn't moved for this long is exercised, between 10:00 and 20:00: fully open
# and shut, each for this long once the TRV has taken it.
EXERCISE_AFTER = timedelta(days=7)
EXERCISE_HOURS = range(10, 20)
EXERCISE_HOLD = timedelta(minutes=2)
# An outside change to the TRV is put right; this many within CONFLICT_WINDOW and
# Thermomancer gives up and leaves the room in frost protection.
CONFLICT_LIMIT = 3
CONFLICT_WINDOW = timedelta(hours=1)
# Open-window detection pauses this long after the air conditioner last ran.
AIRCO_WINDOW_PAUSE = timedelta(minutes=15)
# Give the TRV this long to report a value we wrote before checking for conflicts.
WRITE_SETTLE = timedelta(minutes=3)
# TRV settings that fight the frost backstop, by the ZHA entity's translation key.
TRV_SETTING_KEYS = {
    ISSUE_OFFSET: "local_temperature_calibration",
    ISSUE_EXTERNAL: "external_temperature_sensor",
}


async def _nothing_recorded(since: float) -> list[Row]:
    return []


class TakeoverFailed(HomeAssistantError):
    """The TRV didn't accept the takeover; it has been put back (or will be)."""


@dataclass
class Readings:
    """One snapshot of the room's inputs."""

    t_room: float | None
    t_radiator: float | None
    t_outdoor: float | None
    valve: float | None
    heat_power: float | None
    window_open: bool
    room_stale: bool
    window_detected: bool = False
    # No report for QUIET_AFTER, though not yet stale: the valve is capped.
    room_quiet: bool = False
    # Air conditioner, when the room has one: +1 heating, -1 cooling, 0 idle (None: unknown).
    airco_dir: float | None = None
    airco_power: float | None = None  # W
    airco_hz: float | None = None
    airco_defrost: bool = False
    airco_unavailable: bool = False
    airco_conflict: bool = False  # compressor and mode or power disagree
    # An inside door open, a shower running (None when the room has neither), and the
    # humidity.
    door_open: bool | None = None
    shower: bool | None = None
    humidity: float | None = None


def _float(state: State | None) -> float | None:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


class Room:
    """Runtime for one room subentry."""

    def __init__(
        self,
        hass: HomeAssistant,
        subentry: ConfigSubentry,
        outdoor_sensor: str | None,
        record: Callable[[Sample], None],
        save_state: Callable[[], None],
    ) -> None:
        """Set up from the room's configuration."""
        self.hass = hass
        self.subentry = subentry
        self.id = subentry.subentry_id
        self.name = subentry.title
        cfg = subentry.data
        self.temperature_sensor: str = cfg[CONF_TEMPERATURE_SENSOR]
        self.trv: str = cfg[CONF_TRV]
        self.valve_opening: str = cfg[CONF_VALVE_OPENING]
        self.valve_closing: str | None = cfg.get(CONF_VALVE_CLOSING)
        self.heat_sources: list[str] = cfg.get(CONF_HEAT_SOURCES, [])
        self.window_sensors: list[str] = cfg.get(CONF_WINDOW_SENSORS, [])
        self.airco: str | None = cfg.get(CONF_AIRCO)
        self.airco_frequency: str | None = cfg.get(CONF_AIRCO_FREQUENCY)
        self.airco_power: str | None = cfg.get(CONF_AIRCO_POWER)
        self.airco_defrost: str | None = cfg.get(CONF_AIRCO_DEFROST)
        self.window_detector = WindowDetector()
        self.inside_doors: list[str] = cfg.get(CONF_INSIDE_DOORS, [])
        self.humidity_sensor: str | None = cfg.get(CONF_HUMIDITY_SENSOR)
        self.shower_detector = ShowerDetector()
        self._doors_were_open = False
        self._quiet_until: datetime | None = None
        self._load_settings(cfg)
        self.outdoor_sensor = outdoor_sensor
        self._record = record
        self.save_state = save_state
        # Reads back the recorded minutes from a unix time on; set once the database is open.
        self.recorded: Callable[[float], Awaitable[list[Row]]] = _nothing_recorded

        # "control" while Thermomancer holds the TRV; persisted, so a restart lets go of it.
        self.held_by: str | None = None
        # The TRV's own settings from before Thermomancer first took it over; a room that is
        # only recorded gets them back.
        self.trv_own: dict[str, Any] | None = None
        self.readings: Readings | None = None
        # When the room sensor last reported, and the TRV's reading then.
        self._room_reported_at: datetime | None = None
        self._rad_at_report: float | None = None
        # Control
        # Heat follows the schedule; "off" holds the room at comfort_min. The
        # TRV itself is never switched off (Sonoff TRVZBs misbehave after that).
        self.hvac_on = True
        # Set when control stopped itself (repeated outside changes, the watchdog);
        # cleared by the user pressing Heat or Off.
        self.control_stopped: str | None = None
        # Letting go of the TRV still has to land (after a restart or a failed write).
        self.restore_pending = False
        # While letting go, no valve write may slip in.
        self._releasing = False
        # When outside changes to the TRV were put right (see CONFLICT_LIMIT).
        self._conflicts: list[datetime] = []
        self._restore_failures = 0
        self.schedule = Schedule()
        self.override_target: float | None = None
        self.override_until: datetime | None = None
        # Without a schedule: the temperature Heat holds until it's changed, and the
        # preset it came from (None for a temperature set by hand).
        self.hold_target: float | None = None
        self.hold_preset: str | None = None
        self.safety_rule: str | None = None
        # Why the valve is where it is, for the panel: who decided (a safety rule
        # or the PI controller) and the numbers it decided from.
        self.why: dict[str, Any] | None = None
        self._pi_parts: dict[str, float] | None = None
        self._pi = PIController()
        self._last_control: datetime | None = None
        # The controller's last wish before the safety rules, reused between its steps.
        self._wish: float | None = None
        self._act_now = False
        # Measuring the valve's dead band, while that runs (started by the user).
        self.dead_band_test: DeadBandTest | None = None
        # Keeping the valve from seizing up: where it was last put, since when it is there,
        # and the openings still to visit while it is being exercised.
        self.valve_at: float | None = None
        self.valve_moved_at: datetime = dt_util.now()
        self._exercise: list[float] = []
        self._exercise_since: datetime | None = None
        # Health
        self.issues: set[str] = set()
        self._trv_missing_since: datetime | None = None
        self._airco_since: dict[str, datetime] = {}
        # Since when heating control has had the valve fully open and the room still
        # short of its target (see health.OUT_OF_REACH_MINUTES).
        self._full_since: datetime | None = None
        self._last_written: float | None = None
        self._last_write_at: datetime | None = None
        # The valve Thermomancer wants; differs from _last_written while a write fails.
        self._wanted: float | None = None
        # Minutes in a row a valve write (or takeover) failed, and the last error.
        self.write_failures = 0
        self.write_error: str | None = None
        # The TRV setpoint Thermomancer set at takeover (7 °C or 30 °C).
        self._held_at: float = TRV_HOLD_SETPOINT
        self._listeners: list[Callable[[], None]] = []
        self._busy = asyncio.Lock()
        # Watchdog: when the last minute tick completed, and whether it has tripped.
        self.last_tick: datetime = dt_util.now()
        self.watchdog_tripped = False
        self._stopping = False

    # ----------------------------------------------------------------- listeners

    @callback
    def async_add_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        """Register an entity update callback."""
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    # ----------------------------------------------------------------- settings

    def _load_settings(self, data: Mapping[str, Any]) -> None:
        """Take the settings that are entities from the room's configuration."""
        self.settings: dict[str, Any] = {k: v for k, v in data.items() if k in SETTINGS}
        self.comfort_min = max(number(data, CONF_COMFORT_MIN), FROST_PROTECTION)
        self.comfort_max = min(number(data, CONF_COMFORT_MAX), HARD_MAX_TEMPERATURE)
        self.presets = {
            PRESET_COMFORT: number(data, CONF_COMFORT_TEMPERATURE),
            PRESET_ECO: number(data, CONF_ECO_TEMPERATURE),
            PRESET_AWAY: self.comfort_min,
        }
        # Percent open below which the valve gives no heat.
        self.dead_band = number(data, CONF_VALVE_DEAD_BAND)
        self.valve_idle = number(data, CONF_VALVE_IDLE)
        self.valve_min = number(data, CONF_VALVE_MIN)
        self.valve_max = number(data, CONF_VALVE_MAX)
        self.dead_band_step = int(number(data, CONF_DEAD_BAND_STEP))
        self.preheat = timedelta(minutes=number(data, CONF_PREHEAT))
        self.use_schedule = switch(data, CONF_USE_SCHEDULE)
        self.window_detection = switch(data, CONF_WINDOW_DETECTION)
        self.exercise_valve = switch(data, CONF_EXERCISE_VALVE)
        self.warn_unreachable = switch(data, CONF_WARN_UNREACHABLE)
        self.learn_only = switch(data, CONF_LEARN_ONLY)

    @callback
    def apply_settings(self, data: Mapping[str, Any]) -> None:
        """Use changed settings right away, without letting go of the TRV."""
        old = self.settings
        new = {k: v for k, v in data.items() if k in SETTINGS}
        changed = {k for k in SETTINGS if old.get(k) != new.get(k)}
        if not changed:
            return
        self._load_settings(data)
        if self.override_target is not None:
            self.override_target = min(
                self.comfort_max, max(self.comfort_min, self.override_target)
            )
        if not self.window_detection:
            self.window_detector.reset()
        if not self.warn_unreachable:
            self.dismiss("reach")
        if self.dead_band_test is not None:
            self.dead_band_test.hold = timedelta(minutes=self.dead_band_step)
        if changed - QUIET_SETTINGS:
            self.act_now("a setting was changed")
        self.notify_listeners()

    @callback
    def change_setting(self, key: str, value: float | bool) -> None:
        """Change one setting (its entity was used), unless it doesn't fit the others."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if (subentry := entry.subentries.get(self.id)) is None:
                continue
            data = {**subentry.data, key: value}
            if wrong := problems(data) - problems(subentry.data):
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key=min(wrong))
            if key in LIVE_SETTINGS:
                self.apply_settings(data)
            self.hass.config_entries.async_update_subentry(entry, subentry, data=data)

    @callback
    def notify_listeners(self) -> None:
        for update in list(self._listeners):
            update()

    # ------------------------------------------------------------------- status

    @property
    def owner(self) -> str | None:
        """Who holds the valve: "control", or nobody."""
        return self.held_by

    @property
    def last_written(self) -> float | None:
        """The valve opening Thermomancer last wrote, if it holds the valve."""
        return self._last_written

    @property
    def pi_integral(self) -> float:
        """The PI controller's integral, kept across restarts."""
        return round(self._pi.integral, 3)

    def restore_pi(self, integral: Any) -> None:
        """Pick the PI controller's integral up again after a restart."""
        if isinstance(integral, (int, float)) and math.isfinite(integral):
            self._pi.integral = float(integral)

    @property
    def control_active(self) -> bool:
        """True while Thermomancer heats the room (drives the valve)."""
        return self.owner == "control"

    def control_blocked(self) -> str | None:
        """Why Thermomancer can't heat the room now, or None."""
        if self.learn_only:
            return "learn_only"
        if self.control_stopped is not None:
            return "control_stopped"
        return None

    # ----------------------------------------------------------------- schedule

    def target_at(self, when: datetime) -> float:
        """Target temperature at a moment: off, a manual override, else the schedule."""
        if not self.hvac_on:
            return self.comfort_min
        if not self.use_schedule:
            return self.held_target
        if self.override_until is not None and when < self.override_until:
            assert self.override_target is not None
            return self.override_target
        return self.presets[self.schedule.preset_at(when)]

    def _preheating(self, now: datetime) -> bool:
        """True when it's time to heat for the schedule's next, warmer temperature."""
        if not self.preheat or not self.use_schedule or not self.hvac_on:
            return False
        change = self.schedule.next_change(now)
        return (
            change is not None
            and change - now <= self.preheat
            and self.target_at(change) > self.target_at(now)
        )

    def heating_target(self, now: datetime) -> float:
        """What to heat to now: the target, or the next one while preheating for it."""
        if self._preheating(now):
            change = self.schedule.next_change(now)
            assert change is not None
            return self.target_at(change)
        return self.target_at(now)

    @property
    def preheating(self) -> bool:
        """True while heating ahead of the schedule's next, warmer temperature."""
        return self._preheating(dt_util.now())

    def next_change(self, now: datetime) -> datetime | None:
        """When the schedule next changes the target (never without a schedule)."""
        return self.schedule.next_change(now) if self.use_schedule else None

    @property
    def held_target(self) -> float:
        """What Heat holds without a schedule (comfort until something is set)."""
        if self.hold_target is None:
            return self.presets[PRESET_COMFORT]
        return min(self.comfort_max, max(self.comfort_min, self.hold_target))

    @property
    def current_target(self) -> float:
        """Target temperature now."""
        return self.target_at(dt_util.now())

    @property
    def current_preset(self) -> str | None:
        """The preset in force now, or None for a temperature set by hand."""
        now = dt_util.now()
        if not self.hvac_on:
            return None
        if not self.use_schedule:
            return PRESET_COMFORT if self.hold_target is None else self.hold_preset
        if self.override_until is not None and now < self.override_until:
            return None
        return self.schedule.preset_at(now)

    def set_override(self, target: float, preset: str | None = None) -> None:
        """Hold a temperature: until it's changed, or with a schedule until its next change."""
        now = dt_util.now()
        target = min(self.comfort_max, max(self.comfort_min, target))
        if not self.use_schedule:
            self.hold_target, self.hold_preset = target, preset
        else:
            self.override_target = target
            self.override_until = self.schedule.next_change(now) or now + timedelta(hours=24)
        self.save_state()
        self.act_now()
        self.notify_listeners()

    def set_schedule(self, schedule: Schedule) -> None:
        """Replace the weekly schedule and drop any override."""
        self.schedule = schedule
        self.override_target = self.override_until = None
        self.save_state()
        self.act_now()
        self.notify_listeners()

    def act_now(self, why: str = "the thermostat was changed") -> None:
        """Act on a new target right away instead of at the next 5-minute control step."""
        self._stop_dead_band_test(why)
        self._act_now = True
        if self.control_active and not self._busy.locked():
            self.hass.async_create_task(self._control_now(), eager_start=False)

    async def _control_now(self) -> None:
        if self._busy.locked():
            return  # the tick or a mode change is running; the next tick acts on it
        async with self._busy:
            if self.control_active and self.readings is not None and not self.restore_pending:
                await self._run_control(dt_util.now(), self.readings)
        self.notify_listeners()

    def valve_for(self, heat: float) -> float:
        """The opening (percent) for this share of full heat, on the room's curve and limits."""
        valve = valve_for_heat(heat, self.dead_band)
        smallest = max(self.valve_idle, self.valve_min) if valve > 0 else self.valve_idle
        return min(self.valve_max, max(smallest, valve))

    # ----------------------------------------------------------------- readings

    @property
    def steers_closing(self) -> bool:
        """True when the valve is driven through the closing degree (TRV held at 7 °C)."""
        return self.valve_closing is not None

    def _frost_setpoint(self) -> float:
        """The TRV's frost backstop: 7 °C, or its lowest setpoint if that is higher."""
        trv = self.hass.states.get(self.trv)
        low = trv.attributes.get("min_temp") if trv is not None else None
        if isinstance(low, (int, float)):
            return max(TRV_FROST_BACKSTOP, float(low))
        return TRV_FROST_BACKSTOP

    def _hold_setpoint(self) -> float:
        """The TRV setpoint while Thermomancer holds the valve."""
        return self._frost_setpoint() if self.steers_closing else TRV_HOLD_SETPOINT

    def valve_position(self) -> float | None:
        """Where the valve is, as far as Thermomancer drives it.

        With both degrees, 100 - closing degree while Thermomancer holds the TRV or the
        TRV isn't heating; otherwise the opening degree.
        """
        get = self.hass.states.get
        if self.steers_closing and (self.owner is not None or not self._trv_calls_for_heat()):
            # A TRV that isn't heating opens to 100 - closing degree. That is how
            # Thermomancer steers it, and also frost protection (opening and closing 100,
            # valve shut), which right after a restart used to read as 100% open.
            closing = _float(get(self.valve_closing))
            return None if closing is None else 100.0 - closing
        return _float(get(self.valve_opening))

    def _trv_calls_for_heat(self) -> bool:
        """True when the TRV itself is heating (its own opening degree applies)."""
        trv = self.hass.states.get(self.trv)
        if trv is None:
            return False
        action = trv.attributes.get("hvac_action")
        if isinstance(action, str):
            return action == "heating"
        current = trv.attributes.get("current_temperature")
        setpoint = trv.attributes.get("temperature")
        if isinstance(current, (int, float)) and isinstance(setpoint, (int, float)):
            return current < setpoint
        return False

    def read(self, now: datetime) -> Readings:
        """Read all inputs from the state machine."""
        get = self.hass.states.get
        room_state = get(self.temperature_sensor)
        t_room = _float(room_state)
        silent = now - room_state.last_reported if room_state is not None else None
        room_stale = t_room is None or silent is None or silent > STALE_AFTER
        trv = get(self.trv)
        t_rad = None
        if trv is not None:
            raw = trv.attributes.get("current_temperature")
            t_rad = float(raw) if isinstance(raw, (int, float)) else None
        reported = room_state.last_reported if room_state is not None else None
        if reported != self._room_reported_at:
            self._room_reported_at = reported
            self._rad_at_report = t_rad
        # A silent sensor in a steady room is just quiet: only when the TRV's own reading
        # moves while the room sensor says nothing may the room sensor have died.
        moved = (
            t_rad is None
            or self._rad_at_report is None
            or abs(t_rad - self._rad_at_report) >= QUIET_RADIATOR_CHANGE
        )
        room_quiet = not room_stale and silent is not None and silent > QUIET_AFTER and moved
        powers = [p for p in (_float(get(e)) for e in self.heat_sources) if p is not None]
        airco = self._read_airco(t_room)
        return Readings(
            t_room=t_room,
            t_radiator=t_rad,
            t_outdoor=_float(get(self.outdoor_sensor)) if self.outdoor_sensor else None,
            valve=self.valve_position(),
            heat_power=sum(powers) if powers else None,
            window_open=any(
                (s := get(e)) is not None and s.state == STATE_ON for e in self.window_sensors
            ),
            room_stale=room_stale,
            room_quiet=room_quiet,
            door_open=any(
                (s := get(e)) is not None and s.state == STATE_ON for e in self.inside_doors
            )
            if self.inside_doors
            else None,
            humidity=_float(get(self.humidity_sensor)) if self.humidity_sensor else None,
            **airco,
        )

    def _detect_shower(self, now: datetime, r: Readings) -> Readings:
        """Add whether a shower runs, from the humidity (rooms with a humidity sensor)."""
        if self.humidity_sensor is None:
            return r
        return replace(r, shower=self.shower_detector.update(now.timestamp(), r.humidity))

    def _read_airco(self, t_room: float | None) -> dict[str, Any]:
        """The air conditioner's side of Readings; empty when the room has none."""
        if self.airco is None:
            return {}
        get = self.hass.states.get
        state = get(self.airco)
        hz = _float(get(self.airco_frequency)) if self.airco_frequency else None
        watts = _float(get(self.airco_power)) if self.airco_power else None
        defrost = self.airco_defrost is not None and (
            (d := get(self.airco_defrost)) is not None and d.state == STATE_ON
        )
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            # A drop-out is unknown, never "off".
            return {"airco_unavailable": True, "airco_defrost": defrost}
        target = state.attributes.get("temperature")
        conflict = hz is not None and (
            (hz > 0 and state.state in ("off", "fan_only", "dry"))
            or (hz == 0 and watts is not None and watts > 2 * AIRCO_ACTIVE_WATTS)
        )
        return {
            "airco_conflict": conflict,
            "airco_dir": airco_direction(
                state.state,
                state.attributes.get("hvac_action"),
                hz,
                watts,
                t_room,
                float(target) if isinstance(target, (int, float)) else None,
                AIRCO_ACTIVE_WATTS,
            ),
            "airco_power": watts,
            "airco_hz": hz,
            "airco_defrost": defrost,
        }

    # --------------------------------------------------------------------- tick

    async def async_tick(self, now: datetime) -> None:
        """Called every minute."""
        if self._busy.locked() or self._stopping:
            return
        async with self._busy:
            r = self._detect_window(now, self._detect_shower(now, self.read(now)))
            self.readings = r
            mode = "observe"
            if self.restore_pending:
                await self._retry_restore()
            elif self.owner is None and self.control_blocked() is None:
                # Control that couldn't start yet (devices offline at startup).
                await self._sync_control()
            if not self.restore_pending and self.control_active:
                await self._run_control(now, r)
                if self.control_active:
                    mode = "control_pi"
            self._check_health(now, r)
            self._record(
                Sample(
                    room_id=self.id,
                    ts=now.timestamp(),
                    t_room=r.t_room,
                    t_radiator=r.t_radiator,
                    t_outdoor=r.t_outdoor,
                    valve=r.valve,
                    heat_power=r.heat_power,
                    window_open=r.window_open,
                    mode=mode,
                    airco_dir=r.airco_dir,
                    airco_power=r.airco_power,
                    airco_hz=r.airco_hz,
                    airco_defrost=r.airco_defrost,
                    door_open=r.door_open,
                    shower=r.shower,
                    humidity=r.humidity,
                )
            )
            self.last_tick = now
            self.watchdog_tripped = False
            self.notify_listeners()

    def _detect_window(self, now: datetime, r: Readings) -> Readings:
        """Add an open window that a sudden temperature drop gives away.

        Paused while the air conditioner heats or cools, while a shower runs, and for a
        while after either, and after an inside door opens: the air conditioner's cooling,
        or a warm bathroom's door opening onto a cool hallway, drops the room as fast as
        an open window.
        """
        doors_open = bool(r.door_open)
        if doors_open and not self._doors_were_open:
            self._quiet_until = now + AIRCO_WINDOW_PAUSE
        self._doors_were_open = doors_open
        if not self.window_detection or r.room_stale:
            return r
        if r.airco_dir or r.shower:
            self._quiet_until = now + AIRCO_WINDOW_PAUSE
        if self._quiet_until is not None and now < self._quiet_until:
            self.window_detector.reset()
            return r
        if self.window_detector.update(now.timestamp(), r.t_room):
            return replace(r, window_open=True, window_detected=True)
        return r

    # ------------------------------------------------------------------- health

    def _check_health(self, now: datetime, r: Readings) -> None:
        """Open or close this room's Repairs issues."""
        get = self.hass.states.get
        missing = any(
            (st := get(e)) is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            for e in (self.trv, self.valve_opening, self.valve_closing)
            if e is not None
        )
        if not missing:
            self._trv_missing_since = None
        elif self._trv_missing_since is None:
            self._trv_missing_since = now
        missing_minutes = (
            (now - self._trv_missing_since).total_seconds() / 60 if self._trv_missing_since else 0
        )
        if not self.control_active or self.safety_rule is not None:
            self._full_since = None
        full_minutes = (now - self._full_since).total_seconds() / 60 if self._full_since else 0.0
        wanted = evaluate(
            HealthInput(
                room_stale=r.room_stale,
                trv_missing_minutes=missing_minutes,
                write_failures=self.write_failures,
                write_error=self.write_error,
                **self._airco_health(now, r),
                **self._trv_health(),
                full_valve_short_minutes=full_minutes if self.warn_unreachable else 0.0,
                target=self.heating_target(now),
                room_temperature=r.t_room,
            )
        )
        for key, placeholders in wanted.items():
            fixable = key in TRV_SETTING_ISSUES
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"{key}_{self.id}",
                is_fixable=fixable,
                data={"room_id": self.id, "kind": key, **placeholders} if fixable else None,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders={"room": self.name, **placeholders},
            )
            if key == ISSUE_OUT_OF_REACH and key not in self.issues:
                self.notify(
                    f"{self.name} hasn't reached {placeholders['target']} °C after "
                    f"{placeholders['hours']} hours with the valve as far open as it may go (it is "
                    f"{placeholders['temperature']} °C). The radiator can't deliver more: "
                    "the building's water may not be hot enough, the valve may be stuck or "
                    "the radiator may be too small for this target. Thermomancer keeps "
                    "heating; this clears by itself once the room gets there.",
                    topic="reach",
                )
        for key in self.issues - wanted.keys():
            ir.async_delete_issue(self.hass, DOMAIN, f"{key}_{self.id}")
        self.issues = set(wanted)

    def _airco_health(self, now: datetime, r: Readings) -> dict[str, float]:
        """Minutes in a row each air conditioner problem has lasted."""
        if self.airco is None:
            return {}
        out: dict[str, float] = {}
        for key, active in (
            ("airco_unavailable_minutes", r.airco_unavailable),
            ("airco_conflict_minutes", r.airco_conflict),
            ("airco_defrost_minutes", r.airco_defrost),
        ):
            if not active:
                self._airco_since.pop(key, None)
                continue
            since = self._airco_since.setdefault(key, now)
            out[key] = (now - since).total_seconds() / 60
        return out

    def trv_settings(self) -> dict[str, str]:
        """The TRV's setting entities that can fight the frost backstop, by issue key.

        Found on the TRV's device by their ZHA translation keys (Sonoff TRVZB).
        """
        registry = er.async_get(self.hass)
        trv = registry.async_get(self.trv)
        if trv is None or trv.device_id is None:
            return {}
        wanted = {v: k for k, v in TRV_SETTING_KEYS.items()}
        found: dict[str, str] = {}
        for entry in er.async_entries_for_device(registry, trv.device_id):
            if (key := wanted.get(entry.translation_key or "")) is not None:
                found[key] = entry.entity_id
        return found

    def _trv_health(self) -> dict[str, Any]:
        """TRV settings and readings for the health check (frost backstop rooms only)."""
        if not self.steers_closing or self.learn_only:
            return {}
        get = self.hass.states.get
        settings = self.trv_settings()
        out: dict[str, Any] = {}
        if (offset := settings.get(ISSUE_OFFSET)) is not None:
            out["trv_offset"] = _float(get(offset))
        if (external := settings.get(ISSUE_EXTERNAL)) is not None:
            out["trv_external_sensor"] = (s := get(external)) is not None and s.state == STATE_ON
        if self.owner is not None and self.readings is not None:
            out["trv_reading"] = self.readings.t_radiator
            out["trv_setpoint"] = self._held_at
        return out

    async def async_fix_trv_setting(self, kind: str) -> bool:
        """Repairs Fix: set the offset to 0 or switch the external sensor off."""
        entity_id = self.trv_settings().get(kind)
        if entity_id is None:
            return False
        if kind == ISSUE_OFFSET:
            await self._call("number", "set_value", {"entity_id": entity_id, "value": 0})
        elif kind == ISSUE_EXTERNAL:
            await self._call("switch", "turn_off", {"entity_id": entity_id})
        else:
            return False
        _LOGGER.info("%s: %s fixed from Repairs", self.name, kind)
        return True

    def clear_issues(self) -> None:
        """Remove this room's issues, for example when Thermomancer unloads."""
        for key in self.issues:
            ir.async_delete_issue(self.hass, DOMAIN, f"{key}_{self.id}")
        self.issues = set()

    # ------------------------------------------------------------------ control

    async def _run_control(self, now: datetime, r: Readings) -> None:
        """One minute of control: safety every minute, the PI controller every 5."""
        if (conflict := self._conflict(now, r)) is not None and await self._handle_conflict(
            now, conflict
        ):
            return
        if (blocked := self.control_blocked()) is not None:
            await self.async_stop_control(f"heating is no longer allowed ({blocked})")
            return
        safety = SafetyInput(
            t_room=r.t_room,
            room_stale=r.room_stale,
            window_open=r.window_open,
            frost=FROST_PROTECTION,
            hard_max=HARD_MAX_TEMPERATURE,
            airco_cooling=r.airco_dir is not None and r.airco_dir < 0,
            safe_valve=self.valve_for(SAFE_HEAT),
        )
        forced, rule = apply_safety(0.0, safety)
        self.safety_rule = rule
        if rule is not None:
            # A safety rule decides the valve. The controller sits it out (so the PI
            # doesn't wind up behind an open window) and starts again once it lets go.
            self._act_now = True
            self.why = {"by": "safety", "rule": rule, "valve": forced}
            self._stop_dead_band_test(f"a safety rule took over ({rule.replace('_', ' ')})")
            self._exercise = []
            await self._write_valve(forced, now)
            return
        if self.dead_band_test is not None and await self._run_dead_band_test(now, r):
            return
        if await self._run_exercise(now):
            return
        due = (
            self._act_now
            or self._last_control is None
            or self._wish is None
            or now - self._last_control >= timedelta(minutes=CONTROL_EVERY_MINUTES)
        )
        # A silent sensor gives the same temperature over and over: the controller waits
        # for a fresh one rather than winding up on an old one.
        if due and not (r.room_quiet and self._wish is not None):
            self._wish = self._pi_wish(now, r)
            self._last_control = now
            self._act_now = False
        # Between its steps, keep going for the last wish (retrying it if its write failed).
        valve, _ = apply_safety(self._wish or 0.0, safety)
        cap = self.valve_for(QUIET_HEAT) if r.room_quiet else None
        if cap is not None:
            valve = min(valve, cap)
        self.why = {
            "by": "control",
            "target": self.heating_target(now),
            "preheating": self._preheating(now),
            "room": r.t_room,
            "hvac_on": self.hvac_on,
            "pi": self._pi_parts,
            "dead_band": self.dead_band,
            "wish": self._wish,
            "quiet_cap": cap,
            "valve": valve,
        }
        await self._write_valve(valve, now)
        short = r.t_room is not None and r.t_room < self.heating_target(now) - OUT_OF_REACH_MARGIN
        if valve >= min(99, self.valve_max) and short:
            self._full_since = self._full_since or now
        else:
            self._full_since = None

    def _pi_wish(self, now: datetime, r: Readings) -> float:
        """The opening the PI controller wants."""
        assert r.t_room is not None
        p_kw = (r.heat_power or 0.0) / 1000
        # A long gap (a safety rule, a restart) mustn't turn into one big integral step.
        minutes = (
            min(CONTROL_EVERY_MINUTES, (now - self._last_control).total_seconds() / 60)
            if self._last_control is not None
            else CONTROL_EVERY_MINUTES
        )
        target = self.heating_target(now)
        heat = self._pi.update(target, r.t_room, p_kw, minutes)
        pi = self._pi
        self._pi_parts = {
            "gap": round(pi.kp * (target - r.t_room), 1),
            "held": round(pi.integral, 1),
            "other_heat": round(-pi.other_heat(p_kw), 1),
            "other_kw": round(p_kw, 2),
            "heat": round(heat, 1),
            "coasting": pi.coasting,
        }
        self.save_state()  # the PI's integral survives a restart
        return self.valve_for(heat)

    async def _run_exercise(self, now: datetime) -> bool:
        """Move a valve that sat still for a week fully open and shut, so it doesn't seize.

        Only in the daytime (the motor makes noise). True while it is busy; heating waits.
        """
        if not self.exercise_valve:
            self._exercise = []
            return False
        if not self._exercise:
            still = now - self.valve_moved_at
            if still < EXERCISE_AFTER or now.hour not in EXERCISE_HOURS:
                return False
            _LOGGER.info("%s: exercising the valve after %d days", self.name, still.days)
            # The far end first, so the valve makes its full stroke.
            self._exercise = [0.0, 100.0] if (self._last_written or 0) > 50 else [100.0, 0.0]
            self._exercise_since = None
        elif self._exercise_since is not None and now - self._exercise_since >= EXERCISE_HOLD:
            self._exercise.pop(0)
            self._exercise_since = None
            if not self._exercise:
                return False
        valve = self._exercise[0]
        self.why = {"by": "exercise", "valve": valve}
        self._act_now = True  # heating decides afresh afterwards
        await self._write_valve(valve, now)
        if self._exercise_since is None and self._last_written == valve:
            self._exercise_since = now
        return True

    # ------------------------------------------------------------ dead band test

    async def async_measure_dead_band(self) -> None:
        """Start measuring the valve's dead band, or stop a measurement that runs."""
        if self.dead_band_test is not None:
            self._stop_dead_band_test("you stopped it")
            self.act_now()
            self.notify_listeners()
            return
        r = self.readings
        if (
            not self.control_active
            or self.restore_pending
            or self.safety_rule is not None
            or r is None
            or r.t_radiator is None
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="dead_band_not_now",
                translation_placeholders={"room": self.name},
            )
        now = dt_util.now()
        test = DeadBandTest(
            last=int(min(LAST, self.valve_max)), hold=timedelta(minutes=self.dead_band_step)
        )
        if self.valve_at == 0:
            # The valve may have been shut for a while: that cooling counts too.
            shut_since = max(now - SETTLE_MAX, self.valve_moved_at)
            rows = await self.recorded(shut_since.timestamp())
            if self.dead_band_test is not None or not self.control_active:
                return  # pressed twice, or heating stopped meanwhile
            test.cooled_before(
                now, [(dt_util.utc_from_timestamp(w.ts), w.t_radiator, w.valve) for w in rows]
            )
        self.dead_band_test = test
        self.notify(
            "Measuring from which opening the radiator gives heat. The valve stays shut until "
            "the radiator has cooled down (at most 3 hours, counted from when it shut) and "
            "then opens a little further "
            f"every {self.dead_band_step} minutes. That can take most of a day, and the room "
            "cools meanwhile. Changing the thermostat or pressing the button again stops it.",
            topic="dead_band",
        )
        if not self._busy.locked():
            await self._control_now()

    async def _run_dead_band_test(self, now: datetime, r: Readings) -> bool:
        """One minute of the test. False when it is over and heating carries on."""
        test = self.dead_band_test
        assert test is not None and r.t_room is not None
        if r.t_radiator is None:
            self._stop_dead_band_test("the TRV reports no temperature")
        elif r.t_room < self.comfort_min:
            self._stop_dead_band_test("the room got colder than Never colder than")
        else:
            valve = test.step(now, r.t_room, r.t_radiator, self._last_written)
            if not test.finished:
                self.why = {
                    "by": "dead_band_test",
                    "settling": test.settling,
                    "valve": valve,
                    "step_minutes": self.dead_band_step,
                }
                self._full_since = None
                self._act_now = True  # heating decides afresh afterwards
                await self._write_valve(valve, now)
                return True
            self._dead_band_measured(test)
        return False

    def _dead_band_measured(self, test: DeadBandTest) -> None:
        """Tell the user, and make the result the room's setting."""
        self.dead_band_test = None
        if test.result is None:
            self.notify(
                f"The radiator didn't get warm with the valve open up to {test.last}%, so the "
                f"dead band stays at {self.dead_band:g}%. The TRV may sit too far from the "
                "radiator to feel it, or the building's water was cold.",
                topic="dead_band",
            )
            return
        self.notify(
            f"{self.name}'s radiator gives no heat up to {test.result}% open. That is now the "
            f"room's dead band (it was {self.dead_band:g}%). You can change it on the room's "
            "device page.",
            topic="dead_band",
        )
        _LOGGER.info("%s: measured a dead band of %d%%", self.name, test.result)
        self.change_setting(CONF_VALVE_DEAD_BAND, test.result)

    def _stop_dead_band_test(self, why: str) -> None:
        if self.dead_band_test is None:
            return
        self.dead_band_test = None
        self.notify(
            f"Measuring the dead band stopped: {why}. It stays at {self.dead_band:g}%, and "
            "heating carries on as usual.",
            topic="dead_band",
        )

    async def async_set_hvac(self, on: bool) -> None:
        """Heat (the temperature set, or the schedule) or off (hold comfort_min).

        Heat goes back to the temperature that was set or, with a schedule, to the
        schedule or a manual temperature that is still running.
        Either one also restarts control that stopped itself.
        """
        # In a room Thermomancer only watches, the mode is just remembered.
        async with self._busy:
            self.hvac_on = on
            self.control_stopped = None
            self._conflicts.clear()
            self._stop_dead_band_test("the thermostat was changed")
            self.save_state()
            await self._sync_control()
            self._act_now = True
            if self.control_active and self.readings is not None:
                await self._run_control(dt_util.now(), self.readings)
        self.notify_listeners()

    async def _sync_control(self) -> None:
        """Take the valve for control, or give it back, to match what's allowed."""
        want = self.control_blocked() is None and not self._stopping
        if want and self.owner is None and not self.restore_pending and self.devices_ready():
            try:
                await self._take_over("control")
            except TakeoverFailed:
                return  # tried again next minute
            self._control_reset()
            _LOGGER.info("%s: heating control started", self.name)
        elif not want and self.control_active:
            await self.async_release()
            self._control_reset()
            self._stop_dead_band_test("heating stopped")
            self.safety_rule = None
            _LOGGER.info("%s: heating control let go of the TRV", self.name)

    def _control_reset(self) -> None:
        """Decide afresh. The PI's integral stays: it holds what the room needs."""
        self._exercise = []
        self._last_control = None
        self._wish = None

    async def async_stop_control(self, reason: str) -> None:
        """Stop heating the room because something went wrong; the user must start it again."""
        if not self.learn_only:
            self.control_stopped = reason
        await self._sync_control()
        self.save_state()
        self._notify_stopped(reason, self.owner is None)

    def _notify_stopped(self, reason: str, released: bool) -> None:
        self.notify(
            f"Thermomancer stopped heating {self.name}: {reason}. {self._handback_text(released)} "
            "Press Heat or Off on the room's thermostat to start it again.",
            topic="control",
        )

    def _handback_text(self, released: bool) -> str:
        """What happened to the TRV when Thermomancer let go of it, in a sentence."""
        if self.learn_only:
            if released:
                return "The TRV is back on its own settings."
            return (
                "The TRV isn't responding yet; Thermomancer keeps trying to put its own "
                "settings back."
            )
        if released:
            return "The radiator is in frost protection (the TRV at 7 °C, valve shut)."
        return (
            "The TRV isn't responding yet; Thermomancer keeps trying to put it in frost protection."
        )

    async def async_resume_after_start(self) -> None:
        """At startup, pick heating control up again."""
        if not self.warn_unreachable:
            self.dismiss("reach")  # shown before the warning was switched off
        async with self._busy:
            if self.control_blocked() is None:
                await self._sync_control()

    async def _handle_conflict(self, now: datetime, conflict: str) -> bool:
        """Something else changed the TRV: put Thermomancer's settings back.

        After CONFLICT_LIMIT of these within CONFLICT_WINDOW, something keeps fighting:
        stop heating and let go of the TRV. Returns True then.
        """
        self._conflicts = [t for t in self._conflicts if now - t < CONFLICT_WINDOW] + [now]
        if len(self._conflicts) >= CONFLICT_LIMIT:
            self._conflicts.clear()
            reason = f"{conflict} ({CONFLICT_LIMIT} times within an hour)"
            _LOGGER.warning("%s: giving up: %s", self.name, reason)
            await self.async_stop_control(reason)
            return True
        _LOGGER.warning("%s: %s; putting Thermomancer's settings back", self.name, conflict)
        try:
            await self._apply_hold()
        except HomeAssistantError as err:
            self._write_failed(err, "putting the TRV's settings back")
        else:
            self._write_ok()
        # Write the valve again too, and give the TRV time to report it.
        self._last_written = None
        self._last_write_at = now
        self.notify(
            f"Something changed {self.name}'s TRV: {conflict}. Thermomancer put its own "
            f"settings back. If this happens {CONFLICT_LIMIT} times within an hour, it stops "
            "and leaves the radiator in frost protection.",
            topic="control",
        )
        return False

    def _conflict(self, now: datetime, r: Readings) -> str | None:
        trv = self.hass.states.get(self.trv)
        if trv is not None and trv.state == "off":
            return f"{self.trv} was switched off"
        settled = (
            self._last_written is not None
            and self._last_write_at is not None
            and now - self._last_write_at > WRITE_SETTLE
        )
        if not settled:
            return None
        assert self._last_written is not None
        if r.valve is not None and abs(r.valve - self._last_written) > VALVE_TOLERANCE:
            return (
                f"something else changed the valve to {r.valve:.0f}% "
                f"(Thermomancer set {self._last_written:.0f}%)"
            )
        if self.steers_closing:
            opening = _float(self.hass.states.get(self.valve_opening))
            if opening is not None and abs(opening - 100.0) > VALVE_TOLERANCE:
                return f"something else changed the opening degree to {opening:.0f}%"
            have = trv.attributes.get("temperature") if trv is not None else None
            if isinstance(have, (int, float)) and abs(have - self._held_at) > 0.25:
                return f"something else changed the TRV's setpoint to {have:g} °C"
        return None

    # ------------------------------------------------------------------ actions

    async def _call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        if domain == "climate" and (
            service == "turn_off" or (service == "set_hvac_mode" and data.get("hvac_mode") == "off")
        ):
            # Never switch a TRV off: Sonoff TRVZBs then ignore valve writes and may
            # start heating by themselves. Turn it down to its lowest setpoint instead.
            _LOGGER.warning("%s: not switching %s off, turning it down", self.name, self.trv)
            await self._trv_minimum()
            return
        await self.hass.services.async_call(domain, service, data, blocking=True)

    async def _trv_minimum(self) -> None:
        """Heat mode at the TRV's lowest setpoint: closed, but still listening."""
        trv = self.hass.states.get(self.trv)
        low = trv.attributes.get("min_temp") if trv is not None else None
        await self.hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": self.trv, "hvac_mode": "heat"}, blocking=True
        )
        await self.hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": self.trv, "temperature": float(low) if low is not None else 5.0},
            blocking=True,
        )

    async def _write_valve(self, value: float, now: datetime) -> None:
        """Set the valve. A write that fails (Zigbee timeout, TRV asleep) is retried
        the next minute instead of breaking the tick; a run of failures is a Repairs issue.
        """
        value = float(max(0, min(100, round(value))))
        if self.owner is None or self._releasing or self._stopping:
            # Let go of (or letting go of) the TRV: a write still on its way from a tick
            # that started earlier must not land on a TRV Thermomancer no longer holds.
            return
        self._wanted = value
        if self._last_written == value:
            return
        try:
            if self.steers_closing:
                # The TRV sits below its setpoint-to-heat, so the closing degree is the valve.
                await self._call(
                    "number", "set_value", {"entity_id": self.valve_closing, "value": 100 - value}
                )
            else:
                await self._call(
                    "number", "set_value", {"entity_id": self.valve_opening, "value": value}
                )
        except HomeAssistantError as err:
            self._write_failed(err, f"setting the valve to {value:.0f}%")
            return
        self._write_ok()
        self._last_written = value
        self._last_write_at = now
        if self.valve_at != value:
            if self.valve_at is not None:
                self.valve_moved_at = now
            self.valve_at = value
            self.save_state()

    def _write_failed(self, err: Exception, what: str) -> None:
        self.write_failures += 1
        self.write_error = str(err) or type(err).__name__
        if self.write_failures == 1 or self.write_failures % 10 == 0:
            _LOGGER.warning(
                "%s: %s failed (%s), %d minute(s) in a row; retrying",
                self.name,
                what,
                self.write_error,
                self.write_failures,
            )

    def _write_ok(self) -> None:
        if self.write_failures:
            _LOGGER.info("%s: valve writes work again", self.name)
        self.write_failures = 0
        self.write_error = None

    def _looks_held(self, temperature: Any) -> bool:
        """True when a TRV setpoint is one Thermomancer sets, not the TRV's own."""
        if not isinstance(temperature, (int, float)):
            return False
        return any(
            abs(temperature - mine) <= 0.25 for mine in (self._frost_setpoint(), TRV_HOLD_SETPOINT)
        )

    def owes_own_settings(self) -> bool:
        """True when a room that is only recorded still has Thermomancer's TRV settings.

        That is the case right after the option was switched on: unloading left the TRV in
        frost protection, but from now on the TRV regulates the room itself.
        """
        if not self.learn_only or not self.trv_own:
            return False
        trv = self.hass.states.get(self.trv)
        have = trv.attributes.get("temperature") if trv is not None else None
        return have is None or self._looks_held(have)

    def _remember_own_settings(self) -> None:
        """Keep the TRV's own settings, unless it is already set up by Thermomancer."""
        get = self.hass.states.get
        trv = get(self.trv)
        temperature = trv.attributes.get("temperature") if trv else None
        if trv is None or self._looks_held(temperature):
            return
        self.trv_own = {
            "trv_hvac_mode": trv.state,
            "trv_temperature": temperature,
            "valve_opening": _float(get(self.valve_opening)),
            "valve_closing": _float(get(self.valve_closing)) if self.valve_closing else None,
        }

    async def _take_over(self, owner: str) -> None:
        """Note who holds the TRV (persisted first), then set it up for Thermomancer's valve."""
        if self.owner is not None:
            raise RuntimeError("Thermomancer still holds the TRV")
        if self._stopping:
            raise TakeoverFailed("Thermomancer is stopping")
        self._remember_own_settings()
        self.held_by = owner
        self.save_state()  # persist before touching anything
        self._last_written = None
        self._wanted = None
        try:
            await self._apply_hold()
        except HomeAssistantError as err:
            # Half taken over is worse than not at all: let go properly.
            self._write_failed(err, "taking over the TRV")
            await self.async_release()
            raise TakeoverFailed(str(err)) from err
        self._write_ok()

    async def _apply_hold(self) -> None:
        """Set the TRV up so Thermomancer's valve writes decide the valve.

        A TRV with both degrees goes to the 7 °C frost backstop with the opening degree
        at 100; the closing degree then sets the valve. One with only an opening degree
        goes to 30 °C, so it always wants to heat and the opening degree sets the valve.
        """
        await self._call("climate", "set_hvac_mode", {"entity_id": self.trv, "hvac_mode": "heat"})
        self._held_at = self._hold_setpoint()
        await self._call(
            "climate", "set_temperature", {"entity_id": self.trv, "temperature": self._held_at}
        )
        if self.steers_closing:
            await self._call(
                "number", "set_value", {"entity_id": self.valve_opening, "value": 100.0}
            )

    def devices_ready(self) -> bool:
        """True when the TRV and its valve entities are online, so writes can land."""
        for entity_id in (self.trv, self.valve_opening, self.valve_closing):
            if entity_id is None:
                continue
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                return False
        return True

    def _handback_target(self) -> dict[str, Any]:
        """How the TRV is left when Thermomancer lets go of it.

        A room Thermomancer heats goes to frost protection: the TRV at its 7 °C backstop
        with the valve shut, so it only opens by itself when its own sensor drops below
        that. A room that is only recorded, where the TRV regulates the room, gets its own settings
        back.
        """
        if self.learn_only and self.trv_own:
            return self.trv_own
        return {
            "trv_hvac_mode": "heat",
            "trv_temperature": self._frost_setpoint(),
            "valve_opening": 100.0,
            "valve_closing": 100.0 if self.steers_closing else None,
        }

    def _landed(self, target: dict[str, Any]) -> bool:
        """Check that the TRV really reports what it was set to."""
        get = self.hass.states.get
        for entity_id, key in (
            (self.valve_opening, "valve_opening"),
            (self.valve_closing, "valve_closing"),
        ):
            want = target.get(key)
            if entity_id is None or want is None:
                continue
            have = _float(get(entity_id))
            if have is None or abs(have - want) > VALVE_TOLERANCE:
                return False
        trv = get(self.trv)
        if trv is None or trv.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "off"):
            return False
        mode = target.get("trv_hvac_mode")
        if mode not in (None, "off") and trv.state != mode:
            return False
        if mode != "off" and target.get("trv_temperature") is not None:
            have = trv.attributes.get("temperature")
            if not isinstance(have, (int, float)) or abs(have - target["trv_temperature"]) > 0.05:
                return False
        return True

    async def async_release(self) -> bool:
        """Let go of the TRV: frost protection, or its own settings in a room that is only recorded.

        Returns False, and keeps trying every minute, when the TRV doesn't report the
        new settings yet (for example while ZHA is still starting up).
        """
        self._last_written = None
        self._wanted = None
        if self.owner is None:
            self.restore_pending = False
            return True
        if not self.devices_ready():
            self.restore_pending = True
            return False
        target = self._handback_target()
        self._releasing = True
        try:
            if target.get("valve_opening") is not None:
                await self._call(
                    "number",
                    "set_value",
                    {"entity_id": self.valve_opening, "value": target["valve_opening"]},
                )
            if self.valve_closing and target.get("valve_closing") is not None:
                await self._call(
                    "number",
                    "set_value",
                    {"entity_id": self.valve_closing, "value": target["valve_closing"]},
                )
            mode = target.get("trv_hvac_mode")
            if mode == "off":
                # It was off before; turn it down instead of switching it off again.
                await self._trv_minimum()
            else:
                trv = self.hass.states.get(self.trv)
                if mode is not None and (trv is None or trv.state != mode):
                    await self._call(
                        "climate", "set_hvac_mode", {"entity_id": self.trv, "hvac_mode": mode}
                    )
                if target.get("trv_temperature") is not None:
                    await self._call(
                        "climate",
                        "set_temperature",
                        {"entity_id": self.trv, "temperature": target["trv_temperature"]},
                    )
        except Exception:
            _LOGGER.exception("%s: letting go of the TRV failed, will retry", self.name)
            self.restore_pending = True
            return False
        finally:
            self._releasing = False
        if not self._landed(target):
            _LOGGER.warning(
                "%s: the TRV doesn't report the hand-back settings yet, will retry", self.name
            )
            self.restore_pending = True
            return False
        self.held_by = None
        if self.learn_only:
            self.trv_own = None  # given back once; from here on they are the user's
        self.restore_pending = False
        self._restore_failures = 0
        self.save_state()
        return True

    async def _retry_restore(self) -> None:
        """Once a minute until the hand-back has landed; warn the user if it takes long."""
        if await self.async_release():
            _LOGGER.info("%s: TRV handed back", self.name)
            await self._sync_control()
            return
        self._restore_failures += 1
        if self._restore_failures == RESTORE_WARN_AFTER:
            own = self.learn_only and self.trv_own
            target = "back on its own settings" if own else "in frost protection"
            self.notify(
                f"Thermomancer can't put the TRV {target}: it is unavailable or doesn't "
                "take the values. It keeps trying every minute. Check the radiator valve.",
                topic="restore",
            )

    async def _release_with_timeout(self, seconds: float = RESTORE_TIMEOUT) -> bool:
        """Let go without waiting for the room's lock, giving up after `seconds`."""
        try:
            return await asyncio.wait_for(self.async_release(), seconds)
        except TimeoutError:
            _LOGGER.error("%s: letting go of the TRV timed out", self.name)
            self._releasing = False
            self.restore_pending = True
            return False

    async def async_watchdog(self, now: datetime) -> None:
        """Let go of the TRV if this room's minute tick has stopped completing.

        Runs on its own timer and never waits for the room's lock, so a tick that hangs
        (or keeps failing) can't leave the valve wherever it was last set.
        """
        if self.owner is None or self._stopping or now - self.last_tick < WATCHDOG_AFTER:
            return
        first = not self.watchdog_tripped
        self.watchdog_tripped = True
        if first:
            minutes = int((now - self.last_tick).total_seconds() // 60)
            _LOGGER.error(
                "%s: no control step completed for %d minutes, letting go of the TRV",
                self.name,
                minutes,
            )
        if not self.learn_only:
            self.control_stopped = "Thermomancer's control loop stopped responding"
        released = await self._release_with_timeout()
        self.save_state()
        if first:
            self.notify(
                f"Thermomancer stopped heating {self.name}: its control loop stopped "
                f"responding. {self._handback_text(released)} Check the log for errors, then "
                "press Heat or Off on the room's thermostat to start again.",
                topic="control",
            )
        self.notify_listeners()

    async def async_shutdown(self) -> None:
        """Home Assistant is stopping: let go of the TRV (frost protection).

        Runs as a shutdown job, before Home Assistant stops any integration, so ZHA
        is still up to carry the writes. Best effort: if the TRV doesn't take it in
        time, Thermomancer lets go at the next start. Heating control takes over
        again after the restart.
        """
        await self._let_go(SHUTDOWN_RESTORE_TIMEOUT, "Home Assistant is shutting down")

    async def async_unload(self) -> None:
        """Thermomancer is unloading (a reload, or it is disabled or deleted): let go.

        Nothing takes the TRV again afterwards: with Thermomancer gone, the
        radiator stays in frost protection.
        """
        await self._let_go(RESTORE_TIMEOUT, "Thermomancer was reloaded or stopped")

    async def _let_go(self, seconds: float, why: str) -> None:
        self._stopping = True
        self._stop_dead_band_test("Thermomancer restarted")
        if self.owner is None:
            return
        released = await self._release_with_timeout(seconds)
        self.save_state()
        if released:
            _LOGGER.info("%s: TRV let go (%s)", self.name, why)
        else:
            _LOGGER.warning("%s: TRV not let go (%s), will retry at start", self.name, why)

    def dismiss(self, topic: str) -> None:
        """Remove this room's notification for a topic, if it is showing."""
        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{self.id}_{topic}")

    def notify(self, message: str, topic: str) -> None:
        """Show a persistent notification; one per room and topic."""
        persistent_notification.async_create(
            self.hass,
            message,
            title=f"Thermomancer: {self.name}",
            notification_id=f"{DOMAIN}_{self.id}_{topic}",
        )
