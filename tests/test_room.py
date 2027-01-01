"""Integration tests: a room with fake entities."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
)

from custom_components.thermomancer.const import DOMAIN, NAME, SUBENTRY_ROOM
from custom_components.thermomancer.settings import SETTINGS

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
}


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
            ours = er.async_get(self.hass).async_get(entity_id)
            if original is not None and ours is not None and ours.platform == DOMAIN:
                # Thermomancer's own entity: let Home Assistant's own component handle it.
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


async def test_a_watched_room_that_was_still_held_gets_its_settings_back(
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
    # Simulate a crash while holding the TRV: valve wide open, snapshot on disk.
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


async def test_the_entities_of_a_room(hass: HomeAssistant) -> None:
    entry, _, _ = await setup(hass)
    ours = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    main = {e.entity_id for e in ours if e.entity_category is None}
    assert main == {"climate.woonkamer", "sensor.woonkamer_valve_position"}
    settings = {e.entity_id for e in ours if e.entity_category is EntityCategory.CONFIG}
    assert "button.woonkamer_measure_dead_band" in settings
    assert len(settings) == 1 + len(SETTINGS)
    assert set(hass.services.async_services_for_domain(DOMAIN)) == {"set_schedule"}


async def test_a_trv_switched_off_is_put_right(hass: HomeAssistant, freezer) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    hass.states.async_set("climate.trv", "off", {"current_temperature": 28.0, "temperature": 30})
    await tick(hass, freezer)
    assert entry.runtime_data.rooms[room_id].control_active
    trv = hass.states.get("climate.trv")
    assert trv.state == "heat"
    assert trv.attributes["temperature"] == 7.0


async def test_a_trv_switched_off_again_and_again_stops_heating(
    hass: HomeAssistant, freezer
) -> None:
    entry, room_id, _ = await setup(hass, learn_only=False)
    for _ in range(3):
        hass.states.async_set(
            "climate.trv", "off", {"current_temperature": 28.0, "temperature": 30}
        )
        await tick(hass, freezer)
    assert entry.runtime_data.rooms[room_id].control_stopped is not None
    assert_frost(hass)


async def test_switching_to_only_record_gives_the_trv_its_own_settings(
    hass: HomeAssistant, freezer
) -> None:
    """Once: what the user sets on the TRV after that is left alone."""
    entry, room_id, home = await setup(hass, learn_only=False)
    await tick(hass, freezer)
    sub = entry.subentries[room_id]
    hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, "learn_only": True})
    await hass.async_block_till_done()
    home.register()
    await tick(hass, freezer, 2)
    room = entry.runtime_data.rooms[room_id]
    assert room.owner is None and not room.restore_pending
    assert hass.states.get("climate.trv").attributes["temperature"] == 22
    assert hass.states.get("number.valve_open").state == "25"
    assert hass.states.get("number.valve_close").state == "75"

    trv = hass.states.get("climate.trv")
    hass.states.async_set("climate.trv", "heat", {**trv.attributes, "temperature": 7})
    home.calls.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert home.calls == []


OLD_KEYS = (
    *("seance", "back_by", "seance_start", "learn", "seance_phase", "seance_minutes"),
    *("model_confidence", "heat_loss", "cooling_time_constant", "warmup_time"),
    *("forecast_1h", "forecast_3h", "shadow_error"),
)


async def _upgrade(hass: HomeAssistant, storage: dict[str, Any], **room: Any):
    """Start with what 0.16 left behind: its options, saved state and entities."""
    home = FakeHome(hass)
    old = {
        "return_temperature": 21.0,
        "recovery_lead_minutes": 180,
        "use_model": True,
        "learn_only": False,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        minor_version=2,
        data={"outdoor_sensor": "sensor.outdoor", "supply_sensor": "sensor.supply"},
        subentries_data=[
            {
                "data": ROOM_DATA | old | room,
                "subentry_type": SUBENTRY_ROOM,
                "title": "Woonkamer",
                "unique_id": None,
            }
        ],
    )
    entry.add_to_hass(hass)
    room_id = next(iter(entry.subentries))
    registry = er.async_get(hass)
    for key in (*OLD_KEYS, "thermostat", "valve_position"):
        domain = "climate" if key == "thermostat" else "sensor"
        registry.async_get_or_create(
            domain, DOMAIN, f"{room_id}_{key}", config_entry=entry, config_subentry_id=room_id
        )
    storage[f"{DOMAIN}.{entry.entry_id}.state"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.state",
        "data": {
            room_id: {
                "format": 2,
                "version": "0.16.0",
                "held_by": "seance",
                "trv_own": None,
                "hvac_on": True,
                "pi_integral": 31.5,
                "hold_target": 22.0,
                "valve_dead_band": 20.4,
                "opening_found": True,
                "seance_planned": True,
                "seance_resume": True,
                "shadow": {"errors": []},
                "learn_since": 5.0,
            }
        },
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    home.register()
    return entry, room_id


async def test_upgrading_from_0_16(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry, room_id = await _upgrade(hass, hass_storage)
    room = entry.runtime_data.rooms[room_id]
    # Heating carries on where it was, without the séance.
    assert room.owner == "control"
    assert room.pi_integral == 13  # warm-ups had pushed it up to 31.5
    assert room.held_target == 22.0
    # The dead band the séance measured is now the room's setting.
    assert entry.subentries[room_id].data["valve_dead_band"] == 20
    assert room.dead_band == 20
    ours = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {e.unique_id for e in ours} == {
        f"{room_id}_{key}"
        for key in ("thermostat", "valve_position", "measure_dead_band", *SETTINGS)
    }

    # Emptying the setting goes back to the standard one, also after a restart.
    data = {k: v for k, v in entry.subentries[room_id].data.items() if k != "valve_dead_band"}
    hass.config_entries.async_update_subentry(entry, entry.subentries[room_id], data=data)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.rooms[room_id].dead_band == 12
    assert "valve_dead_band" not in entry.subentries[room_id].data


async def test_the_heat_a_room_needs_is_reset_only_once(hass: HomeAssistant, hass_storage) -> None:
    entry, room_id = await _upgrade(hass, hass_storage)
    entry.runtime_data.rooms[room_id].restore_pi(40.0)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.rooms[room_id].pi_integral > 30


async def test_a_valve_that_only_opens_fully_is_not_reset(
    hass: HomeAssistant, hass_storage
) -> None:
    entry, room_id = await _upgrade(hass, hass_storage, valve_min_opening=100)
    assert entry.runtime_data.rooms[room_id].pi_integral > 30


async def test_an_upgrade_keeps_a_dead_band_you_set(hass: HomeAssistant, hass_storage) -> None:
    entry, room_id = await _upgrade(hass, hass_storage, valve_dead_band=0)
    assert entry.runtime_data.rooms[room_id].dead_band == 0
