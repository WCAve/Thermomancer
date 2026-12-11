"""Séance switch per room."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ThermomancerConfigEntry
from .entity import RoomEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a séance switch for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities([SeanceSwitch(room)], config_subentry_id=room.id)


class SeanceSwitch(RoomEntity, SwitchEntity):
    """Starts and stops séance mode."""

    _attr_icon = "mdi:crystal-ball"

    def __init__(self, room) -> None:
        """Create the switch."""
        super().__init__(room, "seance")

    @property
    def is_on(self) -> bool:
        """True while a séance runs, or is planned to start."""
        return self.room.seance_active or self.room.seance_planned

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start a séance now, or at 'Séance start' when that is still to come."""
        if (problem := await self.room.async_plan_seance()) is not None:
            self.room.notify(f"Séance not started: {problem}.")
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Cancel a planned séance, or stop the running one and hand the room back."""
        if not self.room.cancel_planned_seance():
            await self.room.async_stop_seance()
        self.async_write_ha_state()
