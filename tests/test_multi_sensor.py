"""A room with several temperature sensors, each with a weight."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.backfill import async_backfill
from custom_components.thermomancer.const import SUBENTRY_ROOM
from custom_components.thermomancer.model import fit_room
from custom_components.thermomancer.store import Sample

from .test_room import ROOM_DATA, setup, tick

THREE = {
    "temperature_sensor": "sensor.speaker",
    "extra_temperature_sensors": ["sensor.far", "sensor.desk"],
    "temperature_weights": "60, 30, 10",
}


def _sensors(hass: HomeAssistant, speaker, far, desk) -> None:
    for entity, value in (("sensor.speaker", speaker), ("sensor.far", far), ("sensor.desk", desk)):
        hass.states.async_set(entity, str(value), force_update=True)


async def _three(hass: HomeAssistant, **room):
    _sensors(hass, 22.22, 21.26, 23.72)
    return await setup(hass, **THREE, **room)


async def test_one_sensor_works_as_before(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    assert room.temperature_sensors == ["sensor.room_temp"]
    await tick(hass, freezer)
    assert room.readings.t_room == 20.0
    assert hass.states.get("climate.woonkamer").attributes["current_temperature"] == 20.0
    # Its readings are the recorded room temperature: nothing stored twice.
    db = entry.runtime_data.store
    assert await hass.async_add_executor_job(db.fetch_sensor_values, room_id, 0) == {}


async def test_the_room_temperature_is_the_weighted_average(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await _three(hass)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer)
    expected = round(0.6 * 22.22 + 0.3 * 21.26 + 0.1 * 23.72, 2)
    assert room.readings.t_room == expected
    assert room.readings.sensors == {
        "sensor.speaker": 22.22,
        "sensor.far": 21.26,
        "sensor.desk": 23.72,
    }
    # The thermostat shows it too, and follows a sensor at once.
    # (rounded to the thermostat's 0.1 °C)
    climate = hass.states.get("climate.woonkamer")
    assert climate.attributes["current_temperature"] == pytest.approx(expected, abs=0.05)
    hass.states.async_set("sensor.desk", "25.72")
    await hass.async_block_till_done()
    climate = hass.states.get("climate.woonkamer")
    assert climate.attributes["current_temperature"] == pytest.approx(expected + 0.2, abs=0.05)


async def test_a_sensor_that_drops_out_is_left_out(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await _three(hass)
    room = entry.runtime_data.rooms[room_id]
    hass.states.async_set("sensor.desk", "unavailable")
    await tick(hass, freezer)
    assert room.readings.t_room == round((0.6 * 22.22 + 0.3 * 21.26) / 0.9, 2)
    assert not room.readings.room_stale
    # The desk (10%) alone isn't enough to heat on.
    hass.states.async_set("sensor.desk", "23.0")
    hass.states.async_set("sensor.speaker", "unavailable")
    hass.states.async_set("sensor.far", "unavailable")
    await tick(hass, freezer)
    assert room.readings.t_room is None
    assert room.readings.room_stale


async def test_a_silent_sensor_drops_out_after_three_hours(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await _three(hass)
    room = entry.runtime_data.rooms[room_id]
    for _ in range(185):
        hass.states.async_set("sensor.speaker", "22.22", force_update=True)
        hass.states.async_set("sensor.far", "21.26", force_update=True)
        await tick(hass, freezer)
    assert room.readings.sensors["sensor.desk"] is None
    assert room.readings.t_room == round((0.6 * 22.22 + 0.3 * 21.26) / 0.9, 2)


async def test_each_sensors_changes_are_stored(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await _three(hass)
    db = entry.runtime_data.store
    await tick(hass, freezer)
    await tick(hass, freezer)  # nothing changed: nothing new stored
    hass.states.async_set("sensor.desk", "unavailable")
    await tick(hass, freezer)
    hass.states.async_set("sensor.desk", "23.5")
    await tick(hass, freezer)
    got = await hass.async_add_executor_job(db.fetch_sensor_values, room_id, 0)
    assert [v for _, v in got["sensor.desk"]] == [23.72, None, 23.5]
    assert [v for _, v in got["sensor.speaker"]] == [22.22]


async def test_learning_uses_todays_weights_on_the_stored_readings(
    hass: HomeAssistant, freezer
) -> None:
    """Changing the weights recounts the history: no starting over."""
    entry, room_id, _ = await _three(hass)
    data = entry.runtime_data
    room = data.rooms[room_id]
    now = dt_util.utcnow().timestamp()
    start = now - 3600
    samples = [
        Sample(room_id, start + 60 * i, 21.0, 30.0, 5.0, 50.0, None, False, "observe")
        for i in range(30)
    ]
    await hass.async_add_executor_job(data.store.add, samples)
    await hass.async_add_executor_job(
        data.store.add_sensor_values,
        [
            (room_id, "sensor.speaker", start, 22.0),
            (room_id, "sensor.far", start, 21.0),
            (room_id, "sensor.desk", start, 24.0),
        ],
    )
    seen = []

    def spy(rows, **kwargs):
        seen.append(rows)
        return fit_room(rows, **kwargs)

    with patch("custom_components.thermomancer.fit_room", side_effect=spy):
        await data.learn(room)
    rows = [r for r in seen[0] if r.ts < start + 1800]
    assert rows and all(r.t_room == pytest.approx(0.6 * 22 + 0.3 * 21 + 0.1 * 24) for r in rows)
    room.sensor_weights = {"sensor.speaker": 0.5, "sensor.far": 0.5, "sensor.desk": 0.0}
    with patch("custom_components.thermomancer.fit_room", side_effect=spy):
        await data.learn(room)
    rows = [r for r in seen[1] if r.ts < start + 1800]
    assert all(r.t_room == pytest.approx(21.5) for r in rows)


async def test_history_is_copied_from_the_recorder_once(hass: HomeAssistant) -> None:
    entry, room_id, _ = await _three(hass)
    data = entry.runtime_data
    room = data.rooms[room_id]
    now = dt_util.utcnow()
    first = now - timedelta(days=5)
    await hass.async_add_executor_job(
        data.store.add,
        [Sample(room_id, first.timestamp(), 21.0, 30.0, 5.0, 0.0, None, False, "observe")],
    )
    asked = []

    def history(_hass, start, end, entity):
        asked.append((entity, start, end))
        return [
            State(entity, "21.5", last_changed=start - timedelta(hours=1)),
            State(entity, "21.5", last_changed=start + timedelta(hours=1)),
            State(entity, "unavailable", last_changed=start + timedelta(hours=2)),
            State(entity, "22.0", last_changed=start + timedelta(hours=3)),
        ]

    since = (now - timedelta(days=60)).timestamp()
    filled = await async_backfill(hass, data.store, [room], since, history_fn=history)
    assert filled == {room_id}
    assert {e for e, _, _ in asked} == set(room.temperature_sensors)
    assert all(abs(s.timestamp() - first.timestamp()) <= 61 for _, s, _ in asked)
    got = await hass.async_add_executor_job(data.store.fetch_sensor_values, room_id, 0)
    t0 = first.timestamp()
    assert got["sensor.far"] == [
        (pytest.approx(t0), 21.5),
        (pytest.approx(t0 + 7200), None),
        (pytest.approx(t0 + 10800), 22.0),
    ]
    # Asked once: the next start leaves the recorder alone.
    asked.clear()
    assert await async_backfill(hass, data.store, [room], since, history_fn=history) == set()
    assert asked == []


async def test_a_new_room_without_recordings_copies_nothing(hass: HomeAssistant) -> None:
    entry, room_id, _ = await _three(hass)
    data = entry.runtime_data

    def history(*_):
        raise AssertionError("asked the recorder")

    room = data.rooms[room_id]
    assert await async_backfill(hass, data.store, [room], 0, history_fn=history) == set()


async def test_weights_that_dont_fit_the_sensors_are_refused(hass: HomeAssistant) -> None:
    entry, _, _ = await setup(hass)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_ROOM), context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    _sensors(hass, 20, 20, 20)
    room = {k: v for k, v in ROOM_DATA.items() if k != "learn_only"} | {
        "name": "Slaapkamer",
        "trv": "climate.trv2",
        **THREE,
        "temperature_weights": "60, 40",
    }
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], room)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"temperature_weights": "weights"}
    room["temperature_weights"] = "60, 30, 10"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], room)
    assert result["type"] is FlowResultType.CREATE_ENTRY
