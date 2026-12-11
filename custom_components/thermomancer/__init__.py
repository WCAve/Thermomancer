"""Thermomancer: a self-learning thermostat for Home Assistant.

This version records observations for every configured room and runs séance
mode on request. It does not regulate rooms by itself yet.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_OUTDOOR_SENSOR,
    DB_FILENAME,
    DOMAIN,
    STORAGE_DIR,
    SUBENTRY_ROOM,
    TICK_INTERVAL,
)
from .room import Room
from .store import ObservationStore, Sample

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.DATETIME, Platform.SENSOR, Platform.SWITCH]
STATE_VERSION = 1


@dataclass
class ThermomancerData:
    """Runtime data for the config entry."""

    rooms: dict[str, Room] = field(default_factory=dict)
    store: ObservationStore | None = None
    state_store: Store | None = None
    pending: list[Sample] = field(default_factory=list)
    tick: Callable[[datetime], Awaitable[None]] | None = None


type ThermomancerConfigEntry = ConfigEntry[ThermomancerData]


async def async_setup_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> bool:
    """Set up Thermomancer from a config entry."""
    data = ThermomancerData()
    entry.runtime_data = data

    db = ObservationStore(Path(hass.config.path(STORAGE_DIR, DB_FILENAME)))
    await hass.async_add_executor_job(db.open)
    data.store = db

    state_store: Store = Store(hass, STATE_VERSION, f"{DOMAIN}.{entry.entry_id}.state")
    data.state_store = state_store
    saved = await state_store.async_load() or {}

    outdoor = entry.data.get(CONF_OUTDOOR_SENSOR)

    @callback
    def save_state() -> None:
        state_store.async_delay_save(
            lambda: {
                room_id: {
                    "snapshot": room.snapshot,
                    "back_by": room.back_by.isoformat() if room.back_by else None,
                }
                for room_id, room in data.rooms.items()
            },
            1,
        )

    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_ROOM:
            continue
        room = Room(hass, subentry, outdoor, data.pending.append, save_state)
        room_saved = saved.get(subentry.subentry_id, {})
        room.snapshot = room_saved.get("snapshot")
        if back_by := room_saved.get("back_by"):
            room.back_by = dt_util.parse_datetime(back_by)
        data.rooms[subentry.subentry_id] = room

    # A snapshot left behind means Home Assistant stopped mid-séance. Hand the
    # room back rather than resume experiments nobody is watching.
    for room in data.rooms.values():
        if room.snapshot is not None:
            _LOGGER.warning("%s: séance was interrupted, restoring the TRV", room.name)
            await room.async_restore()
            room.notify(
                "Séance stopped: Home Assistant restarted while it was running. "
                "The room is handed back; start a new séance when you like."
            )

    async def _tick(now: datetime) -> None:
        for room in list(data.rooms.values()):
            try:
                await room.async_tick(dt_util.now())
            except Exception:
                _LOGGER.exception("%s: tick failed", room.name)
        if data.pending:
            batch, data.pending[:] = list(data.pending), []
            await hass.async_add_executor_job(db.add, batch)

    data.tick = _tick
    entry.async_on_unload(async_track_time_interval(hass, _tick, TICK_INTERVAL))
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> None:
    """Reload when rooms or options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> bool:
    """Unload, handing back any room in a séance."""
    data = entry.runtime_data
    for room in data.rooms.values():
        if room.seance_active:
            await room.async_stop_seance("Thermomancer was reloaded or stopped")
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if data.state_store is not None:
        await data.state_store.async_save(
            {
                room_id: {
                    "snapshot": room.snapshot,
                    "back_by": room.back_by.isoformat() if room.back_by else None,
                }
                for room_id, room in data.rooms.items()
            }
        )
    if data.store is not None:
        if data.pending:
            await hass.async_add_executor_job(data.store.add, list(data.pending))
        await hass.async_add_executor_job(data.store.close)
    return unloaded
