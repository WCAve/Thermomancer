"""Shower detection from the bathroom humidity."""

from __future__ import annotations

from custom_components.thermomancer.shower import MAX_MINUTES, ShowerDetector

T0 = 1_800_000_000.0


def _feed(levels: list[float]) -> list[bool]:
    detector = ShowerDetector()
    return [detector.update(T0 + 60 * m, h) for m, h in enumerate(levels)]


def test_a_morning_shower_like_the_bathrooms() -> None:
    """Shaped on 12 December: 38 % for an hour, two bursts to 70-77 %, the door opens."""
    levels = [38.0] * 60
    levels += [40, 43, 56, 70, 68, 63, 58, 55, 52, 49.9]  # first burst, dips below the line
    levels += [68, 74, 77, 76, 75, 74, 72, 71, 70, 69, 68, 67, 66, 65]  # second burst
    levels += [55, 50, 49, 50, 49, 48]  # the door opens: a fast drop
    running = _feed(levels)
    assert not any(running[:62])
    assert running[63]  # the first burst
    assert not running[69]  # 49.9: below 38 + 12
    assert running[70]  # the second burst starts again
    assert running[83]
    assert not any(running[86:])  # over once the door opened, and humid air isn't a shower


def test_slow_humidity_changes_are_not_showers() -> None:
    levels = [40.0 + 0.2 * m for m in range(120)]  # a humid day, up 24 points in two hours
    assert not any(_feed(levels))


def test_a_shower_ends_after_the_longest_it_could_last() -> None:
    levels = [40.0] * 60 + [70.0] * (MAX_MINUTES + 20)
    running = _feed(levels)
    assert running[61]
    assert not running[60 + MAX_MINUTES + 5]


def test_missing_readings_keep_the_state() -> None:
    detector = ShowerDetector()
    for m in range(60):
        detector.update(T0 + 60 * m, 40.0)
    assert detector.update(T0 + 3660, 70.0)
    assert detector.update(T0 + 3720, None)
