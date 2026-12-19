"""Websocket commands for the card and the panel."""

from __future__ import annotations

import os
import time
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DB_FILENAME, DOMAIN, STORAGE_DIR
from .controller import targets
from .coverage import REGIMES
from .history import aggregate, airco_runs, bucket_seconds, flag_runs, gaps, segments, to_csv
from .model import confidence_parts
from .room import Room

ENTITY_KEYS = {
    "climate": ("climate", "thermostat"),
    "seance": ("switch", "seance"),
    "back_by": ("datetime", "back_by"),
    "seance_start": ("datetime", "seance_start"),
    "learn": ("button", "learn"),
    "phase": ("sensor", "seance_phase"),
    "confidence": ("sensor", "model_confidence"),
    "warmup": ("sensor", "warmup_time"),
    "forecast_1h": ("sensor", "forecast_1h"),
    "forecast_3h": ("sensor", "forecast_3h"),
    "shadow_error": ("sensor", "shadow_error"),
}
MAX_HOURS = 24 * 60
MAX_EXPORT_HOURS = 24 * 31


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the commands once per Home Assistant run."""
    websocket_api.async_register_command(hass, ws_rooms)
    websocket_api.async_register_command(hass, ws_history)
    websocket_api.async_register_command(hass, ws_export)


def _data(hass: HomeAssistant):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


def _round(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


def _friendly(hass: HomeAssistant, entity_id: str) -> str:
    """The entity's name as the user sees it."""
    state = hass.states.get(entity_id)
    if state is not None and (name := state.attributes.get("friendly_name")):
        return str(name)
    return entity_id


