"""Tests for the room model, on a simulated house whose physics we know."""

from __future__ import annotations

import math
import random
from unittest.mock import patch

import numpy as np

from custom_components.thermomancer import model
from custom_components.thermomancer.model import (
    ModelFit,
    Row,
    confidence,
    fit_room,
    follow_wall,
    recency_weights,
    resample,
)

# The "true" house, per hour.
TRUE = {"a": 0.08, "b": 0.1, "c": 1.5, "d": 0.2, "e": 40.0, "f": 1.6, "g": 0.0}
START = 1_800_000_000.0


def simulate(
    hours: float,
    *,
    seance: bool = True,
    seed: int = 1,
    noise: float = 0.03,
    window_minutes: tuple[int, int] | None = None,
    start: float = START,
    pc: bool = True,
    control: bool = False,
    true: dict[str, float] | None = None,
    airco: bool = False,
    defrost_at: int | None = None,
    outdoor_swing: float = 3.0,
    door: bool = False,
    showers: bool = False,
    probe: bool = False,
) -> list[Row]:
    """Minute rows from a known 2-node house, sun-free.

    seance: the valve steps through levels, like the séance planner.
    control: a P controller holds 21 °C by day and 18 °C at night, like heating control.
    Neither: the TRV regulates by itself and the valve number means nothing.
    """
    true = true or TRUE
    if control:
        seance = False
    rng = random.Random(seed)
    t_room, t_rad = 20.0, 22.0
    valve = 0.0
    rows = []
    levels = [0, 10, 20, 35, 60, 100]
    for m in range(int(hours * 60)):
        if seance and m % 75 == 0:
            valve = rng.choice(levels)
        # Stay inside the comfort band, like the séance planner does.
        if seance and t_room > 23.5:
            valve = 0.0
        elif seance and t_room < 17.5:
            valve = 100.0
        if control:
            target = 21.0 if 7 * 60 <= (m % 1440) < 23 * 60 else 18.0
            valve = round(min(100.0, max(0.0, 50 + 40 * (target - t_room))))
        elif not seance:
            valve = 100.0  # the TRV regulates internally; the number means nothing
        t_out = 5.0 + outdoor_swing * math.sin(2 * math.pi * m / 1440)
        p_kw = (0.15 if (m // 200) % 2 else 0.0) if pc else 0.0
        u = valve / 100 if (seance or control) else (0.3 if t_room < 21 else 0.0)
        open_ = window_minutes is not None and window_minutes[0] <= m < window_minutes[1]
        loss = 3.0 if open_ else 0.0
        # The air conditioner heats for 75 of every 450 minutes, at 0.8 kW.
        air_on = airco and (m // 75) % 6 == 3
        p_air = 0.8 if air_on else 0.0
        d_room = (
            true.get("h", 0.0) * p_air
            + true["a"] * (t_rad - t_room)
            + (true["b"] + loss) * (t_out - t_room)
            + true["c"] * p_kw
            + true["d"]
            + true.get("o", 0.0) * (door and (m // 60) % 4 == 1)
            + true.get("s", 0.0) * (showers and (m % 720) < 15)
        )
        # A real valve passes most water early (n > 1), and a building boiler sends
        # hotter water when it's colder outside (w > 0) and cooler at night (z > 0,
        # 23:00 to 06:00 UTC). With a probe, the water temperature itself is known.
        hour = ((start + 60 * m) // 3600) % 24
        night = hour >= 23 or hour < 6
        t_sup = 55.0 + 8.0 * math.sin(2 * math.pi * m / 1440) - (12.0 if night else 0.0)
        phi = 1.0 - (1.0 - u) ** true.get("n", 1.0)
        if "x" in true:
            gain = true["x"] * (t_sup - t_rad)
        else:
            gain = true["e"] + true.get("w", 0.0) * (15.0 - t_out)
            gain -= true.get("z", 0.0) if night else 0.0
        d_rad = gain * phi - true["f"] * (t_rad - t_room) + true["g"]
        # An inside door open an hour in every four; two 15-minute showers a day.
        door_open = door and (m // 60) % 4 == 1
        shower = showers and (m % 720) < 15
        t_room += d_room / 60
        t_rad += d_rad / 60
        rows.append(
            Row(
                ts=start + 60 * m,
                t_room=round(t_room + rng.gauss(0, noise), 1),
                t_radiator=round(t_rad + rng.gauss(0, noise), 1),
                t_outdoor=round(t_out, 1),
                valve=valve,
                heat_power=round(p_kw * 1000),
                window_open=open_,
                mode="seance_experimenting" if seance else ("control_pi" if control else "observe"),
                airco_dir=(1.0 if air_on else 0.0) if airco else None,
                airco_power=(800.0 if air_on else 3.0) if airco else None,
                airco_defrost=defrost_at is not None and defrost_at <= m < defrost_at + 5,
                door_open=door_open if door else None,
                shower=shower if showers else None,
                t_supply=round(t_sup, 1) if probe else None,
            )
        )
    return rows


def test_resample_averages_and_flags() -> None:
    rows = simulate(1, window_minutes=(10, 20))
    series = resample(rows)
    assert len(series) == 12
    assert series.known.all()
    assert series.in_seance.all()
    # Steps containing an open window are not used.
    assert not series.usable[2] and not series.usable[3]
    assert series.usable[0]


def test_observe_rows_have_unknown_valve() -> None:
    series = resample(simulate(1, seance=False))
    assert not series.known.any()


def test_no_rows() -> None:
    fit = fit_room([])
    assert fit.status == "no_data"
    assert not fit.usable


def test_observe_only_needs_known_valve_data() -> None:
    fit = fit_room(simulate(24, seance=False))
    assert fit.status == "need_data"
    assert fit.confidence == 0


def test_recovers_physics_and_beats_persistence() -> None:
    fit = fit_room(simulate(48), now=START)
    assert fit.status == "fitted"
    k = fit.coefficients
    for name in ("a", "b", "e", "f"):
        assert abs(k[name] - TRUE[name]) / TRUE[name] < 0.35, (name, k[name])
    assert fit.seance_hours > 40
    assert fit.forecasts > 50
    assert fit.rmse_3h is not None and fit.persistence_3h is not None
    assert fit.rmse_3h < fit.persistence_3h
    assert fit.gate_passed
    assert fit.confidence > 60
    # Heat loss: b / c in kW/°C, so 67 W/°C for the true house.
    assert fit.heat_loss_w_per_k is not None
    assert 35 < fit.heat_loss_w_per_k < 110


def test_short_seance_fits_but_is_not_validated() -> None:
    fit = fit_room(simulate(6))
    assert fit.usable
    assert fit.rmse_3h is None
    assert fit.confidence == 0


def test_no_heat_source_means_unknown_heat_loss() -> None:
    fit = fit_room(simulate(24, pc=False))
    assert fit.usable
    assert fit.heat_loss_w_per_k is None
    assert fit.outdoor_time_constant_h is not None


def test_open_window_does_not_spoil_the_fit() -> None:
    rows = simulate(48, window_minutes=(600, 700))
    fit = fit_room(rows)
    assert abs(fit.coefficients["b"] - TRUE["b"]) / TRUE["b"] < 0.35


def test_warmup_time() -> None:
    fit = fit_room(simulate(48))
    cold = fit.warmup_minutes(17.0, 17.0, 21.0, 5.0)
    warm = fit.warmup_minutes(20.0, 20.0, 21.0, 5.0)
    assert cold is not None and warm is not None
    assert 0 < warm < cold < 12 * 60
    assert fit.warmup_minutes(22.0, 30.0, 21.0, 5.0) == 0
    # A target the radiator can never reach.
    assert fit.warmup_minutes(17.0, 17.0, 60.0, 5.0) is None


def test_round_trip() -> None:
    fit = fit_room(simulate(24), now=START)
    again = ModelFit.from_dict(fit.as_dict() | {"unknown": 1})
    assert again == fit


def test_confidence_scales() -> None:
    perfect = ModelFit(rmse_3h=0.1, persistence_3h=1.0, seance_hours=30)
    assert confidence(perfect) == 100
    thin = ModelFit(rmse_3h=0.1, persistence_3h=1.0, seance_hours=6)
    assert confidence(thin) == 25
    # Everyday control counts too, an hour of it a third of a séance hour.
    control = ModelFit(rmse_3h=0.1, persistence_3h=1.0, control_hours=72)
    assert confidence(control) == 100
    mixed = ModelFit(rmse_3h=0.1, persistence_3h=1.0, seance_hours=6, control_hours=18)
    assert confidence(mixed) == 50
    worse = ModelFit(rmse_3h=0.5, persistence_3h=0.4, seance_hours=30)
    assert confidence(worse) == 0


def test_one_evening_is_enough_to_validate() -> None:
    fit = fit_room(simulate(9, seed=9))
    assert fit.rmse_3h is not None
    assert fit.forecasts > 0


def test_learns_from_heating_control_without_any_seance() -> None:
    rows = simulate(7 * 24, control=True)
    series = resample(rows)
    assert series.known.all()
    assert not series.in_seance.any()
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.status == "fitted"
    assert fit.seance_hours == 0
    assert fit.control_hours > 150
    assert fit.rmse_3h is not None and fit.persistence_3h is not None
    assert fit.rmse_3h < fit.persistence_3h
    assert fit.gate_passed
    assert fit.confidence > 60
    k = fit.coefficients
    for name in ("e", "f"):
        assert abs(k[name] - TRUE[name]) / TRUE[name] < 0.35, (name, k[name])


def test_seance_and_control_minutes_add_up() -> None:
    seance = simulate(6)
    control = simulate(6, control=True, start=seance[-1].ts + 60)
    fit = fit_room(seance + control, now=control[-1].ts)
    assert fit.seance_hours > 5 and fit.control_hours > 5
    assert fit.learning_hours == round(fit.seance_hours + fit.control_hours, 1)
    # Neither alone reaches the 8 hours validation needs; together they do.
    assert fit.rmse_3h is not None


def test_a_step_mixing_trv_and_control_minutes_is_not_trusted() -> None:
    rows = simulate(1, control=True)
    rows[2] = Row(**{**rows[2].__dict__, "mode": "observe"})
    series = resample(rows)
    assert not series.known[0]
    assert series.known[1:].all()


def test_recent_data_outweighs_old_data() -> None:
    """Heat sources warmed the room more two months ago: the model leans to now."""
    day = 86400
    then = TRUE | {"c": 2.5}
    old = simulate(10 * 24, control=True, true=then, start=START)
    new = simulate(4 * 24, control=True, start=START + 50 * day, seed=2)
    now = new[-1].ts
    weights = recency_weights(resample(old + new), now)
    assert weights[-1] > 0.999
    assert 0.1 < weights[0] < 0.25  # about 54 days old: 2.6 half-lives
    weighted = fit_room(old + new, now=now).coefficients["c"]
    with patch.object(model, "HALF_LIFE_DAYS", 1e9):
        flat = fit_room(old + new, now=now).coefficients["c"]
    assert abs(weighted - TRUE["c"]) < abs(flat - TRUE["c"])


def test_learns_a_curved_valve_and_hotter_water_when_it_is_cold() -> None:
    """A real valve gives most of its heat early; a building boiler runs hotter in the cold."""
    true = TRUE | {"e": 25.0, "n": 3.0, "w": 1.5}
    rows = simulate(72, true=true, outdoor_swing=5.0, seed=4)
    fit = fit_room(rows, now=rows[-1].ts)
    k = fit.coefficients
    assert abs(k["n"] - 3.0) < 0.5, k["n"]
    assert abs(k["w"] - 1.5) < 0.5, k["w"]
    assert fit.supply_status == "used"
    assert fit.rmse_3h is not None and fit.rmse_3h < 0.2
    # Half open gives far more than half the heat.
    assert fit.valve_for(0.875) < 0.55


def test_a_straight_valve_stays_straight() -> None:
    fit = fit_room(simulate(48), now=START)
    assert fit.coefficients["n"] < 1.3
    assert fit.supply_status == "rejected"  # the water doesn't depend on outside here


def test_a_model_with_all_its_heat_in_the_outdoor_term_is_used() -> None:
    """e ends up at zero, but the valve still heats the room when it's cold outside."""
    true = TRUE | {"e": -5.0, "n": 3.0, "w": 5.0}
    rows = simulate(72, true=true, outdoor_swing=5.0, seed=4)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.coefficients["e"] == 0
    assert fit.coefficients["w"] > 0
    assert fit.status == "fitted"
    assert fit.usable
    assert fit.rmse_3h is not None
    assert fit.warmup_minutes(18.0, 18.0, 20.0, 5.0) is not None
    # Only ever seen in weather where that term gives nothing: not usable.
    fit.default_outdoor = 16.0
    assert not fit.usable


def _two_store_rows(hours: int) -> list[Row]:
    """A room whose air warms at once and whose walls follow slowly."""
    k = {"a": 0.0, "b": 0.02, "c": 1.0, "d": 0.0, "e": 8.0, "f": 0.5, "g": 0.0}
    house = ModelFit(coefficients=k | {"n": 3.0, "m": 0.3, "q": 2.5})
    t_room = t_rad = wall = 19.0
    rng = random.Random(1)
    rows = []
    for i in range(hours * 12):
        valve = (0.0, 100.0, 0.0, 40.0, 0.0, 20.0)[i // 24 % 6]
        t_out = 6.0 + 3.0 * math.sin(2 * math.pi * i / 288)
        p_kw = 0.15 if i // 40 % 2 else 0.0
        for minute in range(5):
            rows.append(
                Row(
                    ts=START + 300 * i + 60 * minute,
                    t_room=round(t_room + rng.gauss(0, 0.02), 2),
                    t_radiator=round(t_rad + rng.gauss(0, 0.1), 1),
                    t_outdoor=round(t_out, 1),
                    valve=valve,
                    heat_power=p_kw * 1000,
                    window_open=False,
                    mode="control_pi",
                )
            )
        before = t_room
        t_room, t_rad = house.step(t_room, t_rad, valve / 100, t_out, p_kw, t_wall=wall)
        wall = follow_wall(wall, before)
    return rows


def test_learns_the_walls_as_a_second_store_of_heat() -> None:
    rows = _two_store_rows(96)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.walls_status == "used"
    assert fit.usable
    assert fit.coefficients["q"] > 0
    assert fit.coefficients["m"] > 0
    assert fit.rmse_3h is not None and fit.rmse_3h < 0.15
    assert fit.wall is not None and fit.wall_step == int(rows[-1].ts // 300)
    # An open valve warms the room, whatever the radiator part says.
    assert fit.valve_helps(20.0, 20.0)
    # Cold walls slow the warm-up down.
    warm = fit.warmup_minutes(18.0, 18.0, 20.0, 6.0, t_wall=20.0)
    cold = fit.warmup_minutes(18.0, 18.0, 20.0, 6.0, t_wall=16.0)
    assert warm is not None
    assert cold is None or cold > warm


def test_the_walls_need_enough_data() -> None:
    assert fit_room(simulate(48), now=START).walls_status == "none"
    # A house with one store of heat doesn't get imaginary walls.
    rows = simulate(96, seed=6)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.coefficients.get("m", 0.0) < 0.02
    assert fit.rmse_3h is not None and fit.rmse_3h < 0.1
    # Four days with the valve shut say nothing about its heat.
    shut = [Row(**{**r.__dict__, "valve": 0.0}) for r in _two_store_rows(96)]
    fit = fit_room(shut, now=shut[-1].ts)
    assert fit.walls_status == "none"
    assert "q" not in fit.coefficients


def test_the_walls_must_win_clearly() -> None:
    with patch.object(model, "WALLS_MAX_ERROR_SHARE", 0.0):
        rows = simulate(96, seed=6)
        fit = fit_room(rows, now=rows[-1].ts)
    assert fit.walls_status == "rejected"
    assert "q" not in fit.coefficients


def test_a_trace_of_direct_heat_is_not_a_valve_that_heats() -> None:
    fit = ModelFit(coefficients={"a": 0.1, "w": 4.0, "q": 0.02}, status="fitted")
    fit.default_outdoor = 18.0
    assert not fit.usable
    assert not fit.valve_helps(18.0, 20.0)
    assert fit.valve_helps(5.0, 20.0)
    fit.coefficients["q"] = 1.0
    assert fit.usable
    assert fit.valve_helps(18.0, 20.0)


def test_stepping_with_walls_matches_the_vectorised_model() -> None:
    k = {"a": 0.05, "b": 0.02, "c": 1.0, "d": 0.1, "e": 8.0, "f": 0.5, "g": 0.1, "n": 3.0}
    fit = ModelFit(coefficients=k | {"m": 0.3, "q": 1.5})
    series = resample(_two_store_rows(24))
    series.wall = model._walls(series)
    room, rad = model._simulate(
        fit.coefficients, series, np.array([100]), model._outdoor(series, None)
    )
    t_room, t_rad = float(series.t_room[100]), float(series.t_rad[100])
    wall: float | None = float(series.wall[100])
    for j in range(36):
        i = 100 + j
        before = t_room
        t_room, t_rad = fit.step(
            t_room, t_rad, series.u[i], series.t_out[i], series.p_kw[i], t_wall=wall
        )
        wall = follow_wall(wall, before)
        assert abs(t_room - room[0, j]) < 1e-9
        assert abs(t_rad - rad[0, j]) < 1e-9


def test_a_model_that_cant_heat_the_room_is_not_used() -> None:
    """Only valve-shut data: nothing says how the valve heats the room."""
    rows = [
        Row(**{**r.__dict__, "valve": 0.0})
        for r in simulate(24, control=True, true=TRUE | {"e": 0.0})
    ]
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.status == "need_data"
    assert not fit.usable
    assert fit.warmup_minutes(18.0, 18.0, 21.0, 5.0) is None


def test_a_sensor_jump_does_not_spoil_the_fit() -> None:
    rows = simulate(24, seed=6)
    jumped = [
        Row(**{**r.__dict__, "t_room": r.t_room + 3.0}) if i >= 700 else r
        for i, r in enumerate(rows)
    ]
    fit = fit_room(jumped, now=jumped[-1].ts)
    assert fit.usable
    assert abs(fit.coefficients["a"] - TRUE["a"]) / TRUE["a"] < 0.5


def test_heat_loss_to_outside_does_not_collapse() -> None:
    """With little outdoor variation, b is pulled towards a plausible value, not zero."""
    rows = simulate(24, outdoor_swing=0.3, seed=8)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.coefficients["b"] >= model.B_MIN
    assert fit.outdoor_time_constant_h is not None and fit.outdoor_time_constant_h < 200


def test_the_vectorised_rollout_matches_the_step() -> None:
    import numpy as np

    true = TRUE | {"e": 25.0, "n": 3.0, "w": 1.5}
    fit = fit_room(simulate(48, true=true, outdoor_swing=5.0, seed=2), now=START)
    series = resample(simulate(6, true=true, seed=5))
    starts = np.array([0, 10])
    room, _ = model._simulate(fit.coefficients, series, starts, model._outdoor(series, 5.0))
    for row, s in enumerate(starts):
        t_room, t_rad = series.t_room[s], series.t_rad[s]
        for k in range(model.H3):
            i = s + k
            t_room, t_rad = fit.step(
                t_room, t_rad, float(series.u[i]), float(series.t_out[i]), float(series.p_kw[i])
            )
            assert abs(t_room - room[row, k]) < 1e-9


def test_learns_the_buildings_night_setback() -> None:
    """The water is cooler at night: learned when the time zone is known."""
    from datetime import UTC

    true = TRUE | {"z": 20.0}
    rows = simulate(96, true=true, seed=11)
    fit = fit_room(rows, now=rows[-1].ts, tz=UTC)
    assert fit.night_status == "used"
    k = fit.coefficients
    assert (k["night_start"], k["night_end"]) == (23, 6)
    assert abs(k["z"] - 20.0) < 8.0, k["z"]
    # Without the time zone there is nothing to learn it from.
    assert fit_room(rows, now=rows[-1].ts).night_status == "none"


def test_learns_what_an_open_inside_door_costs() -> None:
    true = TRUE | {"o": -1.0}
    rows = simulate(72, true=true, door=True, seed=12)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.door_status == "used"
    assert abs(fit.coefficients["o"] + 1.0) < 0.4, fit.coefficients["o"]


def test_learns_the_heat_of_a_shower() -> None:
    true = TRUE | {"s": 4.0}
    rows = simulate(96, true=true, showers=True, seed=13)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.shower_status == "used"
    assert fit.coefficients["s"] > 2.0


def test_a_supply_pipe_probe_replaces_the_guesswork() -> None:
    true = TRUE | {"x": 1.2}
    rows = simulate(72, true=true, probe=True, seed=14)
    from datetime import UTC

    fit = fit_room(rows, now=rows[-1].ts, tz=UTC)
    assert fit.probe_status == "used"
    assert fit.supply_status in ("probe_used", "none")
    assert fit.night_status in ("probe_used", "none")
    assert abs(fit.coefficients["x"] - 1.2) < 0.4, fit.coefficients["x"]
    assert fit.usable
    assert fit.rmse_3h is not None and fit.rmse_3h < 0.2
    # A forecast uses the water temperature it is given.
    hot = fit.step(20.0, 30.0, 1.0, 5.0, 0.0, t_supply=60.0)[1]
    cold = fit.step(20.0, 30.0, 1.0, 5.0, 0.0, t_supply=35.0)[1]
    assert hot > cold


def test_showers_the_model_does_not_know_dont_spoil_it() -> None:
    """A few big shower jumps, too few to learn a shower term from, are left out."""
    true = TRUE | {"s": 30.0}  # each 15-minute shower warms the room by 7 °C
    rows = simulate(24, true=true, showers=True, seed=15)
    fit = fit_room(rows, now=rows[-1].ts)
    assert fit.usable
    assert abs(fit.coefficients["a"] - TRUE["a"]) / TRUE["a"] < 0.5


def test_unexplained_steps_include_the_half_hour_after() -> None:
    import numpy as np

    series = resample(simulate(4, showers=True, seed=16))
    assert series.shower is not None
    bad = model._unexplained(series, frozenset())
    first = int(np.nonzero(series.shower > 0)[0][0])
    assert bad[first]
    assert bad[first + model.UNEXPLAINED_AFTER_STEPS + 2]  # the shower's 3 steps, then 6 more
    assert not model._unexplained(series, frozenset({"shower"})).any()


def test_a_dead_band_means_no_heat_below_it() -> None:
    fit = ModelFit(
        coefficients={"a": 0.1, "e": 10.0, "f": 0.5, "n": 2.0, "u0": 0.15},
        status="fitted",
    )
    shut = fit.step(20.0, 25.0, 0.0, 7.0, 0.0)
    assert fit.step(20.0, 25.0, 0.12, 7.0, 0.0) == shut
    assert fit.step(20.0, 25.0, 0.3, 7.0, 0.0)[1] > shut[1]
    assert fit.valve_for(0.0) == 0.0
    assert fit.valve_for(0.01) > 0.15


def test_fit_room_records_the_dead_band() -> None:
    rows = simulate(24, seed=4)
    assert fit_room(rows, now=rows[-1].ts, dead_band=0.12).coefficients["u0"] == 0.12
