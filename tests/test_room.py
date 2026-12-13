"""Integration tests: a room with fake entities, through a full séance."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
)

from custom_components.thermomancer.const import DOMAIN, NAME, SUBENTRY_ROOM

ROOM_DATA = {
    "name": "Woonkamer",
    "learn_only": True,
    "temperature_sensor": "sensor.room_temp",
    "trv": "climate.trv",
    "valve_opening": "number.valve_open",
    "valve_closing": "number.valve_close",
    "heat_sources": ["sensor.pc_power"],
    "window_sensors": ["binary_sensor.window"],
    "comfort_min": 17.0,
    "comfort_max": 24.0,
    "return_temperature": 21.0,
    "recovery_lead_minutes": 180,
}


FAKE_ENTITIES = {"climate.trv", "number.valve_open", "number.valve_close"}


class FakeHome:
    """Fake TRV, valve and thermostat that follow service calls."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.drop_writes = False  # simulate a device that ignores writes
        self.fail: set[str] = set()  # entities whose writes raise, like a Zigbee timeout
        hass.states.async_set("sensor.room_temp", "20.0")
        hass.states.async_set("sensor.pc_power", "150")
        hass.states.async_set("binary_sensor.window", "off")
        hass.states.async_set("sensor.outdoor", "5.0")
        hass.states.async_set(
            "climate.trv", "heat", {"current_temperature": 28.0, "temperature": 22}
        )
        hass.states.async_set("number.valve_open", "25")
        hass.states.async_set("number.valve_close", "75")
        self.register()

    def register(self) -> None:
        """(Re)claim the services; loading Thermomancer's climate platform replaces them."""
        hass = self.hass
        for domain, service in (
            ("number", "set_value"),
            ("climate", "set_hvac_mode"),
            ("climate", "set_temperature"),
            ("climate", "turn_off"),
        ):
            existing = hass.services.async_services_for_domain(domain).get(service)
            original = None if existing is None or self._owns(existing) else existing
            hass.services.async_register(domain, service, self._handler(domain, service, original))

    def _owns(self, service: Any) -> bool:
        return getattr(service.job.target, "_fake_home", False)

    def _handler(self, domain: str, service: str, original: Any):
        async def handle(call: ServiceCall) -> Any:
            data = dict(call.data)
            entity_id = data["entity_id"]
            if isinstance(entity_id, list):
                entity_id = entity_id[0]
            if original is not None and entity_id not in FAKE_ENTITIES:
                # Thermomancer's own thermostat: let Home Assistant's climate component handle it.
                validated = original.schema(data) if original.schema else data
                real = ServiceCall(self.hass, domain, service, validated, call.context)
                return await original.job.target(real)
            if entity_id == "climate.trv" and (
                service == "turn_off" or data.get("hvac_mode") == "off"
            ):
                # Every test checks this: Thermomancer must never switch a TRV off.
                raise AssertionError(f"Thermomancer switched the TRV off: {service} {data}")
            self.calls.append((domain, service, data))
            if entity_id in self.fail:
                raise HomeAssistantError(f"Failed to write {entity_id}: delivery timed out")
            if self.drop_writes:
                return None
            state = self.hass.states.get(entity_id)
            attrs = dict(state.attributes) if state else {}
            if service == "set_value":
                self.hass.states.async_set(entity_id, str(int(data["value"])), attrs)
            elif service == "set_hvac_mode":
                self.hass.states.async_set(entity_id, data["hvac_mode"], attrs)
            elif service == "set_temperature":
                attrs["temperature"] = data["temperature"]
                self.hass.states.async_set(entity_id, state.state if state else "heat", attrs)

        handle._fake_home = True  # type: ignore[attr-defined]
        return handle

    def valve(self) -> float:
        """Where a Sonoff TRVZB's valve really is.

        At the opening degree while the TRV wants to heat (its own sensor below its
        setpoint), otherwise at 100 - closing degree.
        """
        trv = self.hass.states.get("climate.trv")
        opening = float(self.hass.states.get("number.valve_open").state)
        closing = float(self.hass.states.get("number.valve_close").state)
        if trv.attributes["current_temperature"] < trv.attributes["temperature"]:
            return opening
        return 100.0 - closing


