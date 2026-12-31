"""The room thermostat: one per room."""

from __future__ import annotations

import math
from typing import Any

import voluptuous as vol
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from . import ThermomancerConfigEntry
from .const import DOMAIN
from .controller import PRESETS, Schedule, ScheduleEntry
from .entity import RoomEntity

SERVICE_SET_SCHEDULE = "set_schedule"
ATTR_SCHEDULE = "schedule"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a thermostat for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities([RoomThermostat(room)], config_subentry_id=room.id)

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SET_SCHEDULE,
        {vol.Required(ATTR_SCHEDULE): vol.All(cv.ensure_list, [dict])},
        "async_set_schedule",
    )


# Home Assistant 2026.12 renamed the temperature properties to native_*; support both.
_NATIVE = hasattr(ClimateEntity, "native_target_temperature")


class RoomThermostat(RoomEntity, ClimateEntity):
    """Follows the room's weekly schedule; drives the valve only when allowed.

    Off doesn't switch anything off: it holds the room at its lowest comfort
    temperature, and Heat goes back to the schedule.
    """

    _attr_name = None
    _attr_target_temperature_step = 0.5
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, room) -> None:
        """Create the thermostat."""
        super().__init__(room, "thermostat")
        self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
        self._attr_preset_modes = list(PRESETS)
        if _NATIVE:
            self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        else:
            self._attr_temperature_unit = UnitOfTemperature.CELSIUS

    @callback
    def async_write_ha_state(self) -> None:
        """Take the room's limits along: they are settings that can change any time."""
        self._attr_min_temp = self.room.comfort_min
        self._attr_max_temp = self.room.comfort_max
        super().async_write_ha_state()

    @property
    def hvac_mode(self) -> HVACMode:
        """Heat follows the schedule; off holds the lowest comfort temperature."""
        return HVACMode.HEAT if self.room.hvac_on else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction:
        """What the valve is doing."""
        room = self.room
        if not room.control_active:
            return HVACAction.OFF
        # An opening the valve always keeps isn't heating.
        heating = (room.last_written or 0) > room.valve_idle
        return HVACAction.HEATING if heating else HVACAction.IDLE

    def _room_temperature(self) -> float | None:
        # Show the sensor as it is now, so the card has a room temperature right after a
        # restart or reload instead of waiting for the room's first one-minute tick.
        state = self.hass.states.get(self.room.temperature_sensor) if self.hass else None
        if state is not None:
            try:
                value = float(state.state)
            except ValueError:
                value = None
            if value is not None and math.isfinite(value):
                return value
        r = self.room.readings
        return r.t_room if r is not None else None

    async def async_added_to_hass(self) -> None:
        """Also follow the room sensor, so the room temperature updates at once."""
        await super().async_added_to_hass()

        @callback
        def _sensor_changed(_event: Event[EventStateChangedData]) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self.room.temperature_sensor], _sensor_changed
            )
        )

    if _NATIVE:

        @property
        def native_current_temperature(self) -> float | None:
            """Room temperature."""
            return self._room_temperature()

        @property
        def native_target_temperature(self) -> float:
            """Off, override or schedule target."""
            return self.room.current_target

    else:

        @property
        def current_temperature(self) -> float | None:
            """Room temperature."""
            return self._room_temperature()

        @property
        def target_temperature(self) -> float:
            """Off, override or schedule target."""
            return self.room.current_target

    @property
    def preset_mode(self) -> str | None:
        """The schedule's preset now (none during a manual override)."""
        return self.room.current_preset

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """How control is doing."""
        room = self.room
        next_change = room.next_change(dt_util.now())
        return {
            "control_stopped": room.control_stopped,
            "control_active": room.control_active,
            "blocked_reason": room.control_blocked(),
            "valve": room.last_written,
            "safety_rule": room.safety_rule,
            "preheating": room.preheating,
            "measuring_dead_band": room.dead_band_test is not None,
            "override_until": room.override_until.isoformat() if room.override_until else None,
            "next_change": next_change.isoformat() if next_change else None,
            "use_schedule": room.use_schedule,
            "schedule": [e.as_dict() for e in room.schedule.entries] if room.use_schedule else [],
        }

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Heat, or off: hold the lowest comfort temperature. The TRV is never switched off."""
        await self.room.async_set_hvac(hvac_mode == HVACMode.HEAT)

    async def async_turn_on(self) -> None:
        """Heat."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        """Off: hold the minimum."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Hold a temperature (with a schedule: until its next change); Off becomes Heat."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self._heat_at(float(temperature))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Hold a preset's temperature (with a schedule: until its next change)."""
        await self._heat_at(self.room.presets[preset_mode], preset_mode)

    async def _heat_at(self, temperature: float, preset: str | None = None) -> None:
        room = self.room
        if not room.hvac_on:
            if not room.learn_only:
                await self.async_set_hvac_mode(HVACMode.HEAT)
            else:
                room.hvac_on = True
        room.set_override(temperature, preset)

    async def async_set_schedule(self, schedule: list[dict[str, Any]]) -> None:
        """Replace the weekly schedule (only for a room that follows one)."""
        if not self.room.use_schedule:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="schedule_disabled",
                translation_placeholders={"room": self.room.name},
            )
        try:
            entries = [ScheduleEntry.from_dict(e) for e in schedule]
        except (KeyError, ValueError) as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_schedule",
                translation_placeholders={"error": str(err)},
            ) from err
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_schedule",
                translation_placeholders={"error": "the schedule is empty"},
            )
        self.room.set_schedule(Schedule(entries))
