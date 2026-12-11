"""Diagnostics: configuration, séance state and the learned model per room."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import ThermomancerConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ThermomancerConfigEntry
) -> dict[str, Any]:
    """Return what Thermomancer knows, for a download from the integration page."""
    data = entry.runtime_data
    rooms: dict[str, Any] = {}
    for room in data.rooms.values():
        lead = room.learned_recovery_lead
        count = await hass.async_add_executor_job(data.store.count, room.id) if data.store else 0
        rooms[room.name] = {
            "config": dict(room.subentry.data),
            "phase": room.phase,
            "samples": count,
            "readings": vars(room.readings) if room.readings else None,
            "model": room.model.as_dict() if room.model else None,
            "gate_passed": room.model.gate_passed if room.model else None,
            "heat_loss_w_per_k": room.model.heat_loss_w_per_k if room.model else None,
            "learned_reheat_minutes": int(lead.total_seconds() // 60) if lead else None,
            "warmup_minutes": room.warmup_minutes,
        }
    return {"hub": dict(entry.data), "rooms": rooms}
