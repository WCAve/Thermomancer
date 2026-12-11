"""Serve the bundled card and panel, and register them with Home Assistant's frontend."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from ..const import DOMAIN

URL_BASE = "/thermomancer_static"
PANEL_URL = "thermomancer"
CARD = "thermomancer-card.js"
THERMOSTAT_CARD = "thermomancer-thermostat-card.js"
PANEL = "thermomancer-panel.js"
_REGISTERED = f"{DOMAIN}_frontend_registered"


async def async_setup_frontend(hass: HomeAssistant, version: str) -> None:
    """Serve the files once per run, add the card, and show the sidebar panel."""
    if not hass.data.get(_REGISTERED):
        if hass.http is not None:
            await hass.http.async_register_static_paths(
                [StaticPathConfig(URL_BASE, str(Path(__file__).parent), cache_headers=False)]
            )
        if "frontend" in hass.config.components:
            from homeassistant.components.frontend import add_extra_js_url

            for card in (CARD, THERMOSTAT_CARD):
                add_extra_js_url(hass, f"{URL_BASE}/{card}?v={version}")
        hass.data[_REGISTERED] = True

    if "frontend" in hass.config.components:
        from homeassistant.components import panel_custom

        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_URL,
            webcomponent_name="thermomancer-panel",
            sidebar_title="Thermomancer",
            sidebar_icon="mdi:crystal-ball",
            module_url=f"{URL_BASE}/{PANEL}?v={version}",
            require_admin=False,
        )


def async_remove_frontend(hass: HomeAssistant) -> None:
    """Take the panel out of the sidebar (the files stay served until restart)."""
    if "frontend" in hass.config.components:
        from homeassistant.components.frontend import async_remove_panel

        async_remove_panel(hass, PANEL_URL, warn_if_unknown=False)
