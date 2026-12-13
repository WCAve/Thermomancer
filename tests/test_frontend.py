"""The thermostat card's ring in a real browser (skipped where Playwright has no browser)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "frontend" / "check_ring.py"


def test_ring_drag_in_a_browser() -> None:
    run = subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, timeout=120, check=False
    )
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    assert run.returncode == 0, run.stdout + run.stderr


def test_panel_and_card_render_when_properties_arrive_before_the_code() -> None:
    run = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "frontend" / "check_panel.py")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    assert run.returncode == 0, run.stdout + run.stderr


def test_chart_module_is_loaded_with_the_card_version():
    """The chart import carries the card's ?v=, so an update can't pair it with a cached chart."""
    from pathlib import Path

    frontend = Path(__file__).parent.parent / "custom_components" / "thermomancer" / "frontend"
    for name in ("thermomancer-card.js", "thermomancer-panel.js"):
        text = (frontend / name).read_text()
        assert 'from "./thermomancer-chart.js"' not in text, name
        assert "import(`./thermomancer-chart.js${new URL(import.meta.url).search}`)" in " ".join(
            text.split()
        ).replace("( ", "(").replace(" )", ")"), name