def room_summary(hass: HomeAssistant, room: Room) -> dict[str, Any]:
    """Everything the dashboard shows about a room, from memory (no database)."""
    reg = er.async_get(hass)
    entities = {
        name: reg.async_get_entity_id(domain, DOMAIN, f"{room.id}_{key}")
        for name, (domain, key) in ENTITY_KEYS.items()
    }
    r = room.readings
    fit = room.model
    lead = room.learned_recovery_lead
    week = room.shadow.stats()
    day = room.shadow.stats(since=time.time() - 86400)
    planner = room.planner
    decision = room.decision
    plan = room.control_plan
    next_change = room.next_change(dt_util.now())
    return {
        "id": room.id,
        "name": room.name,
        "entities": entities,
        "readings": None
        if r is None
        else {
            "room": r.t_room,
            "radiator": r.t_radiator,
            "outdoor": r.t_outdoor,
            "valve": r.valve,
            "power": r.heat_power,
            "window_open": r.window_open,
            "window_detected": r.window_detected,
            "room_stale": r.room_stale,
            "sensors": [
                {
                    "entity_id": entity,
                    "name": _friendly(hass, entity),
                    "value": r.sensors.get(entity),
                    "weight": round(room.sensor_weights.get(entity, 0.0) * 100, 1),
                }
                for entity in room.temperature_sensors
            ],
            "door_open": r.door_open,
            "shower": r.shower,
            "humidity": r.humidity,
            "supply": r.t_supply,
            "airco": None
            if room.airco is None
            else {
                "direction": r.airco_dir,
                "power": r.airco_power,
                "hz": r.airco_hz,
                "defrost": r.airco_defrost,
                "unavailable": r.airco_unavailable,
            },
        },
        "limits": {
            "comfort_min": room.comfort_min,
            "comfort_max": room.comfort_max,
            "return_temperature": room.return_temperature,
        },
        "seance": {
            "phase": room.phase,
            "back_by": room.back_by.isoformat() if room.back_by else None,
            "recovery_starts": planner.recovery_start.isoformat() if planner else None,
            "extended": planner.extended if planner else False,
            "valve": decision.valve if decision else None,
            "reason": str(decision.reason) if decision else None,
            "minutes": room.seance_minutes,
            "start": room.seance_start.isoformat() if room.seance_start else None,
            "planned": room.seance_planned,
            "test": str(planner.test) if planner else None,
            "still_missing": planner.remaining if planner else None,
            "recovery_lead_minutes": int(room.effective_recovery_lead.total_seconds() // 60),
        },
        "control": {
            "hvac_on": room.hvac_on,
            "active": room.control_active,
            "learn_only": room.learn_only,
            "blocked": room.control_blocked(),
            "controller": room.controller_kind,
            "valve": room.last_written,
            "safety_rule": room.safety_rule,
            "model_correction": _round(room.model_correction),
            "target": room.current_target,
            "preset": room.current_preset,
            "presets": room.presets,
            "override_until": room.override_until.isoformat() if room.override_until else None,
            "next_change": next_change.isoformat() if next_change else None,
            "use_schedule": room.use_schedule,
            "use_model": room.use_model,
            "why": _why(room),
            "dead_band": room.dead_band,
            "dead_band_measured": bool(room.opening_found),
            "opening_tested": room.valve_measured_at is not None,
            "cool_tau_h": room.cool_tau_h,
            "warmup_rate": room.warmup_rate,
            "warmup_delay_min": room.warmup_delay_min,
            "curve_n": round(room.curve_n, 2),
            "schedule": [e.as_dict() for e in room.schedule.entries] if room.use_schedule else [],
            "plan": None
            if plan is None
            else {
                "valve": [round(100 * b) for b in plan.blocks],
                "temperature": [round(t, 2) for t in plan.temperatures],
                "target": targets(dt_util.now(), room.target_at),
            },
        },
        "model": None
        if fit is None
        else {
            **fit.as_dict(),
            "usable": fit.usable,
            "gate_passed": fit.gate_passed,
            "learning_hours": fit.learning_hours,
            "heat_loss_w_per_k": _round(fit.heat_loss_w_per_k, 1),
            "outdoor_time_constant_h": _round(fit.outdoor_time_constant_h),
            "radiator_time_constant_h": _round(fit.radiator_time_constant_h),
            "confidence_parts": confidence_parts(fit),
            "learned_reheat_minutes": int(lead.total_seconds() // 60) if lead else None,
            "warmup_minutes": room.warmup_minutes,
            "coverage_regimes": [
                {
                    "key": r.key,
                    "label": r.label,
                    "hours": fit.coverage.get(r.key, 0.0),
                    "needed": r.needed_hours,
                }
                for r in REGIMES
            ],
        },
        "seance_suggestion": room.seance_suggestion,
        "shadow": {
            "week": vars(week) | {"passed": week.passed},
            "day": vars(day),
            "forecast_1h": _round(room.forecast_1h),
            "forecast_3h": _round(room.forecast_3h),
        },
        "issues": sorted(room.issues),
        "learn_since": room.learn_since or None,
    }


# Every open card and panel asks for the rooms every minute; the sample counts only
# need to be about right, so the database is counted at most this often.
COUNT_EVERY = 600
_COUNTS = f"{DOMAIN}_sample_counts"


async def _counts(hass: HomeAssistant, data) -> dict[str, int]:
    cached = hass.data.get(_COUNTS)
    if cached is not None and time.monotonic() - cached[0] < COUNT_EVERY:
        return cached[1]
    counts: dict[str, int] = {}
    if data.store is not None:
        for room in data.rooms.values():
            counts[room.id] = await hass.async_add_executor_job(data.store.count, room.id)
    hass.data[_COUNTS] = (time.monotonic(), counts)
    return counts


def _why(room: Room) -> dict[str, Any]:
    """Why the valve is where it is (see Room.why); who holds the TRV decides."""
    if room.owner is None:
        if room.learn_only:
            return {"by": "trv"}
        if room.control_stopped:
            return {"by": "stopped", "reason": room.control_stopped}
        return {"by": "released"}
    return room.why or {"by": "starting"}


@websocket_api.websocket_command({vol.Required("type"): "thermomancer/rooms"})
@websocket_api.async_response
async def ws_rooms(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """All rooms with their current state, plus database facts."""
    data = _data(hass)
    if data is None:
        connection.send_result(msg["id"], {"rooms": [], "database": None})
        return
    rooms = [room_summary(hass, room) for room in data.rooms.values()]
    counts = await _counts(hass, data)
    path = hass.config.path(STORAGE_DIR, DB_FILENAME)
    size = await hass.async_add_executor_job(
        lambda: os.path.getsize(path) if os.path.exists(path) else 0
    )
    for summary in rooms:
        summary["samples"] = counts.get(summary["id"], 0)
    connection.send_result(msg["id"], {"rooms": rooms, "database": {"path": path, "bytes": size}})


def _room(hass: HomeAssistant, connection, msg: dict[str, Any]) -> tuple[Any, Room] | None:
    data = _data(hass)
    room = data.rooms.get(msg["room_id"]) if data else None
    if room is None or data.store is None:
        connection.send_error(msg["id"], "not_found", "No such room")
        return None
    return data, room


@websocket_api.websocket_command(
    {
        vol.Required("type"): "thermomancer/history",
        vol.Required("room_id"): str,
        vol.Optional("hours", default=24): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=MAX_HOURS)
        ),
    }
)
@websocket_api.async_response
async def ws_history(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Bucketed telemetry, séance and control segments, and gaps for one room."""
    found = _room(hass, connection, msg)
    if found is None:
        return
    data, room = found
    end = time.time()
    start = end - msg["hours"] * 3600
    bucket = bucket_seconds(msg["hours"])
    shadow_points = room.shadow.points(start)

    def work() -> dict[str, Any]:
        rows = data.store.fetch(room.id, start)
        return {
            "bucket": bucket,
            "start": start,
            "end": end,
            "series": aggregate(rows, bucket),
            "segments": segments(rows),
            "airco": airco_runs(rows),
            "doors": flag_runs(rows, "door_open", "door"),
            "showers": flag_runs(rows, "shower", "shower"),
            "gaps": gaps(rows, start, end),
            "shadow": [
                {"t": ts, "hours": h // 12, "predicted": p, "actual": a}
                for ts, h, p, a, _ in shadow_points
            ],
        }

    connection.send_result(msg["id"], await hass.async_add_executor_job(work))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "thermomancer/export",
        vol.Required("room_id"): str,
        vol.Required("start"): vol.Coerce(float),
        vol.Required("end"): vol.Coerce(float),
        vol.Optional("format", default="csv"): vol.In(["csv", "json"]),
    }
)
@websocket_api.async_response
async def ws_export(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Raw minutes for a time range (at most 31 days) as CSV or JSON."""
    found = _room(hass, connection, msg)
    if found is None:
        return
    data, room = found
    start, end = msg["start"], msg["end"]
    if end <= start or end - start > MAX_EXPORT_HOURS * 3600:
        connection.send_error(msg["id"], "invalid_range", "Pick a range of at most 31 days")
        return

    def work() -> str | list[dict[str, Any]]:
        rows = [r for r in data.store.fetch(room.id, start) if r.ts <= end]
        if msg["format"] == "csv":
            return to_csv(rows)
        return [vars(r) for r in rows]

    connection.send_result(
        msg["id"], {"format": msg["format"], "data": await hass.async_add_executor_job(work)}
    )
