"""Fill in each room sensor's past readings from Home Assistant's recorder.

Each room sensor's readings are stored separately (so the weights can change without
losing what was learned). For the time before that, or before a sensor was added to a
room, the recorder usually still has a week or more of each sensor's history: copying it
lets the model use the new weights straight away.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .sensors import changes

if TYPE_CHECKING:
    from .room import Room
    from .store import ObservationStore

_LOGGER = logging.getLogger(__name__)

# A gap shorter than this isn't worth asking the recorder about.
MIN_GAP_SECONDS = 3600

type HistoryFn = Callable[[HomeAssistant, datetime, datetime, str], Iterable[State]]


def _recorder_history(
    hass: HomeAssistant, start: datetime, end: datetime, entity_id: str
) -> list[State]:
    """The sensor's states between two times, from the recorder (in its executor)."""
    from homeassistant.components.recorder import history

    result = history.state_changes_during_period(
        hass,
        start,
        end,
        entity_id=entity_id,
        no_attributes=True,
        include_start_time_state=True,
    )
    return list(result.get(entity_id, []))


def _value(state: State) -> float | None:
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


async def async_backfill(
    hass: HomeAssistant,
    db: ObservationStore,
    rooms: Iterable[Room],
    since: float,
    history_fn: HistoryFn | None = None,
) -> set[str]:
    """Copy each room sensor's history from the recorder, for the time from `since` (or
    the room's first recording, if later) to the sensor's first stored reading.

    Only rooms with more than one sensor: with one, the recorded room temperature is
    that sensor's history. Each sensor is asked once per gap: a marker remembers how far
    back it was filled, also when the recorder had nothing that old. Returns the ids of
    the rooms that got readings.
    """
    if history_fn is None:
        if "recorder" not in hass.config.components:
            return set()
        from homeassistant.components.recorder import get_instance

        recorder = get_instance(hass)

        async def run(start: datetime, end: datetime, entity: str) -> list[State]:
            return await recorder.async_add_executor_job(
                _recorder_history, hass, start, end, entity
            )
    else:
        fn = history_fn

        async def run(start: datetime, end: datetime, entity: str) -> list[State]:
            return list(fn(hass, start, end, entity))

    now = dt_util.utcnow().timestamp()
    filled: set[str] = set()
    for room in rooms:
        if len(room.temperature_sensors) < 2:
            continue  # one sensor: the recorded room temperature is its history
        first_sample = await hass.async_add_executor_job(db.first_sample, room.id)
        if first_sample is None:
            continue
        start = max(since, first_sample)
        for entity in room.temperature_sensors:
            key = f"backfill:{room.id}:{entity}"
            done = await hass.async_add_executor_job(db.get_meta, key)
            if done is not None and done <= start + MIN_GAP_SECONDS:
                continue
            first = await hass.async_add_executor_job(db.first_sensor_value, room.id, entity)
            end = now if first is None else first
            if end - start >= MIN_GAP_SECONDS:
                try:
                    # A minute early: the recorder leaves out a change at the very start.
                    states = await run(
                        dt_util.utc_from_timestamp(start - 60),
                        dt_util.utc_from_timestamp(end),
                        entity,
                    )
                except Exception:
                    _LOGGER.exception("%s: couldn't read %s from the recorder", room.name, entity)
                    continue
                points = changes(
                    (max(s.last_changed.timestamp(), start), _value(s))
                    for s in states
                    if s.last_changed.timestamp() < end
                )
                # Nothing to say before the sensor's first real reading.
                while points and points[0][1] is None:
                    points.pop(0)
                if points:
                    await hass.async_add_executor_job(
                        db.add_sensor_values, [(room.id, entity, ts, v) for ts, v in points]
                    )
                    filled.add(room.id)
                    _LOGGER.info(
                        "%s: copied %d readings of %s from the recorder",
                        room.name,
                        len(points),
                        entity,
                    )
            await hass.async_add_executor_job(db.set_meta, key, start)
    return filled
