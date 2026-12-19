"""Integration tests: what goes wrong in real homes, and how Thermomancer copes."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.thermomancer.const import DOMAIN
from custom_components.thermomancer.diagnostics import async_get_config_entry_diagnostics
from custom_components.thermomancer.repairs import async_create_fix_flow
from custom_components.thermomancer.store import ObservationStore

from .test_room import setup, start, tick

CLIMATE = "climate.woonkamer"


def _issue(hass: HomeAssistant, key: str, room_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{key}_{room_id}")


async def _set_target(hass: HomeAssistant, temperature: float) -> None:
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": CLIMATE, "temperature": temperature},
        blocking=True,
    )


# ------------------------------------------------------------- failing writes


async def test_failing_valve_writes_are_retried_without_stopping(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 24.0)  # the room is at 20: it wants heat
    home.fail.add("number.valve_close")
    await tick(hass, freezer, 6)
    assert room.control_active
    assert room.write_failures >= 6
    assert room.last_written is None  # nothing landed yet
    issue = _issue(hass, "valve_writes_failing", room_id)
    assert issue is not None
    assert "delivery timed out" in issue.translation_placeholders["error"]
    # Ticks kept completing, so the watchdog never trips.
    await tick(hass, freezer, 6)
    assert not room.watchdog_tripped
    assert room.control_active

    home.fail.clear()
    await tick(hass, freezer)
    assert room.write_failures == 0
    assert room.last_written is not None and room.last_written > 0
    assert home.valve() == room.last_written
    assert _issue(hass, "valve_writes_failing", room_id) is None


async def test_a_failed_write_between_plans_is_retried(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await _set_target(hass, 24.0)
    await tick(hass, freezer)
    first = room.last_written
    assert first is not None and first > 0
    # The next plan wants the valve shut, but that write fails ...
    home.fail.add("number.valve_close")
    await _set_target(hass, 17.0)
    await tick(hass, freezer)
    assert room.last_written == first
    # ... and is retried every minute, not only at the next plan five minutes later.
    calls = len(home.calls)
    await tick(hass, freezer)
    assert len(home.calls) > calls
    home.fail.clear()
    await tick(hass, freezer)
    assert room.last_written == 0
    assert home.valve() == 0


async def test_a_failed_takeover_is_undone_and_retried(hass: HomeAssistant, freezer) -> None:
    entry, room_id, home = await setup(hass)  # learn only: nothing held yet
    room = entry.runtime_data.rooms[room_id]
    home.fail.add("number.valve_open")  # the opening degree can't be set to 100
    hass.config_entries.async_update_subentry(
        entry,
        entry.subentries[room_id],
        data={**entry.subentries[room_id].data, "learn_only": False},
    )
    await hass.async_block_till_done()
    room = entry.runtime_data.rooms[room_id]
    # Half taken over: what changed is being put back, and nothing is steered meanwhile.
    assert room.restore_pending
    assert room.last_written is None
    assert room.write_failures >= 1
    home.fail.clear()
    await tick(hass, freezer, 2)
    assert room.control_active and not room.restore_pending
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0
    assert hass.states.get("number.valve_open").state == "100"
    assert room.write_failures == 0


async def test_a_seance_that_cant_take_over_says_so(hass: HomeAssistant) -> None:
    entry, room_id, home = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    home.fail.add("climate.trv")
    await start(hass)
    assert not room.seance_active
    assert "Séance not started" in str(hass.data["persistent_notification"])


# ---------------------------------------------------------------- TRV settings


def _trv_device(hass: HomeAssistant, offset: str = "0.0", external: str = "off") -> tuple[str, str]:
    """Register climate.trv on a ZHA-like device with an offset and an external sensor."""
    zha = MockConfigEntry(domain="zha")
    zha.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=zha.entry_id, identifiers={("zha", "trvzb")}
    )
    reg = er.async_get(hass)

    def add(domain: str, uid: str, name: str, key: str | None) -> str:
        return reg.async_get_or_create(
            domain,
            "zha",
            uid,
            suggested_object_id=name,
            device_id=device.id,
            config_entry=zha,
            translation_key=key,
        ).entity_id

    assert add("climate", "trv", "trv", None) == "climate.trv"
    offset_id = add("number", "trv-offset", "trv_offset", "local_temperature_calibration")
    external_id = add("switch", "trv-ext", "trv_external", "external_temperature_sensor")
    hass.states.async_set(offset_id, offset)
    hass.states.async_set(external_id, external)
    return offset_id, external_id


async def test_a_trv_offset_is_raised_and_fixed_from_repairs(hass: HomeAssistant, freezer) -> None:
    offset_id, _ = _trv_device(hass, offset="-12.8")
    _, room_id, _ = await setup(hass, learn_only=False)
    await tick(hass, freezer)
    issue = _issue(hass, "trv_offset", room_id)
    assert issue is not None and issue.is_fixable
    assert issue.translation_placeholders["offset"] == "-12.8"

    flow = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    flow.hass = hass
    form = await flow.async_step_init()
    assert form["type"] == "form"
    assert hass.states.get(offset_id).state == "-12.8"  # nothing changes before Submit
    done = await flow.async_step_init({})
    assert done["type"] == "create_entry"
    assert float(hass.states.get(offset_id).state) == 0
    await tick(hass, freezer)
    assert _issue(hass, "trv_offset", room_id) is None


async def test_an_external_trv_sensor_is_raised_and_fixed(hass: HomeAssistant, freezer) -> None:
    _, external_id = _trv_device(hass, external="on")
    _, room_id, _ = await setup(hass, learn_only=False)
    calls = async_mock_service(hass, "switch", "turn_off")
    await tick(hass, freezer)
    issue = _issue(hass, "trv_external_sensor", room_id)
    assert issue is not None and issue.is_fixable
    flow = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    flow.hass = hass
    done = await flow.async_step_init({})
    assert done["type"] == "create_entry"
    assert calls and calls[0].data["entity_id"] == external_id


async def test_trv_settings_are_not_checked_in_learn_only(hass: HomeAssistant, freezer) -> None:
    _trv_device(hass, offset="-12.8", external="on")
    _, room_id, _ = await setup(hass)
    await tick(hass, freezer)
    assert _issue(hass, "trv_offset", room_id) is None
    assert _issue(hass, "trv_external_sensor", room_id) is None


async def test_a_trv_reading_near_the_backstop_is_raised(hass: HomeAssistant, freezer) -> None:
    _, room_id, _ = await setup(hass, learn_only=False)
    await tick(hass, freezer)
    assert _issue(hass, "trv_reads_low", room_id) is None
    trv = hass.states.get("climate.trv")
    hass.states.async_set("climate.trv", trv.state, {**trv.attributes, "current_temperature": 8.0})
    await tick(hass, freezer)
    issue = _issue(hass, "trv_reads_low", room_id)
    assert issue is not None
    assert issue.translation_placeholders == {"room": "Woonkamer", "reading": "8", "setpoint": "7"}


# ------------------------------------------------------------------ database


async def test_samples_survive_a_locked_database(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    data = entry.runtime_data
    store = data.store
    before = await hass.async_add_executor_job(store.count, room_id)
    with patch.object(
        ObservationStore, "add", side_effect=sqlite3.OperationalError("database is locked")
    ):
        await tick(hass, freezer, 3)
        held = {s.ts for s in data.pending}
        assert len(held) >= 3
    await tick(hass, freezer)
    assert not data.pending
    assert await hass.async_add_executor_job(store.count, room_id) >= before + len(held) + 1


async def test_pruning_runs_after_the_nightly_learning(hass: HomeAssistant) -> None:
    entry, _, _ = await setup(hass)
    data = entry.runtime_data
    with patch.object(ObservationStore, "prune", wraps=data.store.prune) as prune:
        await data.nightly()
    assert prune.called
    _, minute_days, seance_days, keep, sensor_days = prune.call_args.args
    assert (minute_days, seance_days, keep, sensor_days) == (90, 365, 730, 60)


# --------------------------------------------------------------- clock change


async def test_control_carries_on_through_the_spring_clock_change(
    hass: HomeAssistant, freezer
) -> None:
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to(datetime(2027, 3, 28, 1, 30, tzinfo=ZoneInfo("Europe/Amsterdam")))
    entry, room_id, _ = await setup(hass, learn_only=False)
    room = entry.runtime_data.rooms[room_id]
    await tick(hass, freezer, 90)  # 01:30 CET to 04:00 CEST
    assert dt_util.now().hour == 4
    assert room.control_active
    assert not room.watchdog_tripped
    rows = await hass.async_add_executor_job(entry.runtime_data.store.fetch, room_id, 0)
    ts = [r.ts for r in rows]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)


# ------------------------------------------------------------------ diagnostics


async def test_diagnostics_show_control_and_devices(hass: HomeAssistant, freezer) -> None:
    entry, _, _ = await setup(hass, learn_only=False)
    await tick(hass, freezer, 2)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    room = diag["rooms"]["Woonkamer"]
    assert room["control"]["owner"] == "control"
    assert room["devices"]["trv"]["attributes"]["temperature"] == 7.0
    assert sum(room["last_day_minutes_by_mode"].values()) >= 2
    assert diag["database"]["keep_days"] == 730
