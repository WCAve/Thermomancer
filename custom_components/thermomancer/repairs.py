"""Repairs fix flows.

A TRV setting that fights the frost backstop (a temperature offset, the external
sensor switched on) has a Fix button, which changes that one setting after the user
confirms.
"""

from __future__ import annotations

from typing import Any

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .room import Room


def _room(hass: HomeAssistant, room_id: str) -> Room | None:
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if room := entry.runtime_data.rooms.get(room_id):
            return room
    return None


class TrvSettingRepairFlow(RepairsFlow):
    """Change one TRV setting back, after the user confirms."""

    def __init__(self, room_id: str, kind: str, placeholders: dict[str, str]) -> None:
        """Remember which room and which setting."""
        self._room_id = room_id
        self._kind = kind
        self._placeholders = placeholders

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Ask first; change the setting on Submit."""
        room = _room(self.hass, self._room_id)
        if room is None:
            return self.async_abort(reason="room_gone")
        if user_input is not None:
            try:
                fixed = await room.async_fix_trv_setting(self._kind)
            except HomeAssistantError:
                return self.async_abort(reason="trv_refused")
            if not fixed:
                return self.async_abort(reason="setting_gone")
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="init",
            description_placeholders={**self._placeholders, "room": room.name},
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the fix flow for a fixable Thermomancer issue."""
    data = data or {}
    return TrvSettingRepairFlow(
        str(data.get("room_id", "")),
        str(data.get("kind", "")),
        {k: str(v) for k, v in data.items() if k not in ("room_id", "kind")},
    )
