"""Integration tests: planning a séance ahead, and séances aimed at missing data."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.const import DOMAIN
from custom_components.thermomancer.model import ModelFit

from .test_room import setup, tick

CLIMATE = "climate.woonkamer"


async def _plan(hass: HomeAssistant, start, end) -> None:
    data = {"entity_id": CLIMATE, "end": end}
    if start is not None:
        data["start"] = start
    await hass.services.async_call(DOMAIN, "plan_seance", data, blocking=True)
    await hass.async_block_till_done()


async def test_a_planned_seance_starts_by_itself(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    now = dt_util.now()
    await _plan(hass, now + timedelta(hours=1), now + timedelta(hours=8))
    assert room.seance_planned and not room.seance_active
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "scheduled"
    assert hass.states.get("switch.woonkamer_seance").state == "on"
    attrs = hass.states.get(CLIMATE).attributes
    assert attrs["seance_planned_start"] is not None
    assert home.calls == []  # nothing touched before the start

    await tick(hass, freezer, 59)
    assert not room.seance_active
    hass.states.async_set("sensor.room_temp", "20.1")  # it keeps reporting meanwhile
    await tick(hass, freezer, 2)
    assert room.seance_active
    assert not room.seance_planned
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "experimenting"
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0


async def test_a_plan_with_a_past_start_starts_now(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await _plan(hass, None, dt_util.now() + timedelta(hours=6))
    assert room.seance_active
    assert not room.seance_planned


async def test_a_plan_that_doesnt_fit_is_refused(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    start = dt_util.now() + timedelta(hours=2)
    # 3 hours of reheat plus 30 minutes of experiments don't fit in 3 hours.
    with pytest.raises(ServiceValidationError):
        await _plan(hass, start, start + timedelta(hours=3))
    assert not room.seance_planned
    with pytest.raises(ServiceValidationError):
        await _plan(hass, start, start - timedelta(hours=1))
    assert not room.seance_planned


async def test_a_planned_seance_can_be_cancelled(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    now = dt_util.now()
    await _plan(hass, now + timedelta(minutes=30), now + timedelta(hours=8))
    await hass.services.async_call(DOMAIN, "cancel_seance", {"entity_id": CLIMATE}, blocking=True)
    assert not room.seance_planned
    await tick(hass, freezer, 40)
    assert not room.seance_active
    assert home.calls == []


async def test_the_switch_cancels_a_plan(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    now = dt_util.now()
    await _plan(hass, now + timedelta(minutes=30), now + timedelta(hours=8))
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    assert not room.seance_planned
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "off"


async def test_the_entities_plan_a_seance_too(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    now = dt_util.now()
    for entity, value in (
        ("datetime.woonkamer_seance_start", now + timedelta(minutes=20)),
        ("datetime.woonkamer_seance_back_by", now + timedelta(hours=7)),
    ):
        await hass.services.async_call(
            "datetime", "set_value", {"entity_id": entity, "datetime": value}, blocking=True
        )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    assert room.seance_planned
    await tick(hass, freezer, 21)
    assert room.seance_active


async def test_a_planned_seance_survives_a_restart(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    now = dt_util.now()
    await _plan(hass, now + timedelta(hours=1), now + timedelta(hours=8))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    room = entry.runtime_data.rooms[room_id]
    assert room.seance_planned
    assert room.seance_start is not None
    await tick(hass, freezer, 59)
    hass.states.async_set("sensor.room_temp", "20.1")
    await tick(hass, freezer, 2)
    assert room.seance_active


async def test_a_seance_aims_at_what_the_model_lacks(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    room.model = ModelFit(
        coefficients={"a": 0.1},
        status="fitted",
        coverage={"full_heat": 5.0, "valve_closed": 1.5, "part_open": 10.0},
    )
    await _plan(hass, None, dt_util.now() + timedelta(hours=8))
    assert room.planner is not None
    assert room.planner.settings.shortfall == {
        "full_heat": 0.0,
        "valve_closed": 4.5,
        "part_open": 0.0,
    }
    assert set(room.planner.remaining) == {"valve_closed"}
    assert room.planner.remaining["valve_closed"] == pytest.approx(4.5, abs=0.05)
