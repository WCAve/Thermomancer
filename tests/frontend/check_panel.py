"""Browser check: the panel and the room card render when Home Assistant hands them their
properties before their code has finished loading (the cause of the blank panel in 0.8.0).

Runs on its own like check_ring.py. Exits 77 when no browser is available, 1 on failure.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Playwright is not installed")
    sys.exit(77)

FRONTEND = Path(__file__).parents[2] / "custom_components/thermomancer/frontend"
ORIGIN = "http://panel.test"

ROOM = {
    "id": "r1",
    "name": "Woonkamer",
    "entities": {"climate": "climate.woonkamer"},
    "readings": {
        "room": 21.5,
        "radiator": 30,
        "outdoor": 5,
        "valve": 0,
        "power": 40,
        "airco": None,
    },
    "limits": {"comfort_min": 17, "comfort_max": 24, "return_temperature": 21},
    "seance": {"phase": "off", "planned": False, "recovery_lead_minutes": 180},
    "control": {
        "hvac_on": True,
        "active": True,
        "controller": "pi",
        "valve": 0,
        "target": 21,
        "preset": "comfort",
        "presets": {"comfort": 21},
        "schedule": [],
        "why": {
            "by": "seance",
            "test": "guided",
            "reason": "guided",
            "valve": 16,
            "guide": {
                "valve": 16,
                "until": "2026-12-23T10:20:00+01:00",
                "reason": "trying <i>16%</i>",
            },
        },
        "plan": None,
    },
    "model": None,
    "shadow": {"week": {}, "day": {}, "forecast_1h": None, "forecast_3h": None},
    "issues": [],
    "samples": 10,
}
HISTORY = {
    "bucket": 60,
    "start": 0,
    "end": 3600,
    "series": {k: [] for k in ("t", "room", "radiator", "outdoor", "valve", "power")},
    "segments": [],
    "gaps": [],
    "airco": [],
    "shadow": [],
}

PAGE = """<!doctype html><body><script type="module">
const rooms = ROOMS_JSON, history = HISTORY_JSON;
const hass = {
  callWS: async (m) => (m.type === "thermomancer/rooms" ? { rooms, database: null } : history),
};
// What Home Assistant does: create the element and set its properties straight away,
// while the module (and the chart it imports) may still be loading.
const panel = document.createElement("thermomancer-panel");
panel.hass = hass; panel.narrow = true; panel.panel = {}; panel.route = {};
document.body.append(panel);
const card = document.createElement("thermomancer-card");
document.body.append(card);
card.hass = hass;
await Promise.all([
  import("./thermomancer-panel.js?v=1"),
  import("./thermomancer-card.js?v=1"),
]);
await customElements.whenDefined("thermomancer-card");
card.setConfig({});
window.ready = true;
</script></body>""".replace("ROOMS_JSON", json.dumps([ROOM])).replace(
    "HISTORY_JSON", json.dumps(HISTORY)
)


PANEL = "document.querySelector('thermomancer-panel').shadowRoot.innerHTML"
CARD = "(document.querySelector('thermomancer-card').shadowRoot?.innerHTML || '')"


def main() -> int:
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as err:
            print(f"no Chromium for Playwright: {err}")
            return 77
        pg = browser.new_page()

        def serve(route):
            path = route.request.url.removeprefix(ORIGIN).split("?")[0]
            if path == "/index.html":
                route.fulfill(body=PAGE, content_type="text/html")
                return
            if "chart" in path:
                time.sleep(0.5)  # a slow phone: the chart arrives after the element exists
            body = (FRONTEND / path.lstrip("/")).read_bytes()
            route.fulfill(body=body, content_type="text/javascript")

        pg.route(f"{ORIGIN}/**", serve)
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"{ORIGIN}/index.html")
        pg.wait_for_function("window.ready", timeout=10_000)
        try:
            pg.wait_for_function(
                f"{PANEL}.includes('Woonkamer now') && {CARD}.includes('Woonkamer')"
            )
        except Exception:
            panel = pg.evaluate(f"{PANEL}.length")
            print(f"blank: panel html {panel} chars, errors {errors}")
            return 1
        if "trying &lt;i&gt;16%&lt;/i&gt;" not in pg.evaluate(PANEL):
            print("the guided step's reason is missing or not escaped")
            return 1
        browser.close()
        if errors:
            print(f"page errors: {errors}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
