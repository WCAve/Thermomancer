"""Air conditioner support: reading it, recording it, and learning its effect."""

from __future__ import annotations

from custom_components.thermomancer.airco import direction
from custom_components.thermomancer.history import airco_runs, to_csv
from custom_components.thermomancer.model import ModelFit, Row, fit_room, resample

from .test_model import START, TRUE, simulate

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


def test_defrost_and_the_minutes_after_it_are_left_out_of_the_fit() -> None:
    series = resample(simulate(3, airco=True, defrost_at=60))
    # Minute 60..64 is step 12; two recovery steps follow.
    assert [bool(series.usable[i]) for i in range(11, 16)] == [True, False, False, False, True]


def test_airco_heating_is_learned_and_used_when_it_helps() -> None:
    true = TRUE | {"h": 3.0}
    fit = fit_room(simulate(24 * 5, airco=True, true=true), now=START + 5 * 86400)
    assert fit.airco_status == "used"
    assert abs(fit.coefficients["h"] - 3.0) < 0.9
    assert fit.airco_rmse_3h is not None and fit.airco_base_rmse_3h is not None
    assert fit.airco_rmse_3h < fit.airco_base_rmse_3h


def test_an_airco_with_no_effect_is_not_used() -> None:
    fit = fit_room(simulate(24 * 5, airco=True), now=START + 5 * 86400)
    assert fit.airco_status in ("rejected", "none")
    assert fit.coefficients.get("h", 0.0) < 0.3


def test_airco_terms_wait_for_validation() -> None:
    true = TRUE | {"h": 3.0}
    fit = fit_room(simulate(6, airco=True, true=true), now=START + 6 * 3600)
    assert fit.airco_status in ("waiting", "none")
    assert fit.coefficients.get("h", 0.0) == 0.0


def test_a_room_without_an_airco_is_unchanged() -> None:
    fit = fit_room(simulate(48), now=START + 2 * 86400)
    assert fit.airco_status == "none"
    assert fit.coefficients.get("h", 0.0) == 0.0 and fit.coefficients.get("k", 0.0) == 0.0


def test_the_model_step_adds_heating_and_subtracts_cooling() -> None:
    fit = ModelFit(coefficients={"h": 2.0, "k": 3.0}, status="fitted")
    heat, _ = fit.step(20.0, 20.0, 0.0, None, 0.0, 1.0)
    cool, _ = fit.step(20.0, 20.0, 0.0, None, 0.0, -1.0)
    assert heat > 20.0 > cool
    assert abs((heat - 20.0) - 2.0 / 12) < 1e-9
    assert abs((20.0 - cool) - 3.0 / 12) < 1e-9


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
