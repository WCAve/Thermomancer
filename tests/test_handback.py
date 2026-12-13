"""Letting go of the TRV: frost protection, and nothing taking it again afterwards."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.thermomancer.const import DOMAIN, NAME, SUBENTRY_ROOM

from .test_room import ROOM_DATA, FakeHome, assert_frost, setup, start


async def test_unloading_during_a_seance_leaves_frost_protection(hass: HomeAssistant) -> None:
    """Heating control mustn't take the TRV again while Thermomancer unloads."""
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await start(hass)
    assert room.owner == "seance"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert room.owner is None
    assert_frost(hass)
    assert room.seance_resume  # a reload picks the séance up again


async def test_deleting_during_a_seance_leaves_frost_protection(hass: HomeAssistant) -> None:
    entry, _, _ = await setup(hass, learn_only=False)
    await start(hass)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert_frost(hass)


async def test_no_valve_write_after_letting_go(hass: HomeAssistant, freezer) -> None:
    """A tick that is still writing when the watchdog lets go mustn't move the valve."""
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    assert room.owner == "control"
    gate = asyncio.Event()
    write = room._write_valve

    async def slow_write(value: float, now: Any) -> None:
        await gate.wait()
        await write(value, now)

    room._write_valve = slow_write  # type: ignore[method-assign]
    task = hass.async_create_task(room.async_tick(dt_util.now()))
    await asyncio.sleep(0)
    await room.async_watchdog(dt_util.now() + timedelta(minutes=11))
    assert room.owner is None
    gate.set()
    await task
    assert_frost(hass)


async def test_a_seance_takes_the_trv_from_control_without_letting_go(
    hass: HomeAssistant,
) -> None:
    _, _, home = await setup(hass, learn_only=False)
    home.calls.clear()
    await start(hass)
    # No hand-back writes (frost protection or the old settings) in between.
    assert not any(c[2].get("value") in (25, 75) for c in home.calls)
    assert not any(c[2].get("temperature") == 22 for c in home.calls)
    assert hass.states.get("switch.woonkamer_seance").state == "on"


async def test_a_seance_starts_while_a_tick_runs(hass: HomeAssistant, freezer) -> None:
    """Starting a séance waits for the minute tick instead of racing it."""
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    back_by = dt_util.now() + timedelta(hours=8)
    room.back_by = back_by
    async with room._busy:
        starting = hass.async_create_task(room.async_start_seance())
        await asyncio.sleep(0)
        assert not room.seance_active  # waits for the lock
    assert await starting
    assert room.owner == "seance"


async def test_old_saved_state_is_read(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    """A 0.8 saved state (a snapshot) still lets go and remembers the TRV's own settings."""
    home = FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        minor_version=2,
        data={},
        subentries_data=[
            {
                "data": ROOM_DATA | {"learn_only": False},
                "subentry_type": SUBENTRY_ROOM,
                "title": "Woonkamer",
                "unique_id": None,
            }
        ],
    )
    entry.add_to_hass(hass)
    room_id = next(iter(entry.subentries))
    hass_storage[f"{DOMAIN}.{entry.entry_id}.state"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.state",
        "data": {
            room_id: {
                "snapshot": {
                    "owner": "control",
                    "trv_hvac_mode": "heat",
                    "trv_temperature": 22,
                    "valve_opening": 25,
                    "valve_closing": 75,
                },
                "resume_target": None,
                "hvac_on": False,
            }
        },
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    room = entry.runtime_data.rooms[room_id]
    assert room.trv_own == {
        "trv_hvac_mode": "heat",
        "trv_temperature": 22,
        "valve_opening": 25,
        "valve_closing": 75,
    }
    assert room.hvac_on is False  # not mistaken for a pre-0.3 state
    assert room.owner == "control"  # let go at startup, then taken again