def assert_frost(hass: HomeAssistant) -> None:
    """The TRV is in frost protection: 7 °C, opening 100, closing 100 (valve shut)."""
    trv = hass.states.get("climate.trv")
    assert trv.state == "heat"
    assert trv.attributes["temperature"] == 7.0
    assert hass.states.get("number.valve_open").state == "100"
    assert hass.states.get("number.valve_close").state == "100"


async def setup(hass: HomeAssistant, **room: Any) -> tuple[MockConfigEntry, str, FakeHome]:
    home = FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        minor_version=2,
        data={"outdoor_sensor": "sensor.outdoor"},
        subentries_data=[
            {
                "data": ROOM_DATA | room,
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
    room_id = next(iter(entry.subentries))
    return entry, room_id, home


async def tick(hass: HomeAssistant, freezer, minutes: int = 1) -> None:
    """Advance the clock a minute at a time and run Thermomancer's tick."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    for _ in range(minutes):
        freezer.tick(timedelta(seconds=60))
        await entry.runtime_data.tick(dt_util.now())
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
    assert hass.states.get("climate.trv").attributes["temperature"] == 7.0  # the frost backstop
    assert hass.states.get("number.valve_open").state == "100"
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "experimenting"
    # Opening and closing degrees move together.
    v = home.valve()
    assert float(hass.states.get("number.valve_close").state) == 100 - v

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert home.valve() == 25
    assert float(hass.states.get("number.valve_close").state) == 75
    assert hass.states.get("climate.trv").attributes["temperature"] == 22


async def test_too_warm_closes_valve(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass)
    await start(hass)
    hass.states.async_set("sensor.room_temp", "24.5")
    await tick(hass, freezer)
    assert home.valve() == 0


async def test_stale_sensor_aborts(hass: HomeAssistant, freezer) -> None:
    _, _, home = await setup(hass)
    await start(hass)
    hass.states.async_set("sensor.room_temp", "unavailable")
    await tick(hass, freezer)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert home.valve() == 25


async def test_trv_switched_off_is_put_right(hass: HomeAssistant, freezer) -> None:
    await setup(hass)
    await start(hass)
    hass.states.async_set("climate.trv", "off", {"current_temperature": 28.0, "temperature": 30})
    await tick(hass, freezer)
    assert hass.states.get("switch.woonkamer_seance").state == "on"
    trv = hass.states.get("climate.trv")
    assert trv.state == "heat"
    assert trv.attributes["temperature"] == 7.0


async def test_a_trv_switched_off_again_and_again_ends_the_seance(
    hass: HomeAssistant, freezer
) -> None:
    await setup(hass)
    await start(hass)
    for _ in range(3):
        hass.states.async_set(
            "climate.trv", "off", {"current_temperature": 28.0, "temperature": 30}
        )
        await tick(hass, freezer)
    assert hass.states.get("switch.woonkamer_seance").state == "off"


async def test_unload_hands_back(hass: HomeAssistant) -> None:
    entry, _, home = await setup(hass)
    await start(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert home.valve() == 25


async def test_interrupted_seance_is_restored_on_startup(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    home = FakeHome(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        minor_version=2,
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
    # Simulate a crash mid-séance: valve wide open, snapshot on disk.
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
                },
                "back_by": None,
            }
        },
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert home.valve() == 25


async def test_observations_recorded(hass: HomeAssistant, tmp_path, freezer) -> None:
    hass.config.config_dir = str(tmp_path)
    entry, room_id, _ = await setup(hass)
    await tick(hass, freezer, 3)
    store = entry.runtime_data.store
    count = await hass.async_add_executor_job(store.count, room_id)
    assert count >= 1


async def test_someone_else_moving_the_valve_is_put_right(hass: HomeAssistant, freezer) -> None:
    await setup(hass)
    await start(hass)
    hass.states.async_set("number.valve_open", "55")
    hass.states.async_set("number.valve_close", "45")
    await tick(hass, freezer, 5)
    assert hass.states.get("switch.woonkamer_seance").state == "on"
    assert hass.states.get("number.valve_open").state == "100"


async def test_the_valve_moved_again_and_again_ends_the_seance(
    hass: HomeAssistant, freezer
) -> None:
    await setup(hass)
    await start(hass)
    for _ in range(3):
        hass.states.async_set("number.valve_open", "55")
        await tick(hass, freezer, 5)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    # A Learn only room gets the TRV's own settings back.
    assert hass.states.get("number.valve_open").state == "25"


async def test_removing_thermomancer_deletes_its_data(
    hass: HomeAssistant, tmp_path, freezer
) -> None:
    hass.config.config_dir = str(tmp_path)
    entry, _, _ = await setup(hass)
    await tick(hass, freezer, 3)
    db = tmp_path / "thermomancer" / "observations.db"
    assert db.exists()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not db.exists()
    assert not (tmp_path / "thermomancer").exists()
    assert not (tmp_path / ".storage" / f"thermomancer.{entry.entry_id}.state").exists()


async def _restart(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Unload and set the integration up again, as a restart does."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_running_seance_resumes_after_a_restart(hass: HomeAssistant, freezer) -> None:
    entry, _, home = await setup(hass)
    await start(hass)
    assert hass.states.get("switch.woonkamer_seance").state == "on"
    await _restart(hass, entry)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    assert home.valve() == 25  # handed back while Thermomancer is away
    await tick(hass, freezer, 3)
    assert hass.states.get("switch.woonkamer_seance").state == "on"
    assert hass.states.get("sensor.woonkamer_seance_phase").state == "experimenting"


async def test_a_seance_you_stopped_does_not_resume(hass: HomeAssistant, freezer) -> None:
    entry, _, _ = await setup(hass)
    await start(hass)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.woonkamer_seance"}, blocking=True
    )
    await _restart(hass, entry)
    await tick(hass, freezer, 3)
    assert hass.states.get("switch.woonkamer_seance").state == "off"


async def test_a_seance_past_its_back_by_time_does_not_resume(hass: HomeAssistant, freezer) -> None:
    entry, _, _ = await setup(hass)
    await start(hass, hours=4)
    await _restart(hass, entry)
    freezer.tick(timedelta(hours=5))
    await tick(hass, freezer, 1)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    room = next(iter(entry.runtime_data.rooms.values()))
    assert room.seance_resume is False
    # A later minute doesn't start anything either.
    await tick(hass, freezer, 2)
    assert hass.states.get("switch.woonkamer_seance").state == "off"


async def test_a_finished_seance_does_not_resume(hass: HomeAssistant, freezer) -> None:
    entry, _, _ = await setup(hass)
    await start(hass, hours=4)
    await tick(hass, freezer, 4 * 60 + 5)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    await _restart(hass, entry)
    await tick(hass, freezer, 3)
    assert hass.states.get("switch.woonkamer_seance").state == "off"


async def test_a_resume_waits_for_the_trv(hass: HomeAssistant, freezer) -> None:
    entry, _, _ = await setup(hass)
    await start(hass)
    await _restart(hass, entry)
    hass.states.async_set("climate.trv", "unavailable")
    await tick(hass, freezer, 3)
    assert hass.states.get("switch.woonkamer_seance").state == "off"
    hass.states.async_set("climate.trv", "heat", {"current_temperature": 21.0, "temperature": 22})
    await tick(hass, freezer, 2)
    assert hass.states.get("switch.woonkamer_seance").state == "on"
