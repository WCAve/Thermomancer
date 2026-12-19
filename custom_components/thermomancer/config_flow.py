"""Config flow for Thermomancer: one hub entry, one subentry per room."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_AIRCO,
    CONF_AIRCO_DEFROST,
    CONF_AIRCO_FREQUENCY,
    CONF_AIRCO_POWER,
    CONF_COMFORT_MAX,
    CONF_COMFORT_MIN,
    CONF_COMFORT_TEMPERATURE,
    CONF_ECO_TEMPERATURE,
    CONF_EXTRA_SENSORS,
    CONF_HEAT_SOURCES,
    CONF_HUMIDITY_SENSOR,
    CONF_INSIDE_DOORS,
    CONF_KEEP_DAYS,
    CONF_LEARN_ONLY,
    CONF_NAME,
    CONF_OUTDOOR_SENSOR,
    CONF_RECOVERY_LEAD,
    CONF_RETURN_TEMPERATURE,
    CONF_SENSOR_WEIGHTS,
    CONF_SUPPLY_SENSOR,
    CONF_TEMPERATURE_SENSOR,
    CONF_TRV,
    CONF_USE_MODEL,
    CONF_USE_SCHEDULE,
    CONF_VALVE_CLOSING,
    CONF_VALVE_OPENING,
    CONF_WINDOW_DETECTION,
    CONF_WINDOW_SENSORS,
    DEFAULT_COMFORT_MAX,
    DEFAULT_COMFORT_MIN,
    DEFAULT_COMFORT_TEMPERATURE,
    DEFAULT_ECO_TEMPERATURE,
    DEFAULT_KEEP_DAYS,
    DEFAULT_RECOVERY_LEAD,
    DEFAULT_RETURN_TEMPERATURE,
    DOMAIN,
    FROST_PROTECTION,
    HARD_MAX_TEMPERATURE,
    KEEP_DAYS_OPTIONS,
    NAME,
    SUBENTRY_ROOM,
)
from .sensors import WeightsError, parse_weights


def _hub_schema(defaults: dict[str, Any]) -> vol.Schema:
    key = (
        vol.Optional(CONF_OUTDOOR_SENSOR, default=defaults[CONF_OUTDOOR_SENSOR])
        if defaults.get(CONF_OUTDOOR_SENSOR)
        else vol.Optional(CONF_OUTDOOR_SENSOR)
    )
    keep = str(defaults.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS))
    return vol.Schema(
        {
            key: selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            _opt(CONF_SUPPLY_SENSOR, defaults): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            vol.Required(CONF_KEEP_DAYS, default=keep): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(KEEP_DAYS_OPTIONS),
                    translation_key=CONF_KEEP_DAYS,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _temp(min_: float, max_: float) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=min_,
            max=max_,
            step=0.5,
            unit_of_measurement="°C",
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _opt(key: str, defaults: dict[str, Any]) -> vol.Optional:
    """Optional field that keeps its current value when reconfiguring."""
    if defaults.get(key) not in (None, [], ""):
        return vol.Optional(key, description={"suggested_value": defaults[key]})
    return vol.Optional(key)


def _room_schema(d: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=d.get(CONF_NAME, vol.UNDEFINED)): str,
            vol.Required(
                CONF_TEMPERATURE_SENSOR, default=d.get(CONF_TEMPERATURE_SENSOR, vol.UNDEFINED)
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            _opt(CONF_EXTRA_SENSORS, d): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain="sensor", device_class="temperature", multiple=True, reorder=True
                )
            ),
            _opt(CONF_SENSOR_WEIGHTS, d): str,
            vol.Required(CONF_TRV, default=d.get(CONF_TRV, vol.UNDEFINED)): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate")
            ),
            vol.Required(
                CONF_VALVE_OPENING, default=d.get(CONF_VALVE_OPENING, vol.UNDEFINED)
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="number")),
            _opt(CONF_VALVE_CLOSING, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="number")
            ),
            _opt(CONF_HEAT_SOURCES, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="power", multiple=True)
            ),
            _opt(CONF_AIRCO, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate")
            ),
            _opt(CONF_AIRCO_FREQUENCY, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            _opt(CONF_AIRCO_POWER, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="power")
            ),
            _opt(CONF_AIRCO_DEFROST, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor")
            ),
            _opt(CONF_WINDOW_SENSORS, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor", multiple=True)
            ),
            _opt(CONF_INSIDE_DOORS, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor", multiple=True)
            ),
            _opt(CONF_HUMIDITY_SENSOR, d): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="humidity")
            ),
            vol.Required(
                CONF_WINDOW_DETECTION, default=d.get(CONF_WINDOW_DETECTION, True)
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_COMFORT_MIN, default=d.get(CONF_COMFORT_MIN, DEFAULT_COMFORT_MIN)
            ): _temp(FROST_PROTECTION, 22),
            vol.Required(
                CONF_COMFORT_MAX, default=d.get(CONF_COMFORT_MAX, DEFAULT_COMFORT_MAX)
            ): _temp(18, HARD_MAX_TEMPERATURE),
            vol.Required(
                CONF_RETURN_TEMPERATURE,
                default=d.get(CONF_RETURN_TEMPERATURE, DEFAULT_RETURN_TEMPERATURE),
            ): _temp(FROST_PROTECTION, HARD_MAX_TEMPERATURE),
            vol.Required(
                CONF_RECOVERY_LEAD, default=d.get(CONF_RECOVERY_LEAD, DEFAULT_RECOVERY_LEAD)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=30,
                    max=600,
                    step=15,
                    unit_of_measurement="min",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_COMFORT_TEMPERATURE,
                default=d.get(CONF_COMFORT_TEMPERATURE, DEFAULT_COMFORT_TEMPERATURE),
            ): _temp(FROST_PROTECTION, HARD_MAX_TEMPERATURE),
            vol.Required(
                CONF_ECO_TEMPERATURE, default=d.get(CONF_ECO_TEMPERATURE, DEFAULT_ECO_TEMPERATURE)
            ): _temp(FROST_PROTECTION, HARD_MAX_TEMPERATURE),
            vol.Required(
                CONF_USE_SCHEDULE, default=d.get(CONF_USE_SCHEDULE, False)
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_USE_MODEL, default=d.get(CONF_USE_MODEL, True)
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_LEARN_ONLY, default=d.get(CONF_LEARN_ONLY, False)
            ): selector.BooleanSelector(),
        }
    )


def _room_sensors(data: dict[str, Any]) -> list[str]:
    """The room's temperature sensors: the main one first, then the others in order."""
    main = data[CONF_TEMPERATURE_SENSOR]
    return [main] + [s for s in data.get(CONF_EXTRA_SENSORS) or [] if s != main]


