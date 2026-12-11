"""The watchdog and the hand-back at shutdown."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.room import Room

from .test_room import setup, start, tick

CLIMATE = "climate.woonkamer"


async def test_watchdog_hands_back_when_the_tick_keeps_failing(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    assert room.control_active
    assert hass.states.get("climate.trv").attributes["temperature"] == 30.0

    with patch.object(Room, "_run_control", side_effect=RuntimeError("boom")):
        for _ in range(9):
            await tick(hass, freezer)
            await room.async_watchdog(dt_util.now())
        # Nine minutes without a completed tick: not yet.
        assert room.control_active
        await tick(hass, freezer, 2)
        await room.async_watchdog(dt_util.now())
        await hass.async_block_till_done()

    assert not room.control_active
    assert room.snapshot is None
    trv = hass.states.get("climate.trv")
    assert trv.attributes["temperature"] == 22
    assert hass.states.get("number.valve_open").state == "25"
    assert room.control_stopped is not None
    assert f"thermomancer_{room_id}_control" in hass.data["persistent_notification"]
    # Control doesn't take over again by itself once ticks work again.
    await tick(hass, freezer, 3)
    assert not room.control_active


async def test_watchdog_leaves_a_healthy_room_alone(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    for _ in range(15):
        await tick(hass, freezer)
        await room.async_watchdog(dt_util.now())
    assert room.control_active
    assert room.control_stopped is None


async def test_shutdown_hands_back_heating_control(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer)
    assert room.control_active
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert room.snapshot is None
    assert hass.states.get("climate.trv").attributes["temperature"] == 22
    assert hass.states.get("number.valve_open").state == "25"
    # Heating is still wanted: it takes over again after the restart.
    assert room.control_stopped is None
    assert room.hvac_on


async def test_shutdown_ends_a_seance(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await start(hass)
    assert room.seance_active
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert not room.seance_active
    assert room.snapshot is None
    assert hass.states.get("climate.trv").attributes["temperature"] == 22
