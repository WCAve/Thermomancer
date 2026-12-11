"""Data coverage and séance suggestions."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.coverage import measure, missing, suggestion
from custom_components.thermomancer.model import DT_HOURS, ModelFit, fit_room

from .test_model import simulate
from .test_room import setup

NAN = float("nan")


def _measure(u: list[float], usable: list[bool] | None = None, step=None) -> dict[str, float]:
    n = len(u)
    return measure(
        np.arange(n) if step is None else np.array(step),
        np.array(u, dtype=float),
        np.ones(n, dtype=bool) if usable is None else np.array(usable),
        DT_HOURS,
    )


def test_only_stretches_of_half_an_hour_count() -> None:
    # 5 steps at full power is too short; 6 is half an hour.
    assert _measure([1.0] * 5 + [0.3])["full_heat"] == 0
    assert _measure([1.0] * 6 + [0.3])["full_heat"] == 0.5
    # A gap in time breaks a stretch.
    assert _measure([1.0] * 6, step=[0, 1, 2, 10, 11, 12])["full_heat"] == 0


def test_unknown_valve_and_unusable_steps_do_not_count() -> None:
    assert _measure([NAN] * 12)["valve_closed"] == 0
    assert _measure([0.0] * 12, usable=[False] * 12)["valve_closed"] == 0
    assert _measure([0.0] * 12)["valve_closed"] == 1.0


def test_missing_lists_the_most_lacking_first() -> None:
    coverage = {"full_heat": 3.0, "valve_closed": 0.0, "part_open": 10.0}
    assert missing(coverage) == ["valve_closed", "full_heat"]
    assert missing({"full_heat": 4.0, "valve_closed": 6.0, "part_open": 4.0}) == []


def test_suggestion_says_what_is_missing_and_why() -> None:
    text = suggestion("Woonkamer", {"full_heat": 1.5, "valve_closed": 8.0, "part_open": 9.0})
    assert text is not None
    assert "Woonkamer" in text and "full power (1.5 of 4 hours)" in text
    assert "warm up" in text
    assert suggestion("Woonkamer", {"full_heat": 5, "valve_closed": 8, "part_open": 9}) is None


def test_fit_records_coverage() -> None:
    seance = fit_room(simulate(24))
    assert all(seance.coverage[k] > 0 for k in ("full_heat", "valve_closed", "part_open"))
    trv = fit_room(simulate(24, seance=False))
    assert trv.coverage == {"full_heat": 0, "valve_closed": 0, "part_open": 0}


async def test_room_suggests_a_seance_once_a_week(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    notification = f"thermomancer_{room_id}_suggest"
    thin = {"full_heat": 0.5, "valve_closed": 9.0, "part_open": 9.0}

    # A day-old room isn't nagged: everything is missing at first.
    room.model = ModelFit(status="need_data", total_hours=10, coverage=thin)
    room.review_coverage(dt_util.now())
    assert room.seance_suggestion is None
    assert notification not in hass.data["persistent_notification"]

    room.model = ModelFit(status="fitted", total_hours=30, coverage=thin)
    room.review_coverage(dt_util.now())
    assert "full power" in room.seance_suggestion
    assert notification in hass.data["persistent_notification"]

    # Dismissed, then the next nightly fit: still suggested in the panel, no new notification.
    hass.data["persistent_notification"].pop(notification)
    freezer.tick(timedelta(days=1))
    room.review_coverage(dt_util.now())
    assert room.seance_suggestion is not None
    assert notification not in hass.data["persistent_notification"]

    # A week later it reminds again.
    freezer.tick(timedelta(days=7))
    room.review_coverage(dt_util.now())
    assert notification in hass.data["persistent_notification"]

    # Once covered, the suggestion and its notification go away.
    room.model = ModelFit(
        status="fitted",
        total_hours=200,
        coverage={"full_heat": 5, "valve_closed": 9, "part_open": 9},
    )
    room.review_coverage(dt_util.now())
    await hass.async_block_till_done()
    assert room.seance_suggestion is None
    assert notification not in hass.data["persistent_notification"]
