"""Thermomancer: a self-learning thermostat for Home Assistant.

It records every configured room each minute, heats it (PI control, then the
predictive planner), runs séances on request, learns a model of each room nightly
and prunes old recordings.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .backfill import async_backfill
from .const import (
    CONF_KEEP_DAYS,
    CONF_OUTDOOR_SENSOR,
    CONF_SUPPLY_SENSOR,
    DB_FILENAME,
    DEFAULT_KEEP_DAYS,
    DOMAIN,
    LEARN_HOUR,
    LEARN_MINUTE,
    LEARN_WINDOW,
    MAX_PENDING_SAMPLES,
    MINUTE_DAYS,
    SEANCE_MINUTE_DAYS,
    STORAGE_DIR,
    SUBENTRY_ROOM,
    TICK_INTERVAL,
)
from .controller import Schedule, ScheduleEntry
from .frontend import async_remove_frontend, async_setup_frontend
from .model import ModelFit, fit_room
from .room import Room
from .sensors import reweight
from .shadow import ShadowScorer
from .store import ObservationStore, Sample
from .websocket_api import async_register as async_register_websocket

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.DATETIME,
    Platform.SENSOR,
    Platform.SWITCH,
]
STATE_VERSION = 1


@dataclass
class ThermomancerData:
    """Runtime data for the config entry."""

    rooms: dict[str, Room] = field(default_factory=dict)
    store: ObservationStore | None = None
    state_store: Store | None = None
    version: str = ""
    pending: list[Sample] = field(default_factory=list)
    # Room sensor readings that changed: (room id, entity id, unix time, value).
    pending_sensors: list[tuple[str, str, float, float | None]] = field(default_factory=list)
    tick: Callable[[datetime], Awaitable[None]] | None = None
    learn: Callable[[Room], Awaitable[ModelFit | None]] | None = None
    nightly: Callable[[], Awaitable[None]] | None = None
    learn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


type ThermomancerConfigEntry = ConfigEntry[ThermomancerData]


async def async_setup_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> bool:
    """Set up Thermomancer from a config entry."""
    data = ThermomancerData()
    entry.runtime_data = data

    db = ObservationStore(Path(hass.config.path(STORAGE_DIR, DB_FILENAME)))
    if (moved := await hass.async_add_executor_job(db.open)) is not None:
        persistent_notification.async_create(
            hass,
            f"The observation database couldn't be read, so Thermomancer moved it to "
            f"`{moved}` and started a new one. Heating carries on, but the rooms learn "
            "again from scratch. You can delete the old file once you don't need it.",
            title="Thermomancer",
            notification_id=f"{DOMAIN}_database_recovered",
        )
    data.store = db

    state_store: Store = Store(hass, STATE_VERSION, f"{DOMAIN}.{entry.entry_id}.state")
    data.state_store = state_store
    saved = await state_store.async_load() or {}
    version = str((await async_get_integration(hass, DOMAIN)).version)
    data.version = version

    outdoor = entry.data.get(CONF_OUTDOOR_SENSOR)
    supply = entry.data.get(CONF_SUPPLY_SENSOR)

    @callback
    def save_state() -> None:
        state_store.async_delay_save(lambda: _state(data), 1)

    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_ROOM:
            continue
        room = Room(hass, subentry, outdoor, data.pending.append, save_state, supply)
        room.record_sensor = data.pending_sensors.append
        room_saved = saved.get(subentry.subentry_id, {})
        room.held_by = room_saved.get("held_by")
        room.trv_own = room_saved.get("trv_own")
        if (old := room_saved.get("snapshot")) is not None:
            # Before 0.9 a snapshot both said who held the TRV and kept its settings.
            room.held_by = old.get("owner", "seance")
            if not room._looks_held(old.get("trv_temperature")):
                room.trv_own = {k: v for k, v in old.items() if k != "owner"}
        if back_by := room_saved.get("back_by"):
            room.back_by = dt_util.parse_datetime(back_by)
        if seance_start := room_saved.get("seance_start"):
            room.seance_start = dt_util.parse_datetime(seance_start)
        room.seance_planned = bool(room_saved.get("seance_planned", False))
        room.seance_resume = bool(room_saved.get("seance_resume", False))
        room.shadow = ShadowScorer.from_dict(room_saved.get("shadow"))
        room.drift_since = float(room_saved.get("drift_since", 0.0))
        for key in (
            "valve_dead_band",
            "opening_found",
            "valve_measured_at",
            "cool_tau_h",
            "warmup_rate",
            "warmup_delay_min",
        ):
            setattr(room, key, room_saved.get(key))
        if room_saved and room_saved.get("version") != version:
            # A new version brings a new model: its drift is judged on its own forecasts.
            room.drift_since = dt_util.now().timestamp()
        # Before 0.3, "off" meant "control not switched on" and was the default;
        # now Off holds the minimum, so older saved states start in Heat. Those had
        # neither "resume_target" (0.3 to 0.8) nor "format" (0.9 on).
        legacy = "resume_target" not in room_saved and "format" not in room_saved
        room.hvac_on = True if legacy else bool(room_saved.get("hvac_on", True))
        room.control_stopped = room_saved.get("control_stopped")
        room.restore_pi(room_saved.get("pi_integral"))
        room.learn_since = float(room_saved.get("learn_since", 0.0))
        room.suggested_at = room_saved.get("suggested_at")
        if (entries := room_saved.get("schedule")) is not None:
            try:
                room.schedule = Schedule([ScheduleEntry.from_dict(e) for e in entries])
            except (KeyError, ValueError):
                _LOGGER.warning("%s: stored schedule unreadable, using the default", room.name)
        if until := room_saved.get("override_until"):
            room.override_until = dt_util.parse_datetime(until)
            room.override_target = room_saved.get("override_target")
        room.hold_target = room_saved.get("hold_target")
        room.hold_preset = room_saved.get("hold_preset")
        if room.hold_target is None and room_saved and not room.use_schedule:
            # Before 0.10.5 every room followed a schedule. Without one, keep the
            # temperature it had when the update came in.
            now = dt_util.now()
            if room.override_until is not None and now < room.override_until:
                room.hold_target = room.override_target
            else:
                room.hold_preset = room.schedule.preset_at(now)
                room.hold_target = room.presets[room.hold_preset]
        data.rooms[subentry.subentry_id] = room

    # Still holding a TRV means Home Assistant stopped without letting go of it (the
    # shutdown hand-back didn't land in time). Let go first: the valve is never held
    # across a restart. At startup the TRV is often still offline (ZHA starts later),
    # so a hand-back that can't land yet is retried every minute until it does.
    for room in data.rooms.values():
        if room.owner is not None:
            owner = room.owner
            _LOGGER.warning("%s: %s was interrupted, letting go of the TRV", room.name, owner)
            room.restore_pending = True
            released = await room.async_release()
            if owner == "seance":
                room.notify(
                    "Séance interrupted: Home Assistant restarted while it was running. "
                    + room._handback_text(released)
                    + (
                        " The séance resumes by itself."
                        if room.seance_resume
                        else " Start a new séance when you like."
                    )
                )
    # Heating control picks up again.
    for room in data.rooms.values():
        await room.async_resume_after_start()

    async def _tick(now: datetime) -> None:
        for room in list(data.rooms.values()):
            try:
                await room.async_tick(dt_util.now())
            except Exception:
                _LOGGER.exception("%s: tick failed", room.name)
        await _flush()

    data.tick = _tick

    async def _watchdog(now: datetime) -> None:
        for room in list(data.rooms.values()):
            try:
                await room.async_watchdog(dt_util.now())
            except Exception:
                _LOGGER.exception("%s: watchdog failed", room.name)

    async def _shutdown() -> None:
        """Hand every TRV back, all rooms at once, while ZHA is still running.

        A shutdown job runs before Home Assistant fires its stop event, which is when
        ZHA closes the Zigbee radio. Handing back on the stop event raced that and lost.
        """
        started = time.monotonic()
        await asyncio.gather(
            *(room.async_shutdown() for room in data.rooms.values()), return_exceptions=True
        )
        if data.state_store is not None:
            await data.state_store.async_save(_state(data))
        _LOGGER.info("Shutdown hand-back took %.1f s", time.monotonic() - started)

    async def _flush() -> None:
        if data.pending_sensors:
            values, data.pending_sensors[:] = list(data.pending_sensors), []
            try:
                await hass.async_add_executor_job(db.add_sensor_values, values)
            except sqlite3.Error as err:
                _LOGGER.warning(
                    "Couldn't write %d sensor readings (%s), will retry", len(values), err
                )
                data.pending_sensors[:0] = values
                del data.pending_sensors[: max(0, len(data.pending_sensors) - MAX_PENDING_SAMPLES)]
        if not data.pending:
            return
        batch, data.pending[:] = list(data.pending), []
        try:
            await hass.async_add_executor_job(db.add, batch)
        except sqlite3.Error as err:
            # Locked or full: keep the minutes and try again next time, within limits.
            _LOGGER.warning("Couldn't write %d samples (%s), will retry", len(batch), err)
            data.pending[:0] = batch
            del data.pending[: max(0, len(data.pending) - MAX_PENDING_SAMPLES)]

    async def _learn(room: Room) -> ModelFit | None:
        """Refit one room's model from its stored history, off the event loop."""
        async with data.learn_lock:
            await _flush()
            now = time.time()
            since = max(now - LEARN_WINDOW.total_seconds(), room.learn_since)

            tz = dt_util.get_default_time_zone()

            def work() -> ModelFit:
                dead = room.valve_dead_band if room.opening_found else None
                rows = db.fetch(room.id, since)
                # The room temperature from each sensor's own readings, with today's weights.
                readings = db.fetch_sensor_values(room.id, since, room.temperature_sensors)
                if any(readings.values()):
                    rows = reweight(rows, readings, room.sensor_weights)
                return fit_room(
                    rows,
                    now=now,
                    tz=tz,
                    dead_band=(dead or 0.0) / 100,
                )

            try:
                fit = await hass.async_add_executor_job(work)
            except Exception:
                _LOGGER.exception("%s: learning failed", room.name)
                return None
            old = room.model
            if old is not None and not old.usable and fit.usable:
                room.drift_since = dt_util.now().timestamp()
            room.model = fit
            room.review_coverage(dt_util.now())
            _LOGGER.debug("%s: learned %s", room.name, fit.as_dict())
            return fit

    data.learn = _learn

    async def _prune() -> None:
        """Merge and delete old recordings, off the event loop."""
        keep = int(entry.data.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS))
        async with data.learn_lock:
            await _flush()
            try:
                result = await hass.async_add_executor_job(
                    db.prune,
                    time.time(),
                    MINUTE_DAYS,
                    SEANCE_MINUTE_DAYS,
                    keep or None,
                    LEARN_WINDOW.days,
                )
            except sqlite3.Error:
                _LOGGER.exception("Pruning the observation database failed")
                return
        _LOGGER.info(
            "Pruned: %d minutes merged into %d rows, %d old rows deleted",
            result.merged_minutes,
            result.merged_rows,
            result.deleted,
        )

    async def _learn_all(*_: object) -> None:
        for room in list(data.rooms.values()):
            await _learn(room)

    async def _nightly(*_: object) -> None:
        await _learn_all()
        await _prune()

    data.nightly = _nightly

    def _after_seance(room: Room) -> Callable[[], None]:
        async def learn_and_report() -> None:
            fit = await _learn(room)
            if fit is not None:
                room.notify(_summary(fit), topic="learned")

        @callback
        def schedule() -> None:
            entry.async_create_background_task(
                hass, learn_and_report(), f"{DOMAIN}_learn_{room.id}"
            )

        return schedule

    for room in data.rooms.values():
        room.on_seance_end = _after_seance(room)

    async def _startup() -> None:
        # Each room sensor's past readings from the recorder first, so the first fit
        # already uses them.
        try:
            await async_backfill(
                hass, db, list(data.rooms.values()), time.time() - LEARN_WINDOW.total_seconds()
            )
        except Exception:
            _LOGGER.exception("Copying the room sensors' history from the recorder failed")
        await _learn_all()

    entry.async_create_background_task(hass, _startup(), f"{DOMAIN}_learn_startup")
    entry.async_on_unload(
        async_track_time_change(hass, _nightly, hour=LEARN_HOUR, minute=LEARN_MINUTE, second=0)
    )
    entry.async_on_unload(async_track_time_interval(hass, _tick, TICK_INTERVAL))
    entry.async_on_unload(async_track_time_interval(hass, _watchdog, TICK_INTERVAL))
    entry.async_on_unload(
        hass.async_add_shutdown_job(HassJob(_shutdown, f"{DOMAIN} shutdown hand-back"))
    )
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.data.get(f"{DOMAIN}_websocket"):
        async_register_websocket(hass)
        hass.data[f"{DOMAIN}_websocket"] = True
    integration = await async_get_integration(hass, DOMAIN)
    await async_setup_frontend(hass, str(integration.version))
    return True


