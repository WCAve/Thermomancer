"""Integration tests: Repairs issues per room."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.thermomancer.const import DOMAIN

from .test_room import setup, tick


async def test_stale_sensor_issue_opens_and_clears(hass: HomeAssistant, freezer) -> None:
    _, room_id, _ = await setup(hass)
    reg = ir.async_get(hass)
    hass.states.async_set("sensor.room_temp", "unavailable")
    await tick(hass, freezer)
    issue = reg.async_get_issue(DOMAIN, f"sensor_stale_{room_id}")
    assert issue is not None
    assert issue.translation_placeholders == {"room": "Woonkamer"}
    hass.states.async_set("sensor.room_temp", "20.5")
    await tick(hass, freezer)
    assert reg.async_get_issue(DOMAIN, f"sensor_stale_{room_id}") is None


async def test_trv_issue_after_30_minutes(hass: HomeAssistant, freezer) -> None:
    _, room_id, _ = await setup(hass)
    reg = ir.async_get(hass)
    hass.states.async_set("climate.trv", "unavailable")
    await tick(hass, freezer, 20)
    assert reg.async_get_issue(DOMAIN, f"trv_unavailable_{room_id}") is None
    await tick(hass, freezer, 15)
    assert reg.async_get_issue(DOMAIN, f"trv_unavailable_{room_id}") is not None


async def test_unload_clears_issues(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    hass.states.async_set("sensor.room_temp", "unavailable")
    await tick(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"sensor_stale_{room_id}") is None