def _validate_room(data: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    try:
        parse_weights(data.get(CONF_SENSOR_WEIGHTS), _room_sensors(data))
    except WeightsError:
        errors[CONF_SENSOR_WEIGHTS] = "weights"
    if data[CONF_COMFORT_MIN] >= data[CONF_COMFORT_MAX]:
        errors["base"] = "comfort_band"
    elif not data[CONF_COMFORT_MIN] <= data[CONF_RETURN_TEMPERATURE] <= data[CONF_COMFORT_MAX]:
        errors[CONF_RETURN_TEMPERATURE] = "return_outside_band"
    else:
        for key in (CONF_COMFORT_TEMPERATURE, CONF_ECO_TEMPERATURE):
            value = data.get(key)
            if value is not None and not data[CONF_COMFORT_MIN] <= value <= data[CONF_COMFORT_MAX]:
                errors[key] = "preset_outside_band"
    return errors


class ThermomancerConfigFlow(ConfigFlow, domain=DOMAIN):
    """One Thermomancer entry per Home Assistant instance; rooms are subentries."""

    VERSION = 1
    MINOR_VERSION = 2

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Rooms can be added to the entry."""
        return {SUBENTRY_ROOM: RoomSubentryFlow}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Set up the hub."""
        if user_input is not None:
            return self.async_create_entry(title=NAME, data=user_input)
        return self.async_show_form(step_id="user", data_schema=_hub_schema({}))

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change hub settings."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            return self.async_update_reload_and_abort(entry, data=user_input)
        return self.async_show_form(
            step_id="reconfigure", data_schema=_hub_schema(dict(entry.data))
        )


class RoomSubentryFlow(ConfigSubentryFlow):
    """Add or change a room."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a room."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_room(user_input)
            if not errors:
                return self.async_create_entry(title=user_input[CONF_NAME], data=user_input)
        return self.async_show_form(
            step_id="user", data_schema=_room_schema(user_input or {}), errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a room."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_room(user_input)
            if not errors:
                return self.async_update_and_abort(
                    self._get_entry(), subentry, title=user_input[CONF_NAME], data=user_input
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_room_schema(user_input or dict(subentry.data)),
            errors=errors,
        )