def _state(data: ThermomancerData) -> dict:
    """Everything per room that must survive a restart."""
    return {
        room_id: {
            "format": 2,
            "held_by": room.owner,
            "trv_own": room.trv_own,
            "back_by": room.back_by.isoformat() if room.back_by else None,
            "seance_start": room.seance_start.isoformat() if room.seance_start else None,
            "seance_planned": room.seance_planned,
            "seance_resume": room.seance_resume,
            "shadow": room.shadow.as_dict(),
            "hvac_on": room.hvac_on,
            "control_stopped": room.control_stopped,
            "pi_integral": room.pi_integral,
            "drift_since": room.drift_since,
            "valve_dead_band": room.valve_dead_band,
            "opening_found": room.opening_found,
            "valve_measured_at": room.valve_measured_at,
            "cool_tau_h": room.cool_tau_h,
            "warmup_rate": room.warmup_rate,
            "warmup_delay_min": room.warmup_delay_min,
            "version": data.version,
            "learn_since": room.learn_since,
            "suggested_at": room.suggested_at,
            "schedule": [e.as_dict() for e in room.schedule.entries],
            "override_target": room.override_target,
            "override_until": room.override_until.isoformat() if room.override_until else None,
            "hold_target": room.hold_target,
            "hold_preset": room.hold_preset,
        }
        for room_id, room in data.rooms.items()
    }


