"""Per-room runtime: read inputs, record observations, run the séance."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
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
    CONF_ECO_TEMPERATURE,
    CONF_HEAT_SOURCES,
    CONF_LEARN_ONLY,
    CONF_RECOVERY_LEAD,
    CONF_RETURN_TEMPERATURE,
    CONF_TEMPERATURE_SENSOR,
    CONF_TRV,
    CONF_VALVE_CLOSING,
    CONF_VALVE_OPENING,
    CONF_WINDOW_DETECTION,
    CONF_WINDOW_SENSORS,
    CONTROL_EVERY_MINUTES,
    DEFAULT_COMFORT_MAX,
    DEFAULT_COMFORT_MIN,
    DEFAULT_COMFORT_TEMPERATURE,
    DEFAULT_ECO_TEMPERATURE,
    DEFAULT_RECOVERY_LEAD,
    DEFAULT_RETURN_TEMPERATURE,
    DOMAIN,
    FROST_PROTECTION,
    HARD_MAX_TEMPERATURE,
    LEARNED_LEAD_FACTOR,
    LEARNED_LEAD_MARGIN,
    LEARNED_LEAD_MAX,
    LEARNED_LEAD_MIN,
    PLANNER_MIN_CONFIDENCE,
    STALE_AFTER,
    TRV_FROST_BACKSTOP,
    TRV_SEANCE_SETPOINT,
)
from .controller import (
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PIController,
    Plan,
    PlanInput,
    SafetyInput,
    Schedule,
    apply_safety,
    plan,
    targets,
)
from .coverage import REGIMES
from .coverage import suggestion as coverage_suggestion
from .health import (
    ISSUE_DRIFT,
    ISSUE_EXTERNAL,
    ISSUE_OFFSET,
    TRV_SETTING_ISSUES,
    HealthInput,
    evaluate,
)
from .model import H1, H3, ModelFit
from .seance import Decision, Phase, SeancePlanner, SeanceSettings
from .shadow import ShadowScorer, forecast
from .store import Sample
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
# After a restart, how long a séance that was running waits for the TRV, the room sensor
# and the first model fit before it gives up on resuming.
RESUME_WAIT = timedelta(minutes=30)
# Give the TRV this long to report a value we wrote before checking for conflicts.
WRITE_SETTLE = timedelta(minutes=3)
# Séance suggestions: only once a room has recorded this long, and at most this often.
SUGGEST_AFTER_HOURS = 24.0
SUGGEST_EVERY = timedelta(days=7)
# TRV settings that fight the frost backstop, by the ZHA entity's translation key.
TRV_SETTING_KEYS = {
    ISSUE_OFFSET: "local_temperature_calibration",
    ISSUE_EXTERNAL: "external_temperature_sensor",
}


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
    # Air conditioner, when the room has one: +1 heating, -1 cooling, 0 idle (None: unknown).
    airco_dir: float | None = None
    airco_power: float | None = None  # W
    airco_hz: float | None = None
    airco_defrost: bool = False
    airco_unavailable: bool = False
    airco_conflict: bool = False  # compressor and mode or power disagree

    @property
    def p_air(self) -> float:
        """Air conditioner kW, + heating, - cooling; 1 stands for "on" without a meter."""
        if not self.airco_dir:
            return 0.0
        return self.airco_dir * (1.0 if self.airco_power is None else self.airco_power / 1000.0)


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
        self.comfort_min = max(
            float(cfg.get(CONF_COMFORT_MIN, DEFAULT_COMFORT_MIN)), FROST_PROTECTION
        )
        self.comfort_max = min(
            float(cfg.get(CONF_COMFORT_MAX, DEFAULT_COMFORT_MAX)), HARD_MAX_TEMPERATURE
        )
        self.return_temperature = float(
            cfg.get(CONF_RETURN_TEMPERATURE, DEFAULT_RETURN_TEMPERATURE)
        )
        self.recovery_lead = timedelta(
            minutes=int(cfg.get(CONF_RECOVERY_LEAD, DEFAULT_RECOVERY_LEAD))
        )
        self.learn_only = bool(cfg.get(CONF_LEARN_ONLY, False))
        self.window_detection = bool(cfg.get(CONF_WINDOW_DETECTION, True))
        self.window_detector = WindowDetector()
        self.presets = {
            PRESET_COMFORT: float(cfg.get(CONF_COMFORT_TEMPERATURE, DEFAULT_COMFORT_TEMPERATURE)),
            PRESET_ECO: float(cfg.get(CONF_ECO_TEMPERATURE, DEFAULT_ECO_TEMPERATURE)),
            PRESET_AWAY: self.comfort_min,
        }
        self.outdoor_sensor = outdoor_sensor
        self._record = record
        self.save_state = save_state

        self.back_by: datetime | None = None
        # A planned séance: it starts by itself at seance_start while seance_planned.
        self.seance_start: datetime | None = None
        self.seance_planned = False
        # True from the moment a séance starts until it ends for any reason but a restart,
        # so a restart (or a reload) in the middle of one picks it up again.
        self.seance_resume = False
        self._resume_since: datetime | None = None
        self.planner: SeancePlanner | None = None
        self.decision: Decision | None = None
        self.snapshot: dict[str, Any] | None = None
        self.readings: Readings | None = None
        self.seance_minutes = 0
        self.model: ModelFit | None = None
        # Learning ignores data from before this unix time (set by reset_model).
        self.learn_since: float = 0.0
        self.shadow = ShadowScorer()
        self.forecast_1h: float | None = None
        self.forecast_3h: float | None = None
        # Control
        # Heat follows the schedule; "off" holds the room at comfort_min. The
        # TRV itself is never switched off (Sonoff TRVZBs misbehave after that).
        self.hvac_on = True
        self.resume_target: float | None = None
        # Set when control stopped itself (an outside change); cleared by the user.
        self.control_stopped: str | None = None
        # A snapshot that still has to be put back (after a restart or a failed restore).
        self.restore_pending = False
        self._restore_failures = 0
        self.schedule = Schedule()
        self.override_target: float | None = None
        self.override_until: datetime | None = None
        self.control_plan: Plan | None = None
        self.controller_kind: str | None = None
        self.safety_rule: str | None = None
        self._pi = PIController()
        self._last_control: datetime | None = None
        self._force_replan = False
        # Séance suggestion from data coverage, and when it was last notified.
        self.seance_suggestion: str | None = None
        self.suggested_at: float | None = None
        # Health
        self.issues: set[str] = set()
        self._trv_missing_since: datetime | None = None
        self._airco_since: dict[str, datetime] = {}
        # Called after a séance ends, so the integration can learn from it.
        self.on_seance_end: Callable[[], None] | None = None
        self._last_written: float | None = None
        self._last_write_at: datetime | None = None
        # The valve Thermomancer wants; differs from _last_written while a write fails.
        self._wanted: float | None = None
        # Minutes in a row a valve write (or takeover) failed, and the last error.
        self.write_failures = 0
        self.write_error: str | None = None
        # The TRV setpoint Thermomancer set at takeover (7 °C or 30 °C).
        self._held_at: float = TRV_SEANCE_SETPOINT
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

    @callback
    def notify_listeners(self) -> None:
        for update in list(self._listeners):
            update()

    # ------------------------------------------------------------------- status

    @property
    def seance_active(self) -> bool:
        """True while Thermomancer owns the valve."""
        return self.planner is not None

    @property
    def owner(self) -> str | None:
        """Who holds the valve: "seance", "control" or nobody."""
        if self.snapshot is None:
            return None
        return self.snapshot.get("owner", "seance")

    @property
    def last_written(self) -> float | None:
        """The valve opening Thermomancer last wrote, if it holds the valve."""
        return self._last_written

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
        if self.planner is not None:
            return "seance_running"
        return None

    # ----------------------------------------------------------------- schedule

    def target_at(self, when: datetime) -> float:
        """Target temperature at a moment: off, a manual override, else the schedule."""
        if not self.hvac_on:
            return self.comfort_min
        if self.override_until is not None and when < self.override_until:
            assert self.override_target is not None
            return self.override_target
        return self.presets[self.schedule.preset_at(when)]

    @property
    def current_target(self) -> float:
        """Target temperature now."""
        return self.target_at(dt_util.now())

    @property
    def current_preset(self) -> str | None:
        """The schedule's preset now, or None during a manual override."""
        now = dt_util.now()
        if not self.hvac_on:
            return None
        if self.override_until is not None and now < self.override_until:
            return None
        return self.schedule.preset_at(now)

    def set_override(self, target: float) -> None:
        """Hold a temperature until the schedule's next change."""
        now = dt_util.now()
        target = min(self.comfort_max, max(self.comfort_min, target))
        self.override_target = target
        self.override_until = self.schedule.next_change(now) or now + timedelta(hours=24)
        self.save_state()
        self.replan_now()
        self.notify_listeners()

    def set_schedule(self, schedule: Schedule) -> None:
        """Replace the weekly schedule and drop any override."""
        self.schedule = schedule
        self.override_target = self.override_until = None
        self.save_state()
        self.replan_now()
        self.notify_listeners()

    def replan_now(self) -> None:
        """Act on a new target right away instead of at the next 5-minute control step."""
        self._force_replan = True
        if self.control_active and not self._busy.locked():
            self.hass.async_create_task(self._control_now(), eager_start=False)

    async def _control_now(self) -> None:
        if self._busy.locked():
            return  # the tick or a mode change is running; the next tick replans
        async with self._busy:
            if self.control_active and self.readings is not None and not self.restore_pending:
                await self._run_control(dt_util.now(), self.readings)
        self.notify_listeners()

    @property
    def phase(self) -> str:
        """Phase for the status sensor."""
        if self.planner is None:
            return "scheduled" if self.seance_planned else "off"
        return str(self.planner.phase)

    # ----------------------------------------------------------------- learning

    @property
    def warmup_minutes(self) -> int | None:
        """Minutes to reach the return temperature from now with the valve fully open."""
        r = self.readings
        if self.model is None or r is None or r.t_room is None or r.t_radiator is None:
            return None
        return self.model.warmup_minutes(
            r.t_room,
            r.t_radiator,
            self.return_temperature,
            r.t_outdoor,
            (r.heat_power or 0.0) / 1000,
        )

    @property
    def learned_recovery_lead(self) -> timedelta | None:
        """Reheat lead from the model, once it has passed its accuracy gate.

        Worst case: the room and radiator have cooled to the bottom of the comfort band.
        """
        if self.model is None or not self.model.gate_passed:
            return None
        t_out = self.readings.t_outdoor if self.readings is not None else None
        minutes = self.model.warmup_minutes(
            self.comfort_min, self.comfort_min, self.return_temperature, t_out
        )
        if minutes is None:
            return None
        padded = math.ceil(minutes * LEARNED_LEAD_FACTOR) + LEARNED_LEAD_MARGIN
        return timedelta(minutes=min(LEARNED_LEAD_MAX, max(LEARNED_LEAD_MIN, padded)))

    @property
    def effective_recovery_lead(self) -> timedelta:
        """The learned lead when there is one, else the configured one."""
        return self.learned_recovery_lead or self.recovery_lead

    @property
    def shadow_passed(self) -> bool:
        """True after a week of shadow scores within the gate."""
        return self.shadow.stats().passed

    def _shadow_minute(self, now: datetime, r: Readings) -> None:
        """Feed the shadow scorer; on each new 5-minute step, refresh the forecast."""
        # The valve is real whenever Thermomancer holds it (séance or heating control).
        known_valve = r.valve if self.owner is not None else None
        closed = self.shadow.add_minute(
            now.timestamp(),
            r.t_room,
            r.t_radiator,
            r.t_outdoor,
            known_valve,
            r.heat_power,
            r.window_open,
            self.model,
            r.p_air,
        )
        if not closed:
            return
        self.save_state()
        fit = self.model
        if fit is None or not fit.usable or r.t_room is None or r.t_radiator is None:
            self.forecast_1h = self.forecast_3h = None
            return
        u = known_valve / 100 if known_valve is not None else self.shadow.heating_effort(fit)
        if u is None:
            self.forecast_1h = self.forecast_3h = None
            return
        p_kw = (r.heat_power or 0.0) / 1000
        args = (fit, r.t_room, r.t_radiator, u, r.t_outdoor, p_kw)
        self.forecast_1h = forecast(*args, H1, r.p_air)
        self.forecast_3h = forecast(*args, H3, r.p_air)

    # ----------------------------------------------------------------- readings

    @property
    def steers_closing(self) -> bool:
        """True when the valve is driven through the closing degree (TRV held at 7 °C)."""
        return self.valve_closing is not None

    def _hold_setpoint(self) -> float:
        """The TRV setpoint while Thermomancer holds the valve."""
        if not self.steers_closing:
            return TRV_SEANCE_SETPOINT
        trv = self.hass.states.get(self.trv)
        low = trv.attributes.get("min_temp") if trv is not None else None
        return (
            max(TRV_FROST_BACKSTOP, float(low))
            if isinstance(low, (int, float))
            else (TRV_FROST_BACKSTOP)
        )

    def valve_position(self) -> float | None:
        """Where the valve is, as far as Thermomancer drives it.

        Holding a TRV with both degrees, that is 100 - closing degree; otherwise the
        opening degree (meaningless while the TRV regulates by itself, and then not
        trusted for learning).
        """
        get = self.hass.states.get
        if self.owner is not None and self.steers_closing:
            closing = _float(get(self.valve_closing))
            return None if closing is None else 100.0 - closing
        return _float(get(self.valve_opening))

    def read(self, now: datetime) -> Readings:
        """Read all inputs from the state machine."""
        get = self.hass.states.get
        room_state = get(self.temperature_sensor)
        t_room = _float(room_state)
        room_stale = (
            t_room is None or room_state is None or now - room_state.last_reported > STALE_AFTER
        )
        trv = get(self.trv)
        t_rad = None
        if trv is not None:
            raw = trv.attributes.get("current_temperature")
            t_rad = float(raw) if isinstance(raw, (int, float)) else None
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
            **airco,
        )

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
        if self.seance_due(now):
            # The séance you planned: start it (that runs this minute's tick too).
            self.seance_planned = False
            self.save_state()
            _LOGGER.info("%s: starting the planned séance", self.name)
            await self.async_start_seance()
            return
        if self.seance_resume and self.planner is None and await self._try_resume(now):
            return
        async with self._busy:
            r = self.read(now)
            if self.window_detection and not r.room_stale:
                detected = self.window_detector.update(now.timestamp(), r.t_room)
                if detected:
                    r = replace(r, window_open=True, window_detected=True)
            self.readings = r
            mode = "observe"
            if self.restore_pending:
                await self._retry_restore()
            elif self.owner is None and self.control_blocked() is None:
                # Control that couldn't start yet (devices offline at startup).
                await self._sync_control()
            if self.restore_pending:
                pass
            elif self.planner is not None:
                await self._run_seance(now, r)
                if self.planner is not None:
                    mode = f"seance_{self.planner.phase}"
                    self.seance_minutes += 1
            elif self.control_active:
                await self._run_control(now, r)
                if self.control_active:
                    mode = f"control_{self.controller_kind or 'pi'}"
            self._shadow_minute(now, r)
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
                )
            )
            self.last_tick = now
            self.watchdog_tripped = False
            self.notify_listeners()

    async def _run_seance(self, now: datetime, r: Readings) -> None:
        assert self.planner is not None
        if r.room_stale or r.t_room is None:
            await self._end_seance("the room temperature sensor stopped reporting", failed=True)
            return
        if (conflict := self._conflict(now, r)) is not None:
            await self._end_seance(conflict, failed=True)
            return
        decision = self.decision = self.planner.decide(now, r.t_room, r.window_open)
        if decision.phase is Phase.FINISHED:
            await self._end_seance("the séance is complete")
            return
        await self._write_valve(decision.valve, now)

    # ------------------------------------------------------------------- health

    def _check_health(self, now: datetime, r: Readings) -> None:
        """Open or close this room's Repairs issues."""
        get = self.hass.states.get
        missing = any(
            (st := get(e)) is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            for e in (self.trv, self.valve_opening)
        )
        if not missing:
            self._trv_missing_since = None
        elif self._trv_missing_since is None:
            self._trv_missing_since = now
        missing_minutes = (
            (now - self._trv_missing_since).total_seconds() / 60 if self._trv_missing_since else 0
        )
        fit = self.model
        recent = self.shadow.stats(since=now.timestamp() - 86400)
        wanted = evaluate(
            HealthInput(
                model_usable=fit is not None and fit.usable,
                validated_rmse_3h=fit.rmse_3h if fit is not None else None,
                recent_rmse_3h=recent.rmse_3h,
                recent_scored_3h=recent.scored_3h,
                room_stale=r.room_stale,
                trv_missing_minutes=missing_minutes,
                write_failures=self.write_failures,
                write_error=self.write_error,
                **self._airco_health(now, r),
                **self._trv_health(),
            ),
            self.issues,
        )
        for key, placeholders in wanted.items():
            drift = key == ISSUE_DRIFT
            fixable = drift or key in TRV_SETTING_ISSUES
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
            if drift and key not in self.issues:
                action = (
                    "In Settings > Repairs you can switch it back to the PI controller "
                    "or reset the model; nothing changes until you do."
                    if self.controller_kind == "planner"
                    else "It keeps learning; in Settings > Repairs you can also reset the model."
                )
                self.notify(
                    f"The model for {self.name} has stopped predicting well: 3-hour errors "
                    f"over the last day are {placeholders['error']} °C. Something changed in "
                    f"the room or the season. {action} A séance helps it relearn faster.",
                    topic="drift",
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
        """One minute of control: safety every minute, a new plan every 5."""
        if (conflict := self._conflict(now, r)) is not None:
            await self.async_stop_control(conflict)
            return
        if (blocked := self.control_blocked()) is not None and blocked != "seance_running":
            await self.async_stop_control(f"heating is no longer allowed ({blocked})")
            return
        safety = SafetyInput(
            t_room=r.t_room,
            room_stale=r.room_stale,
            window_open=r.window_open,
            frost=FROST_PROTECTION,
            hard_max=HARD_MAX_TEMPERATURE,
        )
        due = (
            self._force_replan
            or self._last_control is None
            or now - self._last_control >= timedelta(minutes=CONTROL_EVERY_MINUTES)
        )
        # Between plans, keep going for the last wish (retrying it if its write failed).
        wish = self._wanted if self._wanted is not None else 0.0
        if due and r.t_room is not None and not r.room_stale:
            wish = await self._control_wish(now, r)
            self._last_control = now
            self._force_replan = False
        valve, rule = apply_safety(wish, safety)
        self.safety_rule = rule
        await self._write_valve(valve, now)

    async def _control_wish(self, now: datetime, r: Readings) -> float:
        """Valve the planner (or the PI fallback) wants."""
        assert r.t_room is not None
        fit = self.model
        p_kw = (r.heat_power or 0.0) / 1000
        if (
            fit is not None
            and fit.usable
            and fit.confidence >= PLANNER_MIN_CONFIDENCE
            and self.shadow_passed
            and r.t_radiator is not None
        ):
            inp = PlanInput(
                t_room=r.t_room,
                t_rad=r.t_radiator,
                t_out=r.t_outdoor,
                p_kw=p_kw,
                targets=targets(now, self.target_at),
                previous=self.control_plan.blocks if self.control_plan else (),
            )
            try:
                result = await self.hass.async_add_executor_job(plan, fit, inp)
            except Exception:
                _LOGGER.exception("%s: planning failed, using the PI fallback", self.name)
            else:
                self.control_plan = result
                self.controller_kind = "planner"
                return float(result.valve)
        minutes = (
            (now - self._last_control).total_seconds() / 60
            if self._last_control is not None
            else CONTROL_EVERY_MINUTES
        )
        self.control_plan = None
        self.controller_kind = "pi"
        return self._pi.update(self.target_at(now), r.t_room, p_kw, minutes)

    async def async_set_hvac(self, on: bool) -> None:
        """Heat (follow the schedule) or off (hold comfort_min). Raises ValueError if not allowed.

        Off remembers the target, and Heat brings it back. Either one also restarts
        control that stopped itself after an outside change.
        """
        # In Learn only the mode is only remembered: the room heats once Learn only
        # is switched off.
        async with self._busy:
            if not on and self.hvac_on:
                self.resume_target = self.current_target
            self.hvac_on = on
            self.control_stopped = None
            if on and self.resume_target is not None:
                target, self.resume_target = self.resume_target, None
                self.set_override(target)
            self.save_state()
            await self._sync_control()
            self._force_replan = True
            if self.control_active and self.readings is not None:
                await self._run_control(dt_util.now(), self.readings)
        self.notify_listeners()

    async def _sync_control(self) -> None:
        """Take the valve for control, or give it back, to match what's allowed."""
        want = self.control_blocked() is None
        if want and self.owner is None and not self.restore_pending and self.devices_ready():
            try:
                await self._take_over("control")
            except TakeoverFailed:
                return  # tried again next minute
            self._pi = PIController()
            self._last_control = None
            self.control_plan = None
            _LOGGER.info("%s: heating control started", self.name)
        elif not want and self.control_active:
            await self.async_restore()
            self.control_plan = None
            self.controller_kind = None
            self.safety_rule = None
            _LOGGER.info("%s: heating control handed back", self.name)

    async def async_back_to_pi(self) -> None:
        """The user chose to stop trusting the drifted model for control, from Repairs.

        The shadow scores start over, so the predictive planner only comes back after
        a new week of good predictions, just like the first time. The model keeps
        learning every night meanwhile.
        """
        self.shadow.reset()
        self.control_plan = None
        self.forecast_1h = self.forecast_3h = None
        self._clear_drift()
        self.dismiss("drift")
        self.save_state()
        self.replan_now()
        self.notify_listeners()
        _LOGGER.info("%s: back to the PI controller after model drift", self.name)

    def _clear_drift(self) -> None:
        if ISSUE_DRIFT in self.issues:
            ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_DRIFT}_{self.id}")
            self.issues.discard(ISSUE_DRIFT)

    async def async_reset_model(self, now: datetime) -> None:
        """Forget the model and its shadow scores; learn only from data recorded from now on.

        For when the room changed for good: a new radiator, insulation, a different
        use of the room. The recordings stay in the database, they just aren't used.
        """
        self.learn_since = now.timestamp()
        self.model = None
        self.shadow.reset()
        self.forecast_1h = self.forecast_3h = None
        self._clear_drift()
        self.dismiss("drift")
        # Control keeps going: the PI controller doesn't need the model.
        self.control_plan = None
        self.save_state()
        self.notify_listeners()
        _LOGGER.info("%s: model reset, learning from %s on", self.name, now.isoformat())

    async def async_stop_control(self, reason: str) -> None:
        """Stop heating the room because something went wrong; the user must start it again."""
        self.control_stopped = reason
        await self._sync_control()
        self.save_state()
        self.notify(
            f"Thermomancer stopped heating {self.name}: {reason}. "
            "The TRV is back to how it was before. "
            "Press Heat or Off on the room's thermostat to start it again.",
            topic="control",
        )

    async def async_resume_after_start(self) -> None:
        """At startup, pick heating control up again."""
        async with self._busy:
            if self.control_blocked() is None:
                await self._sync_control()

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

    def can_start(self, now: datetime, start: datetime | None = None) -> str | None:
        """Return why a séance can't start (at `start`, default now), or None if it can."""
        if self.back_by is None:
            return "set 'Séance back by' first"
        begin = max(now, start) if start is not None else now
        lead = self.effective_recovery_lead
        if self.back_by - lead < begin + timedelta(minutes=30):
            hours = lead.total_seconds() / 3600
            return (
                f"'back by' is too soon: it must leave at least 30 minutes of experiments "
                f"plus {hours:g} hours to reheat"
            )
        return None

    def seance_due(self, now: datetime) -> bool:
        """True when a planned séance should start now."""
        return (
            self.seance_planned
            and self.planner is None
            and self.seance_start is not None
            and now >= self.seance_start
        )

    async def async_plan_seance(
        self, start: datetime | None = None, back_by: datetime | None = None
    ) -> str | None:
        """Start a séance at `start` (now if it's unset or past), back by `back_by`.

        Returns why it can't be planned, or None. A start in the future arms the
        séance: it starts by itself then, even after a restart.
        """
        if self.planner is not None:
            return "a séance is already running"
        if back_by is not None:
            self.back_by = dt_util.as_local(back_by)
        if start is not None:
            self.seance_start = dt_util.as_local(start)
        now = dt_util.now()
        if self.seance_start is None or self.seance_start <= now:
            self.seance_planned = False
            if (problem := self.can_start(now)) is not None:
                self.notify_listeners()
                return problem
            await self.async_start_seance()
            return None
        if self.back_by is not None and self.back_by <= self.seance_start:
            return "'back by' must be after the start"
        if (problem := self.can_start(now, self.seance_start)) is not None:
            return problem
        self.seance_planned = True
        self.save_state()
        _LOGGER.info(
            "%s: séance planned from %s, back by %s",
            self.name,
            self.seance_start.isoformat(),
            self.back_by.isoformat() if self.back_by else None,
        )
        self.notify_listeners()
        return None

    def cancel_planned_seance(self) -> bool:
        """Forget a planned séance that hasn't started. Returns whether there was one."""
        if not self.seance_planned:
            return False
        self.seance_planned = False
        self.save_state()
        _LOGGER.info("%s: planned séance cancelled", self.name)
        self.notify_listeners()
        return True

    def _shortfall(self) -> dict[str, float]:
        """Hours missing per kind of data, for the séance to aim at."""
        coverage = self.model.coverage if self.model is not None else {}
        return {r.key: max(0.0, r.needed_hours - coverage.get(r.key, 0.0)) for r in REGIMES}

    async def async_start_seance(self, *, resume: bool = False) -> bool:
        """Take over the valve and start experimenting. Returns whether it started.

        A resume after a restart is quiet when it can't start yet: it is tried again
        the next minute.
        """
        now = dt_util.now()
        if self.planner is not None:
            return False
        if (problem := self.can_start(now)) is not None:
            if not resume:
                self.notify(f"Séance not started: {problem}.")
            self.notify_listeners()
            return False
        assert self.back_by is not None
        if self.control_active:
            # The séance takes precedence; heating control resumes when it ends.
            await self.async_restore()
            self.control_plan = None
        if self.snapshot is not None or not self.devices_ready():
            if not resume:
                self.notify(
                    "Séance not started: the TRV isn't available, or hasn't been handed back "
                    "from earlier yet. Try again in a few minutes."
                )
            self.notify_listeners()
            return False
        try:
            await self._take_over("seance")
        except TakeoverFailed as err:
            if not resume:
                self.notify(f"Séance not started: the TRV didn't accept the settings ({err}).")
            await self._sync_control()
            self.notify_listeners()
            return False
        self.planner = SeancePlanner(
            SeanceSettings(
                back_by=self.back_by,
                return_temperature=self.return_temperature,
                comfort_min=self.comfort_min,
                comfort_max=self.comfort_max,
                recovery_lead=self.effective_recovery_lead,
                shortfall=self._shortfall(),
            ),
            started=now,
        )
        self._last_written = None
        self.seance_resume = True
        self.save_state()
        _LOGGER.info("%s: séance started, back by %s", self.name, self.back_by)
        self.notify_listeners()
        await self.async_tick(now)
        return True

    async def _try_resume(self, now: datetime) -> bool:
        """After a restart: carry on with the séance that was running.

        Waits (quietly) until the TRV is back, the room sensor reports and the first model
        fit has run, so the new séance aims at what is really still missing. Gives up, and
        says so, when back-by is too close or the wait runs out. Returns True once the
        séance is running again.
        """
        if self.restore_pending or self.owner == "seance":
            return False  # the TRV hasn't been handed back yet
        if self._resume_since is None:
            self._resume_since = now
        problem = None
        if self.back_by is None or self.back_by <= now:
            problem = "its 'back by' time has passed"
        elif (why := self.can_start(now)) is not None:
            problem = why
        elif now - self._resume_since > RESUME_WAIT:
            problem = "the TRV or the room sensor didn't come back in time"
        if problem is not None:
            self.seance_resume = False
            self._resume_since = None
            self.save_state()
            _LOGGER.info("%s: séance not resumed: %s", self.name, problem)
            self.notify(
                f"Séance not resumed after the restart: {problem}. Start a new one when you like."
            )
            self.notify_listeners()
            return False
        if not self.devices_ready() or self.model is None or self.read(now).room_stale:
            return False
        if not await self.async_start_seance(resume=True):
            return False
        self._resume_since = None
        _LOGGER.info("%s: séance resumed after a restart", self.name)
        self.notify(
            "Séance resumed after the restart. It aims at the data still missing and the "
            f"room is back by {self.back_by:%H:%M}."
        )
        return True

    async def _take_over(self, owner: str) -> None:
        """Snapshot the TRV (persisted first), then set it up for Thermomancer's valve.

        A TRV with both degrees goes to the 7 °C frost backstop with the opening degree
        at 100; the closing degree then sets the valve. One with only an opening degree
        goes to 30 °C, so it always wants to heat and the opening degree sets the valve.
        """
        if self.snapshot is not None:
            raise RuntimeError("the TRV hasn't been handed back yet")
        get = self.hass.states.get
        trv = get(self.trv)
        self.snapshot = {
            "owner": owner,
            "trv_hvac_mode": trv.state if trv else None,
            "trv_temperature": trv.attributes.get("temperature") if trv else None,
            "valve_opening": _float(get(self.valve_opening)),
            "valve_closing": _float(get(self.valve_closing)) if self.valve_closing else None,
        }
        self.save_state()  # persist before touching anything
        self._last_written = None
        self._wanted = None
        try:
            await self._call(
                "climate", "set_hvac_mode", {"entity_id": self.trv, "hvac_mode": "heat"}
            )
            self._held_at = self._hold_setpoint()
            await self._call(
                "climate",
                "set_temperature",
                {"entity_id": self.trv, "temperature": self._held_at},
            )
            if self.steers_closing:
                await self._call(
                    "number", "set_value", {"entity_id": self.valve_opening, "value": 100.0}
                )
        except HomeAssistantError as err:
            # Half taken over is worse than not at all: put back what did change.
            self._write_failed(err, "taking over the TRV")
            await self.async_restore()
            raise TakeoverFailed(str(err)) from err
        self._write_ok()

    async def async_stop_seance(self, reason: str = "you stopped it", resume: bool = False) -> None:
        """Stop on request. With `resume` the séance carries on when Thermomancer starts again."""
        async with self._busy:
            await self._end_seance(reason, resume=resume)
        self.notify_listeners()

    async def _end_seance(self, reason: str, failed: bool = False, resume: bool = False) -> None:
        self.planner = None
        self.decision = None
        self.seance_resume = resume
        self.save_state()
        restored = await self.async_restore()
        verb = "paused" if resume else "stopped" if failed else "ended"
        back = (
            "The TRV is back to how it was before the séance."
            if restored
            else "The TRV isn't responding yet; Thermomancer keeps trying to put it back."
        )
        again = " It resumes by itself when Thermomancer starts again." if resume else ""
        self.notify(f"Séance {verb}: {reason}. {back}{again}")
        if self.on_seance_end is not None:
            self.on_seance_end()
        # Hand the room back to heating control.
        await self._sync_control()

    def devices_ready(self) -> bool:
        """True when the TRV and its valve entities are online, so writes can land."""
        for entity_id in (self.trv, self.valve_opening, self.valve_closing):
            if entity_id is None:
                continue
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                return False
        return True

    def _restored(self, snap: dict[str, Any]) -> bool:
        """Check that the TRV really is as the snapshot says."""
        get = self.hass.states.get
        for entity_id, key in (
            (self.valve_opening, "valve_opening"),
            (self.valve_closing, "valve_closing"),
        ):
            want = snap.get(key)
            if entity_id is None or want is None:
                continue
            have = _float(get(entity_id))
            if have is None or abs(have - want) > VALVE_TOLERANCE:
                return False
        trv = get(self.trv)
        if trv is None or trv.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "off"):
            return False
        if snap.get("trv_hvac_mode") != "off" and snap.get("trv_temperature") is not None:
            have = trv.attributes.get("temperature")
            if not isinstance(have, (int, float)) or abs(have - snap["trv_temperature"]) > 0.05:
                return False
        return True

    async def async_restore(self) -> bool:
        """Put the TRV back as it was. Returns False (and keeps the snapshot) if it didn't land.

        A snapshot is only dropped once the TRV and valve report the old values, so a
        restore attempted while ZHA is still starting up is retried, not lost.
        """
        snap = self.snapshot
        self._last_written = None
        self._wanted = None
        if snap is None:
            self.restore_pending = False
            return True
        if not self.devices_ready():
            self.restore_pending = True
            return False
        try:
            if snap.get("valve_opening") is not None:
                await self._call(
                    "number",
                    "set_value",
                    {"entity_id": self.valve_opening, "value": snap["valve_opening"]},
                )
            if self.valve_closing and snap.get("valve_closing") is not None:
                await self._call(
                    "number",
                    "set_value",
                    {"entity_id": self.valve_closing, "value": snap["valve_closing"]},
                )
            if snap.get("trv_hvac_mode") == "off":
                # It was off before; turn it down instead of switching it off again.
                await self._trv_minimum()
            elif snap.get("trv_temperature") is not None:
                await self._call(
                    "climate",
                    "set_temperature",
                    {"entity_id": self.trv, "temperature": snap["trv_temperature"]},
                )
        except Exception:
            _LOGGER.exception("%s: restoring the TRV failed, will retry", self.name)
            self.restore_pending = True
            return False
        if not self._restored(snap):
            _LOGGER.warning(
                "%s: the TRV doesn't report the restored values yet, will retry", self.name
            )
            self.restore_pending = True
            return False
        self.snapshot = None
        self.restore_pending = False
        self._restore_failures = 0
        self.save_state()
        return True

    async def _retry_restore(self) -> None:
        """Once a minute until the TRV is back as it was; warn the user if it takes long."""
        if await self.async_restore():
            _LOGGER.info("%s: TRV handed back", self.name)
            await self._sync_control()
            return
        self._restore_failures += 1
        if self._restore_failures == RESTORE_WARN_AFTER:
            self.notify(
                "Thermomancer can't put the TRV back as it was: it is unavailable or doesn't "
                "take the values. It keeps trying every minute. Check the radiator valve.",
                topic="restore",
            )

    async def _restore_with_timeout(self, seconds: float = RESTORE_TIMEOUT) -> bool:
        """Restore without waiting for the room's lock, giving up after `seconds`."""
        try:
            return await asyncio.wait_for(self.async_restore(), seconds)
        except TimeoutError:
            _LOGGER.error("%s: putting the TRV back timed out", self.name)
            self.restore_pending = True
            return False

    async def async_watchdog(self, now: datetime) -> None:
        """Hand the TRV back if this room's minute tick has stopped completing.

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
                "%s: no control step completed for %d minutes, handing the TRV back",
                self.name,
                minutes,
            )
        if self.planner is not None:
            self.planner = None
            self.decision = None
        self.seance_resume = False  # a hung loop isn't resumed on its own
        self.control_stopped = "Thermomancer's control loop stopped responding"
        restored = await self._restore_with_timeout()
        self.save_state()
        if first:
            back = (
                "The TRV is back to how it was before."
                if restored
                else "The TRV isn't responding; Thermomancer keeps trying to put it back."
            )
            self.notify(
                f"Thermomancer stopped heating {self.name}: its control loop stopped "
                f"responding. {back} Check the log for errors, then press Heat or Off on "
                "the room's thermostat to start again.",
                topic="control",
            )
        self.notify_listeners()

    async def async_shutdown(self) -> None:
        """Home Assistant is stopping: put the TRV back so it isn't left at 30 °C.

        Runs as a shutdown job, before Home Assistant stops any integration, so ZHA
        is still up to carry the writes. Best effort: if the TRV doesn't take it in
        time, the snapshot stays and the restore happens at the next start. Heating
        control takes over again after the restart, and a running séance resumes.
        """
        self._stopping = True
        if self.owner is None:
            return
        seance = self.planner is not None
        self.planner = None
        self.decision = None
        restored = await self._restore_with_timeout(SHUTDOWN_RESTORE_TIMEOUT)
        if seance:
            self.notify(
                "Séance paused: Home Assistant is shutting down. "
                + (
                    "The TRV is back to how it was before the séance."
                    if restored
                    else "Thermomancer puts the TRV back when Home Assistant starts again."
                )
                + " The séance resumes by itself after the restart."
            )
        if restored:
            _LOGGER.info("%s: TRV handed back at shutdown", self.name)
        else:
            _LOGGER.warning(
                "%s: TRV not handed back at shutdown (see above), will retry at start",
                self.name,
            )

    def review_coverage(self, now: datetime) -> None:
        """After learning: work out the séance suggestion, and notify about it weekly.

        The suggestion is always shown in the panel; the notification comes at most
        once every SUGGEST_EVERY, not during a séance, and only after the room has
        recorded SUGGEST_AFTER_HOURS (a brand-new room is missing everything).
        """
        fit = self.model
        text = None
        if fit is not None and fit.total_hours >= SUGGEST_AFTER_HOURS:
            text = coverage_suggestion(self.name, fit.coverage)
        self.seance_suggestion = text
        if text is None:
            self.dismiss("suggest")
        elif not self.seance_active and (
            self.suggested_at is None
            or now.timestamp() - self.suggested_at >= SUGGEST_EVERY.total_seconds()
        ):
            self.notify(text, topic="suggest")
            self.suggested_at = now.timestamp()
            self.save_state()
        self.notify_listeners()

    def dismiss(self, topic: str) -> None:
        """Remove this room's notification for a topic, if it is showing."""
        suffix = "" if topic == "seance" else f"_{topic}"
        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{self.id}{suffix}")

    def notify(self, message: str, topic: str = "seance") -> None:
        """Show a persistent notification; one per room and topic."""
        suffix = "" if topic == "seance" else f"_{topic}"
        persistent_notification.async_create(
            self.hass,
            message,
            title=f"Thermomancer: {self.name}",
            notification_id=f"{DOMAIN}_{self.id}{suffix}",
        )
