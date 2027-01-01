"""Thermomancer: a multi-room thermostat for Home Assistant.

It heats every configured room with a PI controller that steers the radiator valve,
records each room every minute and prunes old recordings.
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
from functools import partial
from pathlib import Path
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .const import (
    CONF_KEEP_DAYS,
    CONF_OUTDOOR_SENSOR,
    CONF_VALVE_DEAD_BAND,
    DB_FILENAME,
    DEFAULT_KEEP_DAYS,
    DOMAIN,
    MAX_PENDING_SAMPLES,
    MINUTE_DAYS,
    PRUNE_HOUR,
    PRUNE_MINUTE,
    SEANCE_MINUTE_DAYS,
    STORAGE_DIR,
    SUBENTRY_ROOM,
    TICK_INTERVAL,
)
from .controller import Schedule, ScheduleEntry
from .frontend import async_remove_frontend, async_setup_frontend
from .room import Room
from .settings import NUMBERS, SETTINGS, structure
from .store import ObservationStore, Row, Sample
from .websocket_api import async_register as async_register_websocket

_LOGGER = logging.getLogger(__name__)

# Percent of full heat: what the two rooms this was measured in needed before a warm-up.
FRESH_PI_INTEGRAL = 13.0

PLATFORMS = [
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]
STATE_VERSION = 1
# The entities a room has, by the end of their unique id; any other is from before 1.0.
ENTITY_KEYS = tuple(
    f"_{key}" for key in ("thermostat", "valve_position", "measure_dead_band", *SETTINGS)
)


@dataclass
class ThermomancerData:
    """Runtime data for the config entry."""

    rooms: dict[str, Room] = field(default_factory=dict)
    store: ObservationStore | None = None
    state_store: Store | None = None
    pending: list[Sample] = field(default_factory=list)
    tick: Callable[[datetime], Awaitable[None]] | None = None
    structure: Any = None  # what the rooms were set up from (see _structure)
    prune: Callable[..., Awaitable[None]] | None = None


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
            f"`{moved}` and started a new one. Heating carries on. You can "
            "delete the old file once you don't need it.",
            title="Thermomancer",
            notification_id=f"{DOMAIN}_database_recovered",
        )
    data.store = db

    state_store: Store = Store(hass, STATE_VERSION, f"{DOMAIN}.{entry.entry_id}.state")
    data.state_store = state_store
    saved = await state_store.async_load() or {}
    _remove_old_entities(hass, entry)
    _keep_measured_dead_bands(hass, entry, saved)

    data.structure = _structure(entry)

    outdoor = entry.data.get(CONF_OUTDOOR_SENSOR)

    @callback
    def save_state() -> None:
        state_store.async_delay_save(lambda: _state(data), 1)

    async def _recorded(room_id: str, since: float) -> list[Row]:
        try:
            return await hass.async_add_executor_job(db.fetch, room_id, since)
        except sqlite3.Error as err:
            _LOGGER.warning("Couldn't read the recordings (%s)", err)
            return []

    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_ROOM:
            continue
        room = Room(hass, subentry, outdoor, data.pending.append, save_state)
        room.recorded = partial(_recorded, subentry.subentry_id)
        room_saved = saved.get(subentry.subentry_id, {})
        room.held_by = room_saved.get("held_by")
        room.trv_own = room_saved.get("trv_own")
        if (old := room_saved.get("snapshot")) is not None:
            # Before 0.9 a snapshot both said who held the TRV and kept its settings.
            room.held_by = old.get("owner", "control")
            if not room._looks_held(old.get("trv_temperature")):
                room.trv_own = {k: v for k, v in old.items() if k != "owner"}
        room.hvac_on = bool(room_saved.get("hvac_on", True))
        room.control_stopped = room_saved.get("control_stopped")
        room.restore_pi(room_saved.get("pi_integral"))
        if room_saved.get("format", 0) < 3 and room.valve_min < 100:
            # Up to 1.0.0a12 every warm-up added to what the room seemed to need. Start over,
            # once; a valve that only goes fully open has no use for it.
            room.restore_pi(min(room.pi_integral, FRESH_PI_INTEGRAL))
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
        if moved := dt_util.parse_datetime(room_saved.get("valve_moved_at") or ""):
            room.valve_at = room_saved.get("valve_at")
            room.valve_moved_at = moved
        data.rooms[subentry.subentry_id] = room

    # Still holding a TRV means Home Assistant stopped without letting go of it (the
    # shutdown hand-back didn't land in time). Let go first: the valve is never held
    # across a restart. At startup the TRV is often still offline (ZHA starts later),
    # so a hand-back that can't land yet is retried every minute until it does.
    for room in data.rooms.values():
        if room.owner is None and room.owes_own_settings():
            room.held_by = "control"
        if room.owner is not None:
            _LOGGER.info("%s: letting go of the TRV first", room.name)
            room.restore_pending = True
            await room.async_release()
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

    async def _prune(*_: object) -> None:
        """Merge and delete old recordings, off the event loop."""
        keep = int(entry.data.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS))
        await _flush()
        try:
            result = await hass.async_add_executor_job(
                db.prune, time.time(), MINUTE_DAYS, SEANCE_MINUTE_DAYS, keep or None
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

    data.prune = _prune

    entry.async_on_unload(
        async_track_time_change(hass, _prune, hour=PRUNE_HOUR, minute=PRUNE_MINUTE, second=0)
    )
    entry.async_on_unload(async_track_time_interval(hass, _tick, TICK_INTERVAL))
    entry.async_on_unload(async_track_time_interval(hass, _watchdog, TICK_INTERVAL))
    entry.async_on_unload(
        hass.async_add_shutdown_job(HassJob(_shutdown, f"{DOMAIN} shutdown hand-back"))
    )
    entry.async_on_unload(entry.add_update_listener(_async_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if not hass.data.get(f"{DOMAIN}_websocket"):
        async_register_websocket(hass)
        hass.data[f"{DOMAIN}_websocket"] = True
    integration = await async_get_integration(hass, DOMAIN)
    await async_setup_frontend(hass, str(integration.version))
    return True


def _remove_old_entities(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> None:
    """Remove the séance and model entities that versions before 1.0 had."""
    registry = er.async_get(hass)
    for old in er.async_entries_for_config_entry(registry, entry.entry_id):
        if not old.unique_id.endswith(ENTITY_KEYS):
            registry.async_remove(old.entity_id)


def _keep_measured_dead_bands(
    hass: HomeAssistant, entry: ThermomancerConfigEntry, saved: dict
) -> None:
    """Turn a dead band that a séance measured before 1.0 into the room's setting.

    The saved state no longer holds the measurement after this, so clearing the setting
    later really goes back to the standard dead band.
    """
    for subentry in list(entry.subentries.values()):
        room = saved.get(subentry.subentry_id, {})
        measured = room.get("valve_dead_band")
        if (
            subentry.subentry_type != SUBENTRY_ROOM
            or not room.get("opening_found")
            or not isinstance(measured, (int, float))
            or subentry.data.get(CONF_VALVE_DEAD_BAND) is not None
        ):
            continue
        value = min(int(NUMBERS[CONF_VALVE_DEAD_BAND].high), max(0, round(measured)))
        hass.config_entries.async_update_subentry(
            entry, subentry, data={**subentry.data, CONF_VALVE_DEAD_BAND: value}
        )
        _LOGGER.info("%s: the measured dead band (%d%%) is now a setting", subentry.title, value)


def _state(data: ThermomancerData) -> dict:
    """Everything per room that must survive a restart."""
    return {
        room_id: {
            "format": 3,
            "held_by": room.owner,
            "trv_own": room.trv_own,
            "hvac_on": room.hvac_on,
            "control_stopped": room.control_stopped,
            "pi_integral": room.pi_integral,
            "schedule": [e.as_dict() for e in room.schedule.entries],
            "override_target": room.override_target,
            "override_until": room.override_until.isoformat() if room.override_until else None,
            "hold_target": room.hold_target,
            "hold_preset": room.hold_preset,
            "valve_at": room.valve_at,
            "valve_moved_at": room.valve_moved_at.isoformat(),
        }
        for room_id, room in data.rooms.items()
    }


def _structure(entry: ThermomancerConfigEntry) -> Any:
    """Everything in the entry except the settings a running room can apply itself."""
    rooms = {k: (sub.title, structure(sub.data)) for k, sub in entry.subentries.items()}
    return dict(entry.data), rooms


async def _async_updated(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> None:
    """A room or option changed: apply settings directly, reload for anything else."""
    data = entry.runtime_data
    if _structure(entry) != data.structure:
        await hass.config_entries.async_reload(entry.entry_id)
        return
    for room_id, room in data.rooms.items():
        room.apply_settings(entry.subentries[room_id].data)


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
        await hass.async_add_executor_job(data.store.close)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> None:
    """Thermomancer is being deleted: remove everything it stored.

    That is the observation database (every recorded minute) and the saved state
    (targets, schedules). Called after unloading, which already let go of every TRV and
    closed the database.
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
