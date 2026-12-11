"""Config flow for Thermomancer."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN, NAME


class ThermomancerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup of Thermomancer.

    There is one Thermomancer entry per Home Assistant instance. Rooms will be
    added to it later as config subentries.
    """

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm setup."""
        if user_input is not None:
            return self.async_create_entry(title=NAME, data={})
        return self.async_show_form(step_id="user")
