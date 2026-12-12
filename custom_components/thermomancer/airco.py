"""Reading an air conditioner: is it heating or cooling, and how hard. Pure Python.

The climate entity says what was asked for, not whether the compressor works, so the
compressor frequency (or, failing that, the electrical power) decides whether it is
really running. Fan only and dry heat or cool nothing.
"""

from __future__ import annotations

HEATING_MODES = ("heat",)
COOLING_MODES = ("cool",)
AUTO_MODES = ("heat_cool", "auto")


def direction(
    mode: str | None,
    action: str | None,
    hz: float | None,
    watts: float | None,
    t_room: float | None,
    target: float | None,
    active_watts: float,
) -> float | None:
    """+1 heating, -1 cooling, 0 not heating or cooling, None when unknown.

    `action` is the climate entity's hvac_action when it has one. In heat_cool mode
    without it, the room being below the setpoint means heating.
    """
    if mode is None:
        return None
    if mode not in HEATING_MODES + COOLING_MODES + AUTO_MODES:
        return 0.0  # off, fan_only, dry
    if hz is not None:
        running = hz > 0
    elif watts is not None:
        running = watts > active_watts
    else:
        running = action not in ("idle", "off", "fan")
    if not running:
        return 0.0
    if mode in HEATING_MODES:
        return 1.0
    if mode in COOLING_MODES:
        return -1.0
    if action == "heating":
        return 1.0
    if action == "cooling":
        return -1.0
    if t_room is None or target is None:
        return None
    return 1.0 if t_room < target else -1.0
