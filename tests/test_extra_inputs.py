"""Inside doors, showers and a supply-pipe probe: read, recorded and shown."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.thermomancer.const import DOMAIN, NAME, SUBENTRY_ROOM

from .test_room import ROOM_DATA, FakeHome, tick

EXTRA = {
    "inside_doors": ["binary_sensor.bathroom_door"],
    "humidity_sensor": "sensor.bathroom_humidity",
}


async def _setup(hass: HomeAssistant, **room) -> tuple[MockConfigEntry, str]:
    home = FakeHome(hass)
    hass.states.async_set("binary_sensor.bathroom_door", "off")
    hass.states.async_set("sensor.bathroom_humidity", "40")
    hass.states.async_set("sensor.supply_pipe", "52.5")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        minor_version=2,
        data={"outdoor_sensor": "sensor.outdoor", "supply_sensor": "sensor.supply_pipe"},
        subentries_data=[
            {
                "data": ROOM_DATA | EXTRA | room,
                "subentry_type": SUBENTRY_ROOM,
                "title": "Woonkamer",
                "unique_id": None,
            }
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    return entry, next(iter(entry.subentries))


async def test_doors_showers_and_the_probe_are_read(hass: HomeAssistant, freezer) -> None:
    entry, room_id = await _setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer, 61)  # an hour of 40 % first: the shower's baseline
    r = room.readings
    assert (r.door_open, r.shower, r.humidity, r.t_supply) == (False, False, 40.0, 52.5)
    hass.states.async_set("sensor.bathroom_humidity", "68")
    hass.states.async_set("binary_sensor.bathroom_door", "on")
    await tick(hass, freezer)
    r = room.readings
    assert r.door_open is True
    assert r.shower is True


async def test_they_are_stored_and_charted(hass: HomeAssistant, freezer, tmp_path) -> None:
    hass.config.config_dir = str(tmp_path)
    entry, room_id = await _setup(hass)
    await tick(hass, freezer, 61)
    hass.states.async_set("sensor.bathroom_humidity", "70")
    hass.states.async_set("binary_sensor.bathroom_door", "on")
    await tick(hass, freezer, 3)
    store = entry.runtime_data.store
    rows = await hass.async_add_executor_job(store.fetch, room_id, 0)
    assert any(r.door_open for r in rows)
    assert any(r.shower for r in rows)
    assert all(r.t_supply == 52.5 for r in rows)
    from custom_components.thermomancer.history import flag_runs

    assert [run["kind"] for run in flag_runs(rows, "door_open", "door")] == ["door"]
    assert [run["kind"] for run in flag_runs(rows, "shower", "shower")] == ["shower"]


async def test_an_inside_door_opening_is_not_an_open_window(hass: HomeAssistant, freezer) -> None:
    """A warm bathroom's door opening drops the room fast; that isn't a window."""
    entry, room_id = await _setup(hass)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer, 3)
    hass.states.async_set("binary_sensor.bathroom_door", "on")
    for t in ("19.8", "19.6", "19.4", "19.2", "19.0", "18.8"):
        hass.states.async_set("sensor.room_temp", t)
        await tick(hass, freezer)
    assert not room.readings.window_detected
    assert not room.readings.window_open


async def test_a_room_without_them_records_nothing_extra(hass: HomeAssistant, freezer) -> None:
    entry, room_id = await _setup(hass, inside_doors=[], humidity_sensor=None)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer)
    assert room.readings.door_open is None
    assert room.readings.shower is None
