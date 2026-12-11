"""Séance times per room: when a planned séance starts, and when the room must be warm again."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import ThermomancerConfigEntry
from .entity import RoomEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the séance start and back-by entities for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities(
            [SeanceStartDateTime(room), BackByDateTime(room)], config_subentry_id=room.id
        )


class SeanceStartDateTime(RoomEntity, DateTimeEntity):
    """When a planned séance starts; a time in the past means 'now'."""

    _attr_icon = "mdi:clock-start"

    def __init__(self, room) -> None:
        """Create the entity."""
        super().__init__(room, "seance_start")

    @property
    def native_value(self) -> datetime | None:
        """The configured time."""
        return self.room.seance_start

    async def async_set_value(self, value: datetime) -> None:
        """Change the time. A planned séance moves with it, if it still fits."""
        previous = self.room.seance_start
        self.room.seance_start = dt_util.as_local(value)
        if self.room.seance_planned and (problem := await self.room.async_plan_seance()):
            self.room.seance_start = previous
            self.room.notify(f"Séance start not changed: {problem}.")
        self.room.save_state()
        self.async_write_ha_state()


class BackByDateTime(RoomEntity, DateTimeEntity):
    """When the séance must hand back a warm room."""

    _attr_icon = "mdi:home-clock"

    def __init__(self, room) -> None:
        """Create the entity."""
        super().__init__(room, "back_by")

    @property
    def native_value(self) -> datetime | None:
        """The configured time."""
        return self.room.back_by

    async def async_set_value(self, value: datetime) -> None:
        """Change the time. A running séance keeps its original time."""
        self.room.back_by = dt_util.as_local(value)
        self.room.save_state()
        self.async_write_ha_state()
