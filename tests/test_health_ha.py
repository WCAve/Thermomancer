"""Integration tests: Repairs issues per room."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.const import DOMAIN
from custom_components.thermomancer.model import ModelFit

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


async def test_drift_issue_and_notification(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    room.model = ModelFit(coefficients={"a": 0.1}, status="fitted", rmse_3h=0.15)
    base = dt_util.now().timestamp()
    for i in range(60):
        room.shadow.errors.append((base - 3600 + i * 60, 36, 21.6, 21.0, 21.5))  # 0.6 °C off
    await tick(hass, freezer)
    reg = ir.async_get(hass)
    issue = reg.async_get_issue(DOMAIN, f"model_drift_{room_id}")
    assert issue is not None
    assert issue.translation_placeholders["error"] == "0.60"
    assert f"thermomancer_{room_id}_drift" in hass.data["persistent_notification"]


async def test_unload_clears_issues(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    hass.states.async_set("sensor.room_temp", "unavailable")
    await tick(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"sensor_stale_{room_id}") is None
