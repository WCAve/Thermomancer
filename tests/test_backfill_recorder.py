"""Copying a room sensor's history from Home Assistant's own recorder."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.thermomancer.backfill import async_backfill
from custom_components.thermomancer.store import Sample

from .test_multi_sensor import _three


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """The recorder has to be set up before Home Assistant itself."""
    return


async def test_history_comes_from_the_real_recorder(hass: HomeAssistant, freezer) -> None:
    start = dt_util.utcnow()
    hass.states.async_set("sensor.far", "20.5")
    await async_wait_recording_done(hass)
    freezer.tick(timedelta(hours=2))
    hass.states.async_set("sensor.far", "21.0")
    await async_wait_recording_done(hass)
    freezer.tick(timedelta(hours=2))
    entry, room_id, _ = await _three(hass)
    data = entry.runtime_data
    room = data.rooms[room_id]
    await hass.async_add_executor_job(
        data.store.add,
        [Sample(room_id, start.timestamp(), 21.0, 30.0, 5.0, 0.0, None, False, "observe")],
    )
    await hass.async_add_executor_job(
        data.store.add_sensor_values,
        [(room_id, e, dt_util.utcnow().timestamp(), 21.3) for e in room.temperature_sensors],
    )
    assert await async_backfill(hass, data.store, [room], 0) == {room_id}
    got = await hass.async_add_executor_job(data.store.fetch_sensor_values, room_id, 0)
    assert [v for _, v in got["sensor.far"]] == [20.5, 21.0, 21.3]
