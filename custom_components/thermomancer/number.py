"""The room settings that are a number."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ThermomancerConfigEntry
from .entity import RoomEntity
from .settings import NUMBERS, number


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add every room's number settings."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities(
            [SettingNumber(room, key) for key in NUMBERS], config_subentry_id=room.id
        )


class SettingNumber(RoomEntity, NumberEntity):
    """One number setting of a room."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX

    def __init__(self, room, key: str) -> None:
        """Create the entity."""
        super().__init__(room, key)
        self._key = key
        spec = NUMBERS[key]
        self._attr_native_min_value = spec.low
        self._attr_native_max_value = spec.high
        self._attr_native_step = spec.step
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_icon = spec.icon
        if spec.unit == UnitOfTemperature.CELSIUS:
            self._attr_device_class = NumberDeviceClass.TEMPERATURE

    @property
    def native_value(self) -> float:
        """The value in use."""
        return number(self.room.settings, self._key)

    async def async_set_native_value(self, value: float) -> None:
        """Change it."""
        self.room.change_setting(self._key, value)
