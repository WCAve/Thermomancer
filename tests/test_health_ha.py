"""Integration tests: Repairs issues per room."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.const import DOMAIN
from custom_components.thermomancer.model import ModelFit
from custom_components.thermomancer.repairs import async_create_fix_flow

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
    room.model = ModelFit(coefficients={"a": 0.1, "e": 10.0}, status="fitted", rmse_3h=0.15)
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


async def _drifted(hass: HomeAssistant, freezer):
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    room.model = ModelFit(coefficients={"a": 0.1, "e": 10.0}, status="fitted", rmse_3h=0.15)
    base = dt_util.now().timestamp()
    for i in range(60):
        room.shadow.errors.append((base - 3600 + i * 60, 36, 21.6, 21.0, 21.5))
    await tick(hass, freezer)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"model_drift_{room_id}")
    assert issue is not None and issue.is_fixable
    flow = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    flow.hass = hass
    return room, room_id, flow


async def test_drift_fix_switches_back_to_pi(hass: HomeAssistant, freezer) -> None:
    room, room_id, flow = await _drifted(hass, freezer)
    room.controller_kind = "planner"  # as if the planner were in charge
    menu = await flow.async_step_init()
    assert menu["type"] == "menu"
    assert menu["menu_options"] == ["back_to_pi", "reset_model"]
    assert menu["description_placeholders"]["error"] == "0.60"
    model = room.model

    done = await flow.async_step_back_to_pi()
    await hass.async_block_till_done()
    assert done["type"] == "create_entry"
    # The model stays and keeps learning; the planner has to earn its week again.
    assert room.model is model
    assert not room.shadow.errors
    assert not room.shadow_passed
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"model_drift_{room_id}") is None
    await tick(hass, freezer, 6)
    assert room.controller_kind == "pi"


async def test_drift_fix_can_reset_the_model(hass: HomeAssistant, freezer) -> None:
    room, room_id, flow = await _drifted(hass, freezer)
    menu = await flow.async_step_init()
    # Already on PI: only resetting makes sense.
    assert menu["menu_options"] == ["reset_model"]
    done = await flow.async_step_reset_model()
    assert done["type"] == "create_entry"
    assert room.model is None
    assert room.learn_since > 0
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"model_drift_{room_id}") is None


async def test_drift_does_not_change_control_by_itself(hass: HomeAssistant, freezer) -> None:
    room, _, _ = await _drifted(hass, freezer)
    room.controller_kind = "planner"
    errors = len(room.shadow.errors)
    await tick(hass, freezer)
    assert len(room.shadow.errors) >= errors  # scores kept: nothing reset without the user


async def test_drift_ignores_forecasts_from_before_a_new_model(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    room.model = ModelFit(coefficients={"a": 0.1, "e": 10.0}, status="fitted", rmse_3h=0.15)
    base = dt_util.now().timestamp()
    for i in range(60):
        room.shadow.errors.append((base - 3600 + i * 60, 36, 21.6, 21.0, 21.5))
    room.drift_since = base
    await tick(hass, freezer)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"model_drift_{room_id}") is None


async def test_a_new_version_starts_the_drift_check_afresh(
    hass: HomeAssistant, hass_storage
) -> None:
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.thermomancer.const import SUBENTRY_ROOM

    from .test_room import ROOM_DATA, FakeHome

    FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Thermomancer",
        minor_version=2,
        data={"outdoor_sensor": "sensor.outdoor"},
        subentries_data=[{"data": ROOM_DATA, "subentry_type": SUBENTRY_ROOM, "title": "Woonkamer"}],
    )
    entry.add_to_hass(hass)
    room_id = next(iter(entry.subentries))
    hass_storage[f"{DOMAIN}.{entry.entry_id}.state"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.state",
        "data": {room_id: {"format": 2, "version": "0.0.1", "drift_since": 5.0}},
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    room = entry.runtime_data.rooms[room_id]
    assert room.drift_since > dt_util.now().timestamp() - 60
