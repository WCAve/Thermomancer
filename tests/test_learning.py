"""Integration tests: learning from stored data, sensors, button and reheat lead."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.thermomancer.model import ModelFit
from custom_components.thermomancer.store import Sample

from .test_model import simulate
from .test_room import setup, start, tick


async def _fill(hass: HomeAssistant, entry, room_id: str, hours: float) -> None:
    """Put simulated séance minutes into the observation store."""
    rows = simulate(hours, start=dt_util.now().timestamp() - hours * 3600)
    samples = [
        Sample(
            room_id=room_id,
            ts=r.ts,
            t_room=r.t_room,
            t_radiator=r.t_radiator,
            t_outdoor=r.t_outdoor,
            valve=r.valve,
            heat_power=r.heat_power,
            window_open=r.window_open,
            mode=r.mode,
        )
        for r in rows
    ]
    await hass.async_add_executor_job(entry.runtime_data.store.add, samples)


async def test_sensors_unknown_before_learning(hass: HomeAssistant) -> None:
    await setup(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("sensor.woonkamer_model_confidence")
    # Startup learning found nothing to learn from: confidence 0, nothing else known.
    assert state.state == "0"
    assert state.attributes["status"] == "no_data"
    assert hass.states.get("sensor.woonkamer_heat_loss").state == "unknown"
    assert hass.states.get("sensor.woonkamer_warm_up_time").state == "unknown"


async def test_learn_button_fits_stored_data(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    await _fill(hass, entry, room_id, 48)
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.woonkamer_learn_now"}, blocking=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.woonkamer_model_confidence")
    assert int(state.state) > 60
    assert state.attributes["gate_passed"] is True
    assert state.attributes["error_3h"] < state.attributes["persistence_error_3h"]
    assert state.attributes["learned_reheat_minutes"] is not None
    assert float(hass.states.get("sensor.woonkamer_heat_loss").state) > 0
    assert float(hass.states.get("sensor.woonkamer_cooling_time_constant").state) > 0

    # Warm-up time follows the current readings on the next tick.
    await tick(hass, freezer)
    assert int(hass.states.get("sensor.woonkamer_warm_up_time").state) > 0


async def test_learned_lead_replaces_configured(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    assert room.effective_recovery_lead == timedelta(minutes=180)

    # A model that warms fast but has not passed its gate is not trusted.
    fast = {"a": 0.5, "b": 0.05, "c": 0.0, "d": 0.0, "e": 40.0, "f": 1.6, "g": 0.0}
    room.model = ModelFit(coefficients=fast, status="fitted", rmse_3h=0.5, persistence_3h=0.6)
    assert room.learned_recovery_lead is None
    assert room.effective_recovery_lead == timedelta(minutes=180)

    room.model = ModelFit(coefficients=fast, status="fitted", rmse_3h=0.1, persistence_3h=0.6)
    lead = room.learned_recovery_lead
    assert lead is not None
    assert timedelta(minutes=60) <= lead <= timedelta(minutes=360)
    assert room.effective_recovery_lead == lead


async def test_learned_lead_is_clamped(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    room = entry.runtime_data.rooms[room_id]
    # The radiator can never get the room to 21 °C: fall back to the configured lead.
    weak = {"a": 0.01, "b": 0.5, "c": 0.0, "d": 0.0, "e": 1.0, "f": 1.0, "g": 0.0}
    room.model = ModelFit(coefficients=weak, status="fitted", rmse_3h=0.1, persistence_3h=0.6)
    assert room.learned_recovery_lead is None
    assert room.effective_recovery_lead == timedelta(minutes=180)


async def test_seance_end_learns_and_reports(hass: HomeAssistant) -> None:
    entry, room_id, _ = await setup(hass)
    await _fill(hass, entry, room_id, 12)
    await start(hass)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    room = entry.runtime_data.rooms[room_id]
    assert room.model is not None and room.model.usable
    notes = hass.data["persistent_notification"]
    learned = notes[f"thermomancer_{room_id}_learned"]
    assert "Learned from" in learned["message"]
    # The séance notification is still there too.
    assert f"thermomancer_{room_id}" in notes


async def test_diagnostics(hass: HomeAssistant) -> None:
    from custom_components.thermomancer.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry, room_id, _ = await setup(hass)
    await _fill(hass, entry, room_id, 24)
    await entry.runtime_data.learn(entry.runtime_data.rooms[room_id])
    diag = await async_get_config_entry_diagnostics(hass, entry)
    room = diag["rooms"]["Woonkamer"]
    assert room["samples"] >= 24 * 60
    assert room["model"]["status"] == "fitted"


async def test_shadow_sensors(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass)
    await _fill(hass, entry, room_id, 48)
    room = entry.runtime_data.rooms[room_id]
    await entry.runtime_data.learn(room)
    # Two hours of ticks: steps close, forecasts appear and 1-hour scores start.
    await tick(hass, freezer, 120)
    assert hass.states.get("sensor.woonkamer_predicted_temperature_in_1_hour").state != "unknown"
    assert hass.states.get("sensor.woonkamer_predicted_temperature_in_3_hours").state != "unknown"
    shadow = hass.states.get("sensor.woonkamer_shadow_error")
    assert shadow.attributes["scored_1h"] > 0
    assert shadow.attributes["shadow_passed"] is False
    assert room.shadow_passed is False

    # Scores survive a reload.
    n = len(room.shadow.errors)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.rooms[room_id].shadow.errors) == n
