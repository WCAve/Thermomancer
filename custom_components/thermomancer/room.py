"""Per-room runtime: read inputs, record observations, run the séance."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COMFORT_MAX,
    CONF_COMFORT_MIN,
    CONF_HEAT_SOURCES,
    CONF_RECOVERY_LEAD,
    CONF_RETURN_TEMPERATURE,
    CONF_TEMPERATURE_SENSOR,
    CONF_TRV,
    CONF_VALVE_CLOSING,
    CONF_VALVE_OPENING,
    CONF_WINDOW_SENSORS,
    DEFAULT_COMFORT_MAX,
    DEFAULT_COMFORT_MIN,
    DEFAULT_RECOVERY_LEAD,
    DEFAULT_RETURN_TEMPERATURE,
    DOMAIN,
    FROST_PROTECTION,
    HARD_MAX_TEMPERATURE,
    LEARNED_LEAD_FACTOR,
    LEARNED_LEAD_MARGIN,
    LEARNED_LEAD_MAX,
    LEARNED_LEAD_MIN,
    STALE_AFTER,
    TRV_SEANCE_SETPOINT,
)
from .model import H1, H3, ModelFit
from .seance import Decision, Phase, SeancePlanner, SeanceSettings
from .shadow import ShadowScorer, forecast
from .store import Sample

_LOGGER = logging.getLogger(__name__)

# Valve readings within this many percent of what we wrote count as "ours".
VALVE_TOLERANCE = 2.0
# Give the TRV this long to report a value we wrote before checking for conflicts.
WRITE_SETTLE = timedelta(minutes=3)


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
        self.outdoor_sensor = outdoor_sensor
        self._record = record
        self.save_state = save_state

        self.back_by: datetime | None = None
        self.planner: SeancePlanner | None = None
        self.decision: Decision | None = None
        self.snapshot: dict[str, Any] | None = None
        self.readings: Readings | None = None
        self.seance_minutes = 0
        self.model: ModelFit | None = None
        self.shadow = ShadowScorer()
        self.forecast_1h: float | None = None
        self.forecast_3h: float | None = None
        # Called after a séance ends, so the integration can learn from it.
        self.on_seance_end: Callable[[], None] | None = None
        self._last_written: float | None = None
        self._last_write_at: datetime | None = None
        self._listeners: list[Callable[[], None]] = []
        self._busy = asyncio.Lock()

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
    def phase(self) -> str:
        """Phase for the status sensor."""
        if self.planner is None:
            return "off"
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
        known_valve = r.valve if self.planner is not None else None
        closed = self.shadow.add_minute(
            now.timestamp(),
            r.t_room,
            r.t_radiator,
            r.t_outdoor,
            known_valve,
            r.heat_power,
            r.window_open,
            self.model,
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
        self.forecast_1h = forecast(*args, H1)
        self.forecast_3h = forecast(*args, H3)

    # ----------------------------------------------------------------- readings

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
        return Readings(
            t_room=t_room,
            t_radiator=t_rad,
            t_outdoor=_float(get(self.outdoor_sensor)) if self.outdoor_sensor else None,
            valve=_float(get(self.valve_opening)),
            heat_power=sum(powers) if powers else None,
            window_open=any(
                (s := get(e)) is not None and s.state == STATE_ON for e in self.window_sensors
            ),
            room_stale=room_stale,
        )

    # --------------------------------------------------------------------- tick

    async def async_tick(self, now: datetime) -> None:
        """Called every minute."""
        if self._busy.locked():
            return
        async with self._busy:
            r = self.readings = self.read(now)
            mode = "observe"
            if self.planner is not None:
                await self._run_seance(now, r)
                if self.planner is not None:
                    mode = f"seance_{self.planner.phase}"
                    self.seance_minutes += 1
            self._shadow_minute(now, r)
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
                )
            )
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

    def _conflict(self, now: datetime, r: Readings) -> str | None:
        trv = self.hass.states.get(self.trv)
        if trv is not None and trv.state == "off":
            return f"{self.trv} was switched off"
        if (
            self._last_written is not None
            and self._last_write_at is not None
            and now - self._last_write_at > WRITE_SETTLE
            and r.valve is not None
            and abs(r.valve - self._last_written) > VALVE_TOLERANCE
        ):
            return (
                f"something else changed the valve to {r.valve:.0f}% "
                f"(Thermomancer set {self._last_written:.0f}%)"
            )
        return None

    # ------------------------------------------------------------------ actions

    async def _call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        await self.hass.services.async_call(domain, service, data, blocking=True)

    async def _write_valve(self, value: float, now: datetime) -> None:
        value = float(max(0, min(100, round(value))))
        if self._last_written == value:
            return
        await self._call("number", "set_value", {"entity_id": self.valve_opening, "value": value})
        if self.valve_closing:
            await self._call(
                "number", "set_value", {"entity_id": self.valve_closing, "value": 100 - value}
            )
        self._last_written = value
        self._last_write_at = now

    def can_start(self, now: datetime) -> str | None:
        """Return why a séance can't start, or None if it can."""
        if self.back_by is None:
            return "set 'Séance back by' first"
        lead = self.effective_recovery_lead
        if self.back_by - lead < now + timedelta(minutes=30):
            hours = lead.total_seconds() / 3600
            return (
                f"'back by' is too soon: it must leave at least 30 minutes of experiments "
                f"plus {hours:g} hours to reheat"
            )
        return None

    async def async_start_seance(self) -> None:
        """Take over the valve and start experimenting."""
        now = dt_util.now()
        if self.planner is not None:
            return
        if (problem := self.can_start(now)) is not None:
            self.notify(f"Séance not started: {problem}.")
            self.notify_listeners()
            return
        assert self.back_by is not None
        get = self.hass.states.get
        trv = get(self.trv)
        self.snapshot = {
            "trv_hvac_mode": trv.state if trv else None,
            "trv_temperature": trv.attributes.get("temperature") if trv else None,
            "valve_opening": _float(get(self.valve_opening)),
            "valve_closing": _float(get(self.valve_closing)) if self.valve_closing else None,
        }
        self.save_state()  # persist before touching anything
        await self._call("climate", "set_hvac_mode", {"entity_id": self.trv, "hvac_mode": "heat"})
        await self._call(
            "climate",
            "set_temperature",
            {"entity_id": self.trv, "temperature": TRV_SEANCE_SETPOINT},
        )
        self.planner = SeancePlanner(
            SeanceSettings(
                back_by=self.back_by,
                return_temperature=self.return_temperature,
                comfort_min=self.comfort_min,
                comfort_max=self.comfort_max,
                recovery_lead=self.effective_recovery_lead,
            ),
            started=now,
        )
        self._last_written = None
        self.save_state()
        _LOGGER.info("%s: séance started, back by %s", self.name, self.back_by)
        self.notify_listeners()
        await self.async_tick(now)

    async def async_stop_seance(self, reason: str = "you stopped it") -> None:
        """Stop on request."""
        async with self._busy:
            await self._end_seance(reason)
        self.notify_listeners()

    async def _end_seance(self, reason: str, failed: bool = False) -> None:
        self.planner = None
        self.decision = None
        await self.async_restore()
        verb = "stopped" if failed else "ended"
        self.notify(f"Séance {verb}: {reason}. The TRV is back to how it was before the séance.")
        if self.on_seance_end is not None:
            self.on_seance_end()

    async def async_restore(self) -> None:
        """Put the TRV back as it was."""
        snap = self.snapshot
        self._last_written = None
        if snap is None:
            return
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
            if snap.get("trv_temperature") is not None:
                await self._call(
                    "climate",
                    "set_temperature",
                    {"entity_id": self.trv, "temperature": snap["trv_temperature"]},
                )
            if snap.get("trv_hvac_mode") in ("heat", "off"):
                await self._call(
                    "climate",
                    "set_hvac_mode",
                    {"entity_id": self.trv, "hvac_mode": snap["trv_hvac_mode"]},
                )
        except Exception:
            _LOGGER.exception("%s: restoring after the séance failed", self.name)
            self.notify(
                "Restoring the TRV after the séance failed. Check the radiator valve "
                "and your thermostat by hand."
            )
            return
        self.snapshot = None
        self.save_state()

    def notify(self, message: str, topic: str = "seance") -> None:
        """Show a persistent notification; one per room and topic."""
        suffix = "" if topic == "seance" else f"_{topic}"
        persistent_notification.async_create(
            self.hass,
            message,
            title=f"Thermomancer: {self.name}",
            notification_id=f"{DOMAIN}_{self.id}{suffix}",
        )
