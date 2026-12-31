"""Air conditioner support: reading it and recording it."""

from __future__ import annotations

from custom_components.thermomancer.airco import direction
from custom_components.thermomancer.history import airco_runs, to_csv
from custom_components.thermomancer.store import Row

START = 1_760_000_000.0

WATTS = 150.0


def _dir(mode, *, action=None, hz=None, watts=None, t_room=20.0, target=21.0):
    return direction(mode, action, hz, watts, t_room, target, WATTS)


def test_the_mode_alone_never_says_heating_when_the_compressor_is_off() -> None:
    assert _dir("heat", hz=0) == 0
    assert _dir("cool", hz=0) == 0
    assert _dir("heat", hz=32.5) == 1
    assert _dir("cool", hz=18) == -1


def test_fan_only_off_and_dry_count_as_nothing() -> None:
    for mode in ("fan_only", "off", "dry"):
        assert _dir(mode, hz=40.0, watts=700) == 0


def test_without_a_frequency_sensor_the_power_decides() -> None:
    assert _dir("heat", watts=30) == 0  # fan draws a little
    assert _dir("heat", watts=500) == 1
    assert _dir("cool", watts=500) == -1


def test_heat_cool_follows_the_action_or_the_setpoint() -> None:
    assert _dir("heat_cool", hz=20, action="cooling") == -1
    assert _dir("heat_cool", hz=20, action="heating") == 1
    assert _dir("heat_cool", hz=20, t_room=19.0, target=21.0) == 1
    assert _dir("heat_cool", hz=20, t_room=23.0, target=21.0) == -1
    assert _dir("heat_cool", hz=20, t_room=None) is None


def test_an_unknown_mode_is_unknown_not_off() -> None:
    assert _dir(None) is None


def _row(ts: float, direction_: float | None, defrost: bool = False) -> Row:
    return Row(ts, 20, 21, 5, 0, None, False, "observe", direction_, None, None, defrost)


def test_airco_runs_group_heating_cooling_and_defrost() -> None:
    rows = [_row(START + 60 * i, d) for i, d in enumerate([1, 1, 1, 0, -1, -1])]
    rows.append(_row(START + 360, 1, defrost=True))
    runs = airco_runs(rows)
    assert [r["kind"] for r in runs] == ["heat", "cool", "defrost"]
    assert runs[0]["start"] == START and runs[0]["end"] == START + 120
    assert airco_runs([_row(START, None), _row(START + 60, 0)]) == []


def test_csv_has_the_airco_columns() -> None:
    lines = to_csv([_row(START, 1.0)]).splitlines()
    assert lines[0].endswith("airco_dir,airco_power,airco_hz,airco_defrost")
    assert lines[1].endswith(",observe,1,,,0")
