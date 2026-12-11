"""Tests for open-window detection from the temperature drop."""

from __future__ import annotations

from custom_components.thermomancer.window import MAX_OPEN_MINUTES, WindowDetector


def _feed(det: WindowDetector, temps: list[float], start: int = 0) -> list[bool]:
    return [det.update((start + i) * 60.0, t) for i, t in enumerate(temps)]


def test_slow_cooling_is_not_a_window() -> None:
    det = WindowDetector()
    # 1 °C over an hour: ordinary cooling.
    assert not any(_feed(det, [20 - i / 60 for i in range(60)]))


def test_sudden_drop_opens_and_recovery_closes() -> None:
    det = WindowDetector()
    states = _feed(det, [20.0, 20.0, 19.8, 19.6, 19.4, 19.3, 19.2, 19.2, 19.3, 19.4, 19.5])
    assert states[4] is True  # 0.6 °C in 3 minutes
    assert states[7] is True  # still at the lowest point
    assert states[-1] is False  # 0.2 °C back up from 19.2 after a minute at 19.4
    assert det.update(11 * 60.0, 19.5) is False  # the old drop doesn't re-trigger


def test_gives_up_after_the_maximum() -> None:
    det = WindowDetector()
    _feed(det, [20.0, 19.4])
    assert det.open
    states = _feed(det, [19.4] * (MAX_OPEN_MINUTES + 2), start=2)
    assert states[0] is True
    assert states[-1] is False


def test_missing_readings_keep_the_state() -> None:
    det = WindowDetector()
    _feed(det, [20.0, 19.4])
    assert det.update(120.0, None) is True
