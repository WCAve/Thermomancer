"""A button per room that measures its valve's dead band."""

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
    """Add the button for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities([MeasureDeadBandButton(room)], config_subentry_id=room.id)


class MeasureDeadBandButton(RoomEntity, ButtonEntity):
    """Start the dead band test, or stop it while it runs."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:valve"

    def __init__(self, room) -> None:
        """Create the button."""
        super().__init__(room, "measure_dead_band")

    async def async_press(self) -> None:
        """Start or stop."""
        await self.room.async_measure_dead_band()
