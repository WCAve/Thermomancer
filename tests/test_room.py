"""Integration tests: a room with fake entities, through a full séance."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.thermomancer.const import DOMAIN, NAME, SUBENTRY_ROOM


@pytest.fixture(autouse=True)
def no_pause_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait for the paused thermostat in tests."""
    monkeypatch.setattr("custom_components.thermomancer.room.PAUSE_SETTLE_SECONDS", 0)


ROOM_DATA = {
    "name": "Woonkamer",
    "temperature_sensor": "sensor.room_temp",
    "trv": "climate.trv",
    "valve_opening": "number.valve_open",
    "valve_closing": "number.valve_close",
    "heat_sources": ["sensor.pc_power"],
    "window_sensors": ["binary_sensor.window"],
    "pause_thermostat": "climate.vtherm",
    "comfort_min": 17.0,
    "comfort_max": 24.0,
    "return_temperature": 21.0,
    "recovery_lead_minutes": 180,
}


class FakeHome:
    """Fake TRV, valve and thermostat that follow service calls."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        hass.states.async_set("sensor.room_temp", "20.0")
        hass.states.async_set("sensor.pc_power", "150")
        hass.states.async_set("binary_sensor.window", "off")
        hass.states.async_set("sensor.outdoor", "5.0")
        hass.states.async_set(
            "climate.trv", "heat", {"current_temperature": 28.0, "temperature": 22}
        )
        hass.states.async_set("climate.vtherm", "heat")
        hass.states.async_set("number.valve_open", "25")
        hass.states.async_set("number.valve_close", "75")
        for domain, service in (
            ("number", "set_value"),
            ("climate", "set_hvac_mode"),
            ("climate", "set_temperature"),
        ):
            hass.services.async_register(domain, service, self._handler(domain, service))

    def _handler(self, domain: str, service: str):
        async def handle(call: ServiceCall) -> None:
            data = dict(call.data)
            self.calls.append((domain, service, data))
            entity_id = data["entity_id"]
            state = self.hass.states.get(entity_id)
            attrs = dict(state.attributes) if state else {}
            if service == "set_value":
                self.hass.states.async_set(entity_id, str(int(data["value"])), attrs)
            elif service == "set_hvac_mode":
                self.hass.states.async_set(entity_id, data["hvac_mode"], attrs)
            elif service == "set_temperature":
                attrs["temperature"] = data["temperature"]
                self.hass.states.async_set(entity_id, state.state if state else "heat", attrs)

        return handle

    def valve(self) -> float:
        return float(self.hass.states.get("number.valve_open").state)


async def setup(hass: HomeAssistant) -> tuple[MockConfigEntry, str, FakeHome]:
    home = FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={"outdoor_sensor": "sensor.outdoor"},
        subentries_data=[
            {
                "data": ROOM_DATA,
                "subentry_type": SUBENTRY_ROOM,
                "title": "Woonkamer",
                "unique_id": None,
            }
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    room_id = next(iter(entry.subentries))
    return entry, room_id, home


async def tick(hass: HomeAssistant, minutes: int = 1) -> None:
    for i in range(1, minutes + 1):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=i, seconds=1))
        await hass.async_block_till_done()


async def start(hass: HomeAssistant, hours: float = 8) -> None:
    back_by = dt_util.now() + timedelta(hours=hours)
    await hass.services.async_call(
        "datetime",
        "set_value",
        {"entity_id": "datetime.woonkamer_seance_back_by", "datetime": back_by},
        blocking=True,
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_entities_created(hass: HomeAssistant) -> None:
    await setup(hass)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "off"
    assert hass.states.get("datetime.woonkamer_seance_back_by") is not None


async def test_seance_needs_back_by(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert home.calls == []


async def test_seance_takes_over_and_hands_back(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass)
    await start(hass)

    assert hass.states.get("switch.woonkamer_seance").state == "on"
    assert hass.states.get("climate.vtherm").state == "off"
    assert hass.states.get("climate.trv").attributes["temperature"] == 30.0
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "experimenting"
    # Opening and closing degrees move together.
    v = home.valve()
    assert float(hass.states.get("number.valve_close").state) == 100 - v

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert hass.states.get("climate.vtherm").state == "heat"
    assert home.valve() == 25
    assert hass.states.get("climate.trv").attributes["temperature"] == 22


async def test_too_warm_closes_valve(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass)
    await start(hass)
    hass.states.async_set("sensor.room_temp", "24.5")
    await tick(hass)
    assert home.valve() == 0


async def test_stale_sensor_aborts(hass: HomeAssistant) -> None:
    _, _, home = await setup(hass)
    await start(hass)
    hass.states.async_set("sensor.room_temp", "unavailable")
    await tick(hass)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert hass.states.get("climate.vtherm").state == "heat"
    assert home.valve() == 25


async def test_thermostat_switched_back_on_aborts(hass: HomeAssistant) -> None:
    await setup(hass)
    await start(hass)
    hass.states.async_set("climate.vtherm", "heat")
    await tick(hass)
    assert hass.states.get("switch.woonkamer_seance").state == "off"


async def test_unload_hands_back(hass: HomeAssistant) -> None:
    entry, _, home = await setup(hass)
    await start(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("climate.vtherm").state == "heat"
    assert home.valve() == 25


async def test_interrupted_seance_is_restored_on_startup(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    home = FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={},
        subentries_data=[
            {
                "data": ROOM_DATA,
                "subentry_type": SUBENTRY_ROOM,
                "title": "Woonkamer",
                "unique_id": None,
            }
        ],
    )
    entry.add_to_hass(hass)
    room_id = next(iter(entry.subentries))
    # Simulate a crash mid-séance: VTherm off, valve wide open, snapshot on disk.
    hass.states.async_set("climate.vtherm", "off")
    hass.states.async_set("number.valve_open", "100")
    hass_storage[f"{DOMAIN}.{entry.entry_id}.state"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.state",
        "data": {
            room_id: {
                "snapshot": {
                    "trv_hvac_mode": "heat",
                    "trv_temperature": 22,
                    "valve_opening": 25,
                    "valve_closing": 75,
                    "pause_hvac_mode": "heat",
                },
                "back_by": None,
            }
        },
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert home.valve() == 25
    assert hass.states.get("climate.vtherm").state == "heat"


async def test_observations_recorded(hass: HomeAssistant, tmp_path) -> None:
    hass.config.config_dir = str(tmp_path)
    entry, room_id, _ = await setup(hass)
    await tick(hass, 3)
    store = entry.runtime_data.store
    count = await hass.async_add_executor_job(store.count, room_id)
    assert count >= 1


async def test_someone_else_moving_the_valve_aborts(hass: HomeAssistant, freezer) -> None:
    await setup(hass)
    await start(hass)
    hass.states.async_set("number.valve_open", "55")
    hass.states.async_set("number.valve_close", "45")
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert hass.states.get("climate.vtherm").state == "heat"
