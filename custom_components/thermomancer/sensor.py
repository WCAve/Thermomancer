"""The valve position sensor per room."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from . import ThermomancerConfigEntry
from .entity import RoomEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensor for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities([ValvePositionSensor(room)], config_subentry_id=room.id)


class ValvePositionSensor(RoomEntity, SensorEntity):
    """How far the valve is open, while Thermomancer holds the TRV.

    With both degree entities the TRV's opening degree is held at 100% and the valve is
    steered with the closing degree, so neither number shows the position on its own.
    Unknown while the TRV regulates by itself (a room that is only watched, or not yet taken over).
    """

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:valve"
    _attr_suggested_display_precision = 0

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "valve_position")

    @property
    def native_value(self) -> float | None:
        """Percent open, from the TRV's degree entities as they are now."""
        if self.room.owner is None:
            return None
        return self.room.valve_position()

    async def async_added_to_hass(self) -> None:
        """Also follow the degree entities, so a write shows at once."""
        await super().async_added_to_hass()
        entities = [e for e in (self.room.valve_opening, self.room.valve_closing) if e]

        @callback
        def _changed(_event: Event[EventStateChangedData]) -> None:
            self.async_write_ha_state()

        self.async_on_remove(async_track_state_change_event(self.hass, entities, _changed))
