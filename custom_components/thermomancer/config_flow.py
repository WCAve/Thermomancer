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
    CONF_HEAT_SOURCES,
    CONF_HUMIDITY_SENSOR,
    CONF_INSIDE_DOORS,
    CONF_KEEP_DAYS,
    CONF_NAME,
    CONF_OUTDOOR_SENSOR,
    CONF_TEMPERATURE_SENSOR,
    CONF_TRV,
    CONF_VALVE_CLOSING,
    CONF_VALVE_OPENING,
    CONF_WINDOW_SENSORS,
    DEFAULT_KEEP_DAYS,
    DOMAIN,
    KEEP_DAYS_OPTIONS,
    NAME,
    SUBENTRY_ROOM,
)
from .settings import SETTINGS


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
            vol.Required(CONF_KEEP_DAYS, default=keep): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(KEEP_DAYS_OPTIONS),
                    translation_key=CONF_KEEP_DAYS,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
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
        }
    )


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
        if user_input is not None:
            return self.async_create_entry(title=user_input[CONF_NAME], data=user_input)
        return self.async_show_form(step_id="user", data_schema=_room_schema({}))

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a room's devices; its settings (the entities) stay as they are."""
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            kept = {k: v for k, v in subentry.data.items() if k in SETTINGS}
            return self.async_update_and_abort(
                self._get_entry(), subentry, title=user_input[CONF_NAME], data=kept | user_input
            )
        return self.async_show_form(
            step_id="reconfigure", data_schema=_room_schema(dict(subentry.data))
        )
