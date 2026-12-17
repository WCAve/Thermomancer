"""A room sensor that only reports changes: quiet is not the same as dead."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.thermomancer.const import QUIET_HEAT
from custom_components.thermomancer.controller import valve_for_heat

from .test_control import _set_target
from .test_room import setup, start, tick

CAP = round(valve_for_heat(QUIET_HEAT))


def _trv_reads(hass: HomeAssistant, value: float) -> None:
    """The TRV's own temperature reading moves (the room sensor says nothing)."""
    trv = hass.states.get("climate.trv")
    hass.states.async_set(
        "climate.trv", trv.state, {**trv.attributes, "current_temperature": value}
    )


async def test_a_quiet_sensor_keeps_the_seance_going_with_the_valve_capped(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, home = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await start(hass)
    await tick(hass, freezer, 30)
    _trv_reads(hass, 30.0)  # the radiator warms while the room sensor is silent
    await tick(hass, freezer, 29)
    for _ in range(60):  # an hour more without a single report
        await tick(hass, freezer)
        assert hass.states.get("switch.woonkamer_seance").state == "on"
        assert room.decision is not None
        if room.readings is not None and room.readings.room_quiet:
            assert home.valve() == min(room.decision.valve, CAP)
    assert room.readings is not None and room.readings.room_quiet
    # Three hours without a report: the sensor counts as dead.
    await tick(hass, freezer, 62)
    assert hass.states.get("switch.woonkamer_seance").state == "off"


async def test_heating_control_caps_the_valve_while_the_sensor_is_quiet(
    hass: HomeAssistant, freezer
) -> None:
    _, _, home = await setup(hass, learn_only=False)
    await _set_target(hass, 24.0)
    await tick(hass, freezer, 5)
    assert home.valve() == 100  # 20 °C, aiming at 24
    _trv_reads(hass, 31.0)
    await tick(hass, freezer, 60)
    assert home.valve() == CAP
    hass.states.async_set("sensor.room_temp", "20.0", force_update=True)
    await tick(hass, freezer)
    assert home.valve() == 100


async def test_frost_protection_reads_as_a_shut_valve(hass: HomeAssistant) -> None:
    """Right after a restart the TRV is in frost protection, not 100% open."""
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    room.held_by = None
    hass.states.async_set("number.valve_open", "100")
    hass.states.async_set("number.valve_close", "100")
    hass.states.async_set("climate.trv", "heat", {"current_temperature": 20.0, "temperature": 7})
    assert room.valve_position() == 0
    # The TRV heating by itself opens to its opening degree.
    hass.states.async_set("climate.trv", "heat", {"current_temperature": 6.0, "temperature": 7})
    assert room.valve_position() == 100


async def test_a_steady_room_with_a_quiet_sensor_keeps_heating(
    hass: HomeAssistant, freezer
) -> None:
    """A small radiator at full heat, the room steady at 25 °C and the sensor silent for
    hours: that's a steady room, not a dead sensor, so the valve stays open."""
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 24.0)
    await tick(hass, freezer, 5)
    assert home.valve() == 100
    for _ in range(170):
        await tick(hass, freezer)
        assert home.valve() == 100
    assert room.readings is not None and not room.readings.room_quiet