def _summary(fit: ModelFit) -> str:
    """Plain-language result of learning after a séance."""
    if fit.status != "fitted":
        return (
            "Learning: not enough data yet to fit a model. It keeps learning while it "
            "heats the room; longer séances (a few hours with the room changing "
            "temperature) speed that up."
        )
    lines = [
        f"Learned from {fit.learning_hours:g} hours with a known valve: "
        f"{fit.seance_hours:g} in séances, {fit.control_hours:g} from heating control."
    ]
    if fit.rmse_3h is None:
        lines.append(
            "The model is fitted but not checked yet: that needs at least 8 of those hours."
        )
    else:
        lines.append(
            f"3-hour predictions are off by {fit.rmse_3h:.2f} °C on average, against "
            f"{fit.persistence_3h:.2f} °C for 'the temperature stays the same'."
        )
        lines.append(f"Confidence: {fit.confidence}%.")
        if fit.gate_passed:
            lines.append("The model passed its accuracy check and now times the reheat itself.")
    return " ".join(lines)


async def _async_reload(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> None:
    """Reload when rooms or options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> bool:
    """Unload: every room lets go of its TRV, and nothing takes it again."""
    data = entry.runtime_data
    await asyncio.gather(*(room.async_unload() for room in data.rooms.values()))
    async_remove_frontend(hass)
    for room in data.rooms.values():
        room.clear_issues()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if data.state_store is not None:
        await data.state_store.async_save(_state(data))
    if data.store is not None:
        if data.pending:
            with contextlib.suppress(sqlite3.Error):
                await hass.async_add_executor_job(data.store.add, list(data.pending))
        if data.pending_sensors:
            with contextlib.suppress(sqlite3.Error):
                await hass.async_add_executor_job(
                    data.store.add_sensor_values, list(data.pending_sensors)
                )
        await hass.async_add_executor_job(data.store.close)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> None:
    """Thermomancer is being deleted: remove everything it stored.

    That is the observation database (every recorded minute, so every learned model)
    and the saved state (shadow scores, targets, the TRVs' own settings). Called after
    unloading, which already let go of every TRV and closed the database.
    """
    await Store(hass, STATE_VERSION, f"{DOMAIN}.{entry.entry_id}.state").async_remove()
    directory = Path(hass.config.path(STORAGE_DIR))

    def remove() -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            (directory / f"{DB_FILENAME}{suffix}").unlink(missing_ok=True)
        # Not empty: leave anything else the user put there.
        with contextlib.suppress(OSError):
            directory.rmdir()

    await hass.async_add_executor_job(remove)
    _LOGGER.info("Deleted Thermomancer's recordings and saved state")
