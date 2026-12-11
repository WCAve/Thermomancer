"""Repairs fix flows: what the Fix button on a drift issue can do.

When a room's model has drifted, Thermomancer doesn't change anything by itself.
The Repairs issue offers the choices, and the user picks one:

- back to the PI controller: the shadow scores start over, so the predictive planner
  only returns after a new week of good predictions (the model keeps learning);
- reset the model: forget it and learn only from data recorded from now on.

A TRV setting that fights the frost backstop (a temperature offset, the external
sensor switched on) has a Fix button too, which changes that one setting after
the user confirms.
"""

from __future__ import annotations

from typing import Any

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .health import TRV_SETTING_ISSUES
from .room import Room

BACK_TO_PI = "back_to_pi"
RESET_MODEL = "reset_model"


def _room(hass: HomeAssistant, room_id: str) -> Room | None:
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if room := entry.runtime_data.rooms.get(room_id):
            return room
    return None


class DriftRepairFlow(RepairsFlow):
    """Let the user act on a drifted model."""

    def __init__(self, room_id: str, placeholders: dict[str, str]) -> None:
        """Remember which room."""
        self._room_id = room_id
        self._placeholders = placeholders

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Offer what can be done; going back to PI only while the planner is in charge."""
        room = _room(self.hass, self._room_id)
        if room is None:
            return self.async_abort(reason="room_gone")
        options = [RESET_MODEL]
        if room.controller_kind == "planner":
            options.insert(0, BACK_TO_PI)
        return self.async_show_menu(
            step_id="init",
            menu_options=options,
            description_placeholders={
                **self._placeholders,
                "room": room.name,
                "controller": "the predictive planner"
                if room.controller_kind == "planner"
                else "the PI controller",
            },
        )

    async def async_step_back_to_pi(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Hand the room to the PI controller until the model earns the planner back."""
        room = _room(self.hass, self._room_id)
        if room is None:
            return self.async_abort(reason="room_gone")
        await room.async_back_to_pi()
        return self.async_create_entry(data={})

    async def async_step_reset_model(
        self, user_input: dict[str, Any] | None = None
    ) -> data_entry_flow.FlowResult:
        """Forget the model; heating carries on with the PI controller."""
        room = _room(self.hass, self._room_id)
        if room is None:
            return self.async_abort(reason="room_gone")
        await room.async_reset_model(dt_util.now())
        return self.async_create_entry(data={})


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
    if (kind := str(data.get("kind", ""))) in TRV_SETTING_ISSUES:
        return TrvSettingRepairFlow(
            str(data.get("room_id", "")),
            kind,
            {k: str(v) for k, v in data.items() if k not in ("room_id", "kind")},
        )
    return DriftRepairFlow(
        str(data.get("room_id", "")),
        {k: str(v) for k, v in data.items() if k in ("error", "threshold")},
    )
