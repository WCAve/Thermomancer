"""Status sensors per room."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from . import ThermomancerConfigEntry
from .entity import RoomEntity

PHASES = ["off", "scheduled", "experimenting", "recovering", "finished"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThermomancerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add status sensors for every room."""
    for room in entry.runtime_data.rooms.values():
        async_add_entities(
            [
                ValvePositionSensor(room),
                SeancePhaseSensor(room),
                SeanceMinutesSensor(room),
                ConfidenceSensor(room),
                HeatLossSensor(room),
                OutdoorTimeConstantSensor(room),
                WarmupSensor(room),
                ForecastSensor(room, 1),
                ForecastSensor(room, 3),
                ShadowErrorSensor(room),
            ],
            config_subentry_id=room.id,
        )


class ValvePositionSensor(RoomEntity, SensorEntity):
    """How far the valve is open, while Thermomancer holds the TRV.

    With both degree entities the TRV's opening degree is held at 100% and the valve is
    steered with the closing degree, so neither number shows the position on its own.
    Unknown while the TRV regulates by itself (Learn only, or not yet taken over).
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
            attrs["extended"] = planner.extended
            attrs["still_missing_hours"] = planner.remaining
            attrs["test"] = str(planner.test)
            if (guide := planner.guidance) is not None:
                attrs["guide_reason"] = guide.reason
                attrs["guide_until"] = guide.until.isoformat()
        elif self.room.seance_planned and self.room.seance_start is not None:
            attrs["starts"] = self.room.seance_start.isoformat()
            if self.room.back_by is not None:
                attrs["back_by"] = self.room.back_by.isoformat()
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


class ConfidenceSensor(RoomEntity, SensorEntity):
    """How much the room model can be trusted, with the evidence as attributes."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:brain"

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "model_confidence")

    @property
    def native_value(self) -> int | None:
        """0..100, or unknown before the first fit."""
        return self.room.model.confidence if self.room.model is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Validation numbers and the fitted coefficients."""
        fit = self.room.model
        if fit is None:
            return {}
        lead = self.room.learned_recovery_lead
        return {
            "status": fit.status,
            "gate_passed": fit.gate_passed,
            "learning_hours": fit.learning_hours,
            "seance_hours": fit.seance_hours,
            "control_hours": fit.control_hours,
            "coverage_hours": fit.coverage,
            "seance_suggestion": self.room.seance_suggestion,
            "recorded_hours": fit.total_hours,
            "error_1h": fit.rmse_1h,
            "error_3h": fit.rmse_3h,
            "persistence_error_1h": fit.persistence_1h,
            "persistence_error_3h": fit.persistence_3h,
            "forecasts_checked": fit.forecasts,
            "learned_reheat_minutes": int(lead.total_seconds() // 60) if lead else None,
            "fitted_at": fit.fitted_at,
            **{f"coefficient_{k}": v for k, v in fit.coefficients.items()},
        }


class _ModelValueSensor(RoomEntity, SensorEntity):
    """A number derived from the room model; unknown until the model has one."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC


class HeatLossSensor(_ModelValueSensor):
    """Heat lost to outside per degree of difference (needs a heat source with watts)."""

    _attr_native_unit_of_measurement = f"{UnitOfPower.WATT}/°C"
    _attr_icon = "mdi:home-thermometer-outline"
    _attr_suggested_display_precision = 0

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "heat_loss")

    @property
    def native_value(self) -> float | None:
        """W/°C."""
        fit = self.room.model
        return fit.heat_loss_w_per_k if fit is not None and fit.usable else None


class OutdoorTimeConstantSensor(_ModelValueSensor):
    """How quickly the room drifts toward the outdoor temperature."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_icon = "mdi:timer-sand"
    _attr_suggested_display_precision = 1

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "cooling_time_constant")

    @property
    def native_value(self) -> float | None:
        """Hours."""
        fit = self.room.model
        return fit.outdoor_time_constant_h if fit is not None and fit.usable else None


class WarmupSensor(RoomEntity, SensorEntity):
    """Predicted time to reach the return temperature from now, valve fully open."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_icon = "mdi:radiator"

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "warmup_time")

    @property
    def native_value(self) -> int | None:
        """Minutes, or unknown without a model or when out of reach."""
        return self.room.warmup_minutes


class ForecastSensor(RoomEntity, SensorEntity):
    """Room temperature the model expects in 1 or 3 hours.

    Under heating control: with the control doing what it will do (the plan, or the PI
    controller). Otherwise: with the current heating effort held.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:crystal-ball"

    def __init__(self, room, hours: int) -> None:
        """Create the sensor."""
        super().__init__(room, f"forecast_{hours}h")
        self._hours = hours

    @property
    def native_value(self) -> float | None:
        """Predicted °C."""
        value = self.room.forecast_1h if self._hours == 1 else self.room.forecast_3h
        return round(value, 2) if value is not None else None


class ShadowErrorSensor(RoomEntity, SensorEntity):
    """Rolling 7-day error of 3-hour predictions against what really happened."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE_DELTA
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:target"

    def __init__(self, room) -> None:
        """Create the sensor."""
        super().__init__(room, "shadow_error")

    @property
    def native_value(self) -> float | None:
        """°C, root mean square over 7 days."""
        return self.room.shadow.stats().rmse_3h

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The other scores and the gate."""
        stats = self.room.shadow.stats()
        return {
            "error_1h": stats.rmse_1h,
            "persistence_error_1h": stats.persistence_1h,
            "persistence_error_3h": stats.persistence_3h,
            "scored_1h": stats.scored_1h,
            "scored_3h": stats.scored_3h,
            "days_scored": stats.days,
            "shadow_passed": stats.passed,
        }
