"""Comfort control: one thermostat per room."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import ThermomancerConfigEntry
from .const import DOMAIN
from .controller import PRESETS, Schedule, ScheduleEntry
from .entity import RoomEntity

SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_RESET_MODEL = "reset_model"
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
    platform.async_register_entity_service(SERVICE_RESET_MODEL, None, "async_reset_model")


class RoomThermostat(RoomEntity, ClimateEntity):
    """Follows the room's weekly schedule; drives the valve only when allowed."""

    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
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
        self._attr_min_temp = room.comfort_min
        self._attr_max_temp = room.comfort_max

    @property
    def hvac_mode(self) -> HVACMode:
        """Heat when comfort control is switched on."""
        return HVACMode.HEAT if self.room.hvac_on else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction:
        """What the valve is doing."""
        if not self.room.control_active:
            return HVACAction.OFF if not self.room.hvac_on else HVACAction.IDLE
        written = self.room.last_written
        return HVACAction.HEATING if written else HVACAction.IDLE

    @property
    def current_temperature(self) -> float | None:
        """Room temperature."""
        r = self.room.readings
        return r.t_room if r is not None else None

    @property
    def target_temperature(self) -> float:
        """Override or schedule target."""
        return self.room.current_target

    @property
    def preset_mode(self) -> str | None:
        """The schedule's preset now (none during a manual override)."""
        return self.room.current_preset

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """How control is doing."""
        room = self.room
        p = room.control_plan
        next_change = room.schedule.next_change(dt_util.now())
        return {
            "control_active": room.control_active,
            "blocked_reason": room.control_blocked(),
            "controller": room.controller_kind,
            "valve": room.last_written,
            "safety_rule": room.safety_rule,
            "planned_valve": [round(100 * b) for b in p.blocks] if p else None,
            "planned_temperature": [round(t, 2) for t in p.temperatures[5::6]] if p else None,
            "override_until": room.override_until.isoformat() if room.override_until else None,
            "next_change": next_change.isoformat() if next_change else None,
            "schedule": [e.as_dict() for e in room.schedule.entries],
        }

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Switch comfort control on or off."""
        try:
            await self.room.async_set_hvac(hvac_mode == HVACMode.HEAT)
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=str(err)
            ) from err

    async def async_turn_on(self) -> None:
        """Comfort control on."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        """Comfort control off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Hold a temperature until the next schedule change."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            self.room.set_override(float(temperature))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Hold a preset's temperature until the next schedule change."""
        self.room.set_override(self.room.presets[preset_mode])

    async def async_set_schedule(self, schedule: list[dict[str, Any]]) -> None:
        """Replace the weekly schedule."""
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

    async def async_reset_model(self) -> None:
        """Forget the learned model; learn again from new data only."""
        await self.room.async_reset_model(dt_util.now())
