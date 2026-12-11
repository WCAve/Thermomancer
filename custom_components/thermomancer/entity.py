"""Base entity for Thermomancer room entities."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, NAME
from .room import Room


class RoomEntity(Entity):
    """An entity that belongs to one room's device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, room: Room, key: str) -> None:
        """Attach to the room."""
        self.room = room
        self._attr_unique_id = f"{room.id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, room.id)},
            name=room.name,
            manufacturer=NAME,
            model="Room",
        )

    async def async_added_to_hass(self) -> None:
        """Follow room updates."""
        await super().async_added_to_hass()
        self.async_on_remove(self.room.async_add_listener(self.async_write_ha_state))
