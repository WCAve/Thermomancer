"""Browser checks for the thermostat card's ring, run by tests/test_frontend.py.

Runs on its own (python tests/frontend/check_ring.py) because the Home Assistant test
plugin's event loop and socket blocking get in Playwright's way. Exits 77 when no
browser is available, 1 on a failed check.
"""

from __future__ import annotations

import math
import sys
from contextlib import contextmanager
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Playwright is not installed")
    sys.exit(77)

SKIP = 77
ROOT = Path(__file__).parent
CARD = ROOT.parents[1] / "custom_components/thermomancer/frontend/thermomancer-thermostat-card.js"
# The ring as the card draws it: radius 80 around (100, 100) in a 200 x 180 view,
# from 135° clockwise over 270°, for 10-30 °C on the test page.
START, SWEEP, R, VIEW_W, VIEW_H, MIN, MAX = 135, 270, 80, 200, 180, 10, 30


ORIGIN = "http://card.test"
FILES = {
    "/thermostat_card.html": (ROOT / "thermostat_card.html", "text/html"),
    "/card.js": (CARD, "text/javascript"),
}


@contextmanager
def page():
    # Pages are served through Playwright's request routing: the test plugin blocks sockets.
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as err:
            print(f"no Chromium for Playwright: {err}")
            sys.exit(SKIP)
        pg = browser.new_page()

        def serve(route):
            path, kind = FILES[route.request.url.removeprefix(ORIGIN)]
            route.fulfill(body=path.read_bytes(), content_type=kind)

        pg.route(f"{ORIGIN}/**", serve)
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"{ORIGIN}/thermostat_card.html")
        pg.wait_for_function("window.ready")
        pg.errors = errors
        yield pg
        browser.close()


def _point(page, temperature: float) -> tuple[float, float]:
    """Page coordinates of the ring at this temperature."""
    box = page.evaluate(
        "() => { const r = document.getElementById('card').shadowRoot"
        ".querySelector('svg').getBoundingClientRect();"
        " return {x: r.left, y: r.top, w: r.width, h: r.height}; }"
    )
    deg = math.radians(START + (temperature - MIN) / (MAX - MIN) * SWEEP)
    vx, vy = 100 + R * math.cos(deg), 100 + R * math.sin(deg)
    return box["x"] + vx / VIEW_W * box["w"], box["y"] + vy / VIEW_H * box["h"]


def _pointer(page, kind: str, x: float, y: float, pointer_type: str = "mouse") -> None:
    page.evaluate(
        """([kind, x, y, pointerType]) => {
          const hit = document.getElementById('card').shadowRoot.querySelector('.hit');
          hit.dispatchEvent(new PointerEvent(kind, {clientX: x, clientY: y, pointerId: 7,
            pointerType, isPrimary: true, bubbles: true, cancelable: true, button: 0}));
        }""",
        [kind, x, y, pointer_type],
    )


def _calls(page) -> list:
    return page.evaluate("() => window.calls.splice(0)")


def _drag(page, to: float, pointer_type: str = "mouse", end: str = "pointerup") -> None:
    """Walk along the ring from 20 °C, the current target, so the turn is followed.

    A mouse is driven for real (synthetic pointers can't be captured); a touch is
    dispatched, since the card must drop it before capturing anything.
    """
    steps = 20
    points = [_point(page, 20 + (to - 20) * i / steps) for i in range(steps + 1)]
    if pointer_type == "touch":
        # A real finger could be captured; let the synthetic one be too, so only the
        # card's own check can keep it from dragging.
        page.evaluate(
            """() => { const hit = document.getElementById('card').shadowRoot
              .querySelector('.hit'); hit.setPointerCapture = () => {}; }"""
        )
        for i, (x, y) in enumerate(points):
            _pointer(page, "pointerdown" if i == 0 else "pointermove", x, y, "touch")
        _pointer(page, end, *points[-1], "touch")
        return
    page.mouse.move(*points[0])
    page.mouse.down()
    for x, y in points[1:]:
        page.mouse.move(x, y)
    if end == "pointerup":
        page.mouse.up()
        return
    # The browser taking the pointer over: cancel the mouse's pointer (id 1), then release.
    page.evaluate(
        """() => document.getElementById('card').shadowRoot.querySelector('.hit')
          .dispatchEvent(new PointerEvent('pointercancel', {pointerId: 1, pointerType: 'mouse',
            isPrimary: true, bubbles: true}))"""
    )
    page.mouse.up()


def test_mouse_drag_sets_the_value_under_the_pointer(page) -> None:
    _calls(page)
    _drag(page, 26.0)
    calls = _calls(page)
    assert [c["service"] for c in calls] == ["set_temperature"]
    # With the view's real height the handle stays under the pointer.
    assert calls[0]["data"]["temperature"] == 26.0
    assert page.errors == []


def test_touch_on_the_ring_is_left_to_scrolling(page) -> None:
    _calls(page)
    _drag(page, 14.0, pointer_type="touch")
    assert _calls(page) == []


def test_a_cancelled_drag_changes_nothing(page) -> None:
    _calls(page)
    _drag(page, 24.0, end="pointercancel")
    assert _calls(page) == []


if __name__ == "__main__":
    checks = [
        test_mouse_drag_sets_the_value_under_the_pointer,
        test_touch_on_the_ring_is_left_to_scrolling,
        test_a_cancelled_drag_changes_nothing,
    ]
    with page() as pg:
        for check in checks:
            check(pg)
            print("ok", check.__name__)
