"""Integration tests: websocket API, static files and panel registration."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .test_learning import _fill
from .test_room import setup, tick


async def test_rooms_and_history(
    hass: HomeAssistant, hass_ws_client, hass_admin_user, freezer
) -> None:
    entry, room_id, _ = await setup(hass)
    await _fill(hass, entry, room_id, 30)
    await entry.runtime_data.learn(entry.runtime_data.rooms[room_id])
    await tick(hass, freezer, 70)
    # A token made before the clock moved has expired: log in with a fresh one.
    refresh = await hass.auth.async_create_refresh_token(hass_admin_user, "https://example.com/")
    client = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh))

    await client.send_json_auto_id({"type": "thermomancer/rooms"})
    msg = await client.receive_json()
    assert msg["success"]
    (room,) = msg["result"]["rooms"]
    assert room["name"] == "Woonkamer"
    assert room["entities"]["climate"] == "climate.woonkamer"
    assert room["entities"]["seance"] == "switch.woonkamer_seance"
    assert room["model"]["usable"] is True
    assert set(room["model"]["confidence_parts"]) == {"accuracy", "skill", "volume"}
    assert room["samples"] >= 30 * 60
    assert room["control"]["blocked"] == "learn_only"
    assert msg["result"]["database"]["bytes"] > 0

    await client.send_json_auto_id(
        {"type": "thermomancer/history", "room_id": room_id, "hours": 48}
    )
    msg = await client.receive_json()
    assert msg["success"]
    hist = msg["result"]
    assert hist["bucket"] == 240
    assert len(hist["series"]["t"]) > 100
    assert hist["segments"][0]["mode"] == "seance_experimenting"
    assert hist["shadow"], "shadow replays from the last ticks"
    assert hist["airco"] == []
    assert room["readings"]["airco"] is None

    await client.send_json_auto_id({"type": "thermomancer/history", "room_id": "nope"})
    msg = await client.receive_json()
    assert not msg["success"]


async def test_export(hass: HomeAssistant, hass_ws_client) -> None:
    entry, room_id, _ = await setup(hass)
    await _fill(hass, entry, room_id, 2)
    client = await hass_ws_client(hass)
    now = dt_util.now().timestamp()
    await client.send_json_auto_id(
        {"type": "thermomancer/export", "room_id": room_id, "start": now - 3 * 3600, "end": now}
    )
    msg = await client.receive_json()
    lines = msg["result"]["data"].splitlines()
    assert lines[0].startswith("ts,t_room")
    assert len(lines) == 2 * 60 + 1

    await client.send_json_auto_id(
        {
            "type": "thermomancer/export",
            "room_id": room_id,
            "start": now - 3600,
            "end": now,
            "format": "json",
        }
    )
    msg = await client.receive_json()
    assert msg["result"]["data"][0]["mode"] == "seance_experimenting"

    await client.send_json_auto_id(
        {"type": "thermomancer/export", "room_id": room_id, "start": now - 40 * 86400, "end": now}
    )
    msg = await client.receive_json()
    assert msg["error"]["code"] == "invalid_range"


async def test_static_files_served(hass: HomeAssistant, hass_client) -> None:
    await setup(hass)
    client = await hass_client()
    for name in (
        "thermomancer-card.js",
        "thermomancer-thermostat-card.js",
        "thermomancer-panel.js",
        "thermomancer-chart.js",
    ):
        resp = await client.get(f"/thermomancer_static/{name}")
        assert resp.status == 200, name
        assert "customElements" in await resp.text() or name.endswith("chart.js")


async def test_panel_and_card_registered(hass: HomeAssistant) -> None:
    hass.config.components.add("frontend")
    with (
        patch("homeassistant.components.panel_custom.async_register_panel") as panel,
        patch("homeassistant.components.frontend.add_extra_js_url") as js,
        patch("homeassistant.components.frontend.async_remove_panel") as remove,
    ):
        entry, _, _ = await setup(hass)
        assert panel.call_args.kwargs["frontend_url_path"] == "thermomancer"
        assert panel.call_args.kwargs["module_url"].startswith("/thermomancer_static/")
        urls = [c.args[1] for c in js.call_args_list]
        assert any(u.startswith("/thermomancer_static/thermomancer-card.js?v=") for u in urls)
        assert any("/thermomancer-thermostat-card.js?v=" in u for u in urls)
        assert await hass.config_entries.async_unload(entry.entry_id)
        remove.assert_called_once()
