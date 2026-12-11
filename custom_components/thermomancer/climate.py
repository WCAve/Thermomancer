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


# Home Assistant 2026.12 renamed the temperature properties to native_*; support both.
_NATIVE = hasattr(ClimateEntity, "native_target_temperature")


class RoomThermostat(RoomEntity, ClimateEntity):
    """Follows the room's weekly schedule; drives the valve only when allowed.

    Off doesn't switch anything off: it holds the room at its lowest comfort
    temperature, and Heat brings back the previous target.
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
        self._attr_min_temp = room.comfort_min
        self._attr_max_temp = room.comfort_max
        if _NATIVE:
            self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        else:
            self._attr_temperature_unit = UnitOfTemperature.CELSIUS

    @property
    def hvac_mode(self) -> HVACMode:
        """Heat follows the schedule; off holds the lowest comfort temperature."""
        return HVACMode.HEAT if self.room.hvac_on else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction:
        """What the valve is doing."""
        room = self.room
        if room.seance_active:
            return HVACAction.HEATING if room.last_written else HVACAction.IDLE
        if not room.control_active:
            return HVACAction.OFF
        return HVACAction.HEATING if room.last_written else HVACAction.IDLE

    def _room_temperature(self) -> float | None:
        r = self.room.readings
        return r.t_room if r is not None else None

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
        p = room.control_plan
        next_change = room.schedule.next_change(dt_util.now())
        decision = room.decision
        return {
            "seance_active": room.seance_active,
            "seance_phase": decision.phase.value if room.seance_active and decision else None,
            "seance_until": room.back_by.isoformat()
            if room.seance_active and room.back_by
            else None,
            "resume_target": room.resume_target,
            "control_stopped": room.control_stopped,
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
        """Heat, or off: hold the lowest comfort temperature. The TRV is never switched off."""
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
        """Hold a temperature until the next schedule change; switches Off to Heat."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self._heat_at(float(temperature))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Hold a preset's temperature until the next schedule change; switches Off to Heat."""
        await self._heat_at(self.room.presets[preset_mode])

    async def _heat_at(self, temperature: float) -> None:
        room = self.room
        if not room.hvac_on:
            room.resume_target = None
            if room.control_enabled:
                await self.async_set_hvac_mode(HVACMode.HEAT)
            else:
                room.hvac_on = True
        room.set_override(temperature)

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
