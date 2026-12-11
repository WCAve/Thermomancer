"""The watchdog and the hand-back at shutdown."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.room import Room

from .test_room import setup, start, tick

CLIMATE = "climate.woonkamer"


def thermomancer_jobs(hass: HomeAssistant) -> list:
    """Thermomancer's shutdown jobs (Home Assistant runs these before its stop event)."""
    return [j for j in hass._shutdown_jobs if "thermomancer" in (j.job.name or "")]


async def run_shutdown_jobs(hass: HomeAssistant) -> None:
    """What Home Assistant does in the first stage of stopping."""
    for job in thermomancer_jobs(hass):
        await hass.async_run_hass_job(job.job, *job.args)
    await hass.async_block_till_done()


async def test_watchdog_hands_back_when_the_tick_keeps_failing(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    assert room.control_active
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0  # the frost backstop
    assert hass.states.get("number.valve_open").state == "100"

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
    assert len(thermomancer_jobs(hass)) == 1
    await run_shutdown_jobs(hass)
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
    await run_shutdown_jobs(hass)
    assert not room.seance_active
    assert room.snapshot is None
    assert hass.states.get("climate.trv").attributes["temperature"] == 22


async def test_shutdown_gives_up_in_time_and_retries_at_start(hass: HomeAssistant, freezer) -> None:
    """A TRV that never answers mustn't hold up Home Assistant's 20-second stage."""
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer)
    assert room.control_active

    async def too_slow(self: Room) -> bool:
        raise TimeoutError  # what asyncio.wait_for raises when the time is up

    with patch.object(Room, "async_restore", too_slow):
        await run_shutdown_jobs(hass)
    # Not handed back: the snapshot stays, so the next start puts the TRV back.
    assert room.snapshot is not None
    assert room.restore_pending


async def test_unloading_removes_the_shutdown_job(hass: HomeAssistant) -> None:
    entry, _, _ = await setup(hass, learn_only=False)
    assert len(thermomancer_jobs(hass)) == 1
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert thermomancer_jobs(hass) == []
