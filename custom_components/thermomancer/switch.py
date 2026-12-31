"""The room settings that are on or off."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ThermomancerConfigEntry
from .entity import RoomEntity
from .settings import SWITCHES, switch


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add every room's on/off settings."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities(
            [SettingSwitch(room, key) for key in SWITCHES], config_subentry_id=room.id
        )


class SettingSwitch(RoomEntity, SwitchEntity):
    """One on/off setting of a room."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, room, key: str) -> None:
        """Create the entity."""
        super().__init__(room, key)
        self._key = key
        self._attr_icon = SWITCHES[key][1]

    @property
    def is_on(self) -> bool:
        """Whether it is on."""
        return switch(self.room.settings, self._key)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch it on."""
        self.room.change_setting(self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch it off."""
        self.room.change_setting(self._key, False)
