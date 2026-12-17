"""The séance's targeted tests, end to end in Home Assistant."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .test_room import setup, start, tick


async def test_a_seance_measures_the_valve_and_control_uses_it(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    reading = 21.0

    def trv_reads(value: float) -> None:
        trv = hass.states.get("climate.trv")
        hass.states.async_set(
            "climate.trv", trv.state, {**trv.attributes, "current_temperature": value}
        )

    trv_reads(reading)
    await start(hass, hours=11)
    assert room.planner is not None and room.planner.settings.measure_opening
    for _ in range(6 * 60):
        # This valve passes nothing up to 16%; past that the TRV's reading climbs.
        target = 33.0 if home.valve() > 16 else 21.0
        reading += (target - reading) * 0.1
        trv_reads(round(reading, 1))
        hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
        await tick(hass, freezer)
        if room.opening_found is not None:
            break
    assert room.opening_found is True
    assert room.valve_dead_band == 16
    assert room.dead_band == 16
    # Any heat at all from heating control now opens the valve past 16%.
    assert room.valve_for(1) == 17
    assert room.planner is not None
    assert str(room.planner.test) == "cooldown"
    assert home.valve() == 0


async def test_test_results_survive_a_restart(hass: HomeAssistant, hass_storage) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    room.valve_dead_band, room.opening_found, room.valve_measured_at = 18.0, True, 1.0
    room.warmup_rate, room.warmup_delay_min, room.cool_tau_h = 1.5, 20.0, 40.0
    room.save_state()
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    room = entry.runtime_data.rooms[room_id]
    assert room.dead_band == 18.0
    assert (room.warmup_rate, room.warmup_delay_min, room.cool_tau_h) == (1.5, 20.0, 40.0)
