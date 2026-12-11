"""Thermomancer: a self-learning thermostat for Home Assistant.

Phase 0 skeleton. The integration loads and unloads cleanly but does not
create entities or touch any valve yet. Rooms, the thermal model and the
controller arrive in later phases (see the build plan).
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

type ThermomancerConfigEntry = ConfigEntry[None]


async def async_setup_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> bool:
    """Set up Thermomancer from a config entry."""
    _LOGGER.debug("Setting up Thermomancer entry %s", entry.entry_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ThermomancerConfigEntry) -> bool:
    """Unload a Thermomancer config entry."""
    _LOGGER.debug("Unloading Thermomancer entry %s", entry.entry_id)
    return True
