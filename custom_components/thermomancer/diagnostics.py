"""Diagnostics: everything needed to understand a bug report, per room.

Downloaded from the integration page. Holds configuration, what each room is
doing now, the TRV as Home Assistant sees it and how much was recorded in the last day.
"""

from __future__ import annotations

import time
from collections import Counter
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from . import ThermomancerConfigEntry
from .const import CONF_KEEP_DAYS, DB_FILENAME, DEFAULT_KEEP_DAYS, STORAGE_DIR


def _state(hass: HomeAssistant, entity_id: str | None) -> dict[str, Any] | None:
    if entity_id is None or (state := hass.states.get(entity_id)) is None:
        return None
    return {
        "state": state.state,
        "attributes": dict(state.attributes),
        "last_reported": state.last_reported.isoformat(),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ThermomancerConfigEntry
) -> dict[str, Any]:
    """Return what Thermomancer knows, for a download from the integration page."""
    data = entry.runtime_data
    store = data.store
    day_ago = time.time() - 86400
    rooms: dict[str, Any] = {}
    for room in data.rooms.values():
        count = await hass.async_add_executor_job(store.count, room.id) if store else 0
        recent = await hass.async_add_executor_job(store.fetch, room.id, day_ago) if store else []
        settings = room.trv_settings()
        rooms[room.name] = {
            "config": dict(room.subentry.data),
            "control": {
                "hvac_on": room.hvac_on,
                "owner": room.owner,
                "target": room.current_target,
                "last_written": room.last_written,
                "safety_rule": room.safety_rule,
                "control_stopped": room.control_stopped,
                "restore_pending": room.restore_pending,
                "pi_integral": room.pi_integral,
                "write_failures": room.write_failures,
                "write_error": room.write_error,
                "last_tick": room.last_tick.isoformat(),
                "watchdog_tripped": room.watchdog_tripped,
            },
            "issues": sorted(room.issues),
            "readings": vars(room.readings) if room.readings else None,
            "devices": {
                "trv": _state(hass, room.trv),
                "valve_opening": _state(hass, room.valve_opening),
                "valve_closing": _state(hass, room.valve_closing),
                "temperature_sensor": _state(hass, room.temperature_sensor),
                **{f"trv_{k}": _state(hass, v) for k, v in settings.items()},
            },
            "samples": count,
            "last_day_minutes_by_mode": dict(Counter(r.mode for r in recent)),
        }
    db = Path(hass.config.path(STORAGE_DIR, DB_FILENAME))
    size = await hass.async_add_executor_job(lambda: db.stat().st_size if db.exists() else None)
    return {
        "hub": dict(entry.data),
        "database": {
            "bytes": size,
            "keep_days": int(entry.data.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS)),
            "pending_samples": len(data.pending),
        },
        "rooms": rooms,
    }
