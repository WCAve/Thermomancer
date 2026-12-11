"""Learn-now button per room."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ThermomancerConfigEntry
from .entity import RoomEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a learn button for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities([LearnButton(room, entry)], config_subentry_id=room.id)


class LearnButton(RoomEntity, ButtonEntity):
    """Refit the room model now instead of waiting for the nightly refit."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:brain"

    def __init__(self, room, entry: ThermomancerConfigEntry) -> None:
        """Create the button."""
        super().__init__(room, "learn")
        self._entry = entry

    async def async_press(self) -> None:
        """Fit the model."""
        learn = self._entry.runtime_data.learn
        if learn is not None:
            await learn(self.room)
