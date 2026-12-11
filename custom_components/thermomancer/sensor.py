"""Status sensors per room."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ThermomancerConfigEntry
from .entity import RoomEntity

PHASES = ["off", "experimenting", "recovering", "finished"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add status sensors for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities(
            [SeancePhaseSensor(room), SeanceMinutesSensor(room)], config_subentry_id=room.id
        )


class SeancePhaseSensor(RoomEntity, SensorEntity):
    """What the séance is doing right now."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PHASES
    _attr_icon = "mdi:crystal-ball"

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "seance_phase")

    @property
    def native_value(self) -> str:
        """Current phase."""
        return self.room.phase

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Details of the current step."""
        attrs: dict[str, Any] = {}
        if (d := self.room.decision) is not None:
            attrs["valve"] = d.valve
            attrs["reason"] = str(d.reason)
        planner = self.room.planner
        if planner is not None:
            attrs["back_by"] = planner.settings.back_by.isoformat()
            attrs["recovery_starts"] = planner.recovery_start.isoformat()
            if (step := planner.current_step) is not None:
                attrs["step_until"] = step.until.isoformat()
        return attrs


class SeanceMinutesSensor(RoomEntity, SensorEntity):
    """How much séance data this room has collected (this Home Assistant run)."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:database-clock"

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "seance_minutes")

    @property
    def native_value(self) -> int:
        """Minutes of séance data."""
        return self.room.seance_minutes
