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
        """True while a séance runs."""
        return self.room.seance_active

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start a séance."""
        await self.room.async_start_seance()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop the séance and hand the room back."""
        await self.room.async_stop_seance()
