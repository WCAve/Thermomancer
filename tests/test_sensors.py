"""A room temperature from several sensors with weights."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from custom_components.thermomancer.sensors import (
    WeightsError,
    changes,
    parse_weights,
    reweight,
    weighted,
)

SENSORS = ["sensor.speaker", "sensor.far", "sensor.desk"]


def test_weights_follow_the_sensors_order_and_become_shares() -> None:
    assert parse_weights("60, 30, 10", SENSORS) == pytest.approx(
        {"sensor.speaker": 0.6, "sensor.far": 0.3, "sensor.desk": 0.1}
    )
    assert parse_weights("2;1;1", SENSORS)["sensor.speaker"] == pytest.approx(0.5)
    assert parse_weights("60%, 30%, 10%", SENSORS)["sensor.desk"] == pytest.approx(0.1)


def test_no_weights_count_every_sensor_equally() -> None:
    assert parse_weights("", SENSORS) == pytest.approx(dict.fromkeys(SENSORS, 1 / 3))
    assert parse_weights(None, ["sensor.one"]) == {"sensor.one": 1.0}


@pytest.mark.parametrize("text", ["60, 40", "60, 30, 10, 5", "a, b, c", "0, 0, 0", "-1, 1, 1"])
def test_weights_that_dont_fit_are_refused(text: str) -> None:
    with pytest.raises(WeightsError):
        parse_weights(text, SENSORS)


def test_the_weighted_average_leaves_out_a_missing_sensor() -> None:
    w = parse_weights("60, 30, 10", SENSORS)
    values = {"sensor.speaker": 22.22, "sensor.far": 21.26, "sensor.desk": 23.72}
    assert weighted(values, w) == pytest.approx(0.6 * 22.22 + 0.3 * 21.26 + 0.1 * 23.72)
    # The desk drops out: speaker and far count 6:3.
    values["sensor.desk"] = None
    assert weighted(values, w) == pytest.approx((0.6 * 22.22 + 0.3 * 21.26) / 0.9)
    # Only the desk (10%) left: too little to go on.
    assert weighted({"sensor.desk": 23.72, "sensor.speaker": None}, w) is None
    # Exactly half is enough.
    half = parse_weights("1, 1", ["a", "b"])
    assert weighted({"a": 20.0, "b": None}, half) == 20.0
    assert weighted({}, w) is None


@dataclass
class _Row:
    ts: float
    t_room: float | None
    valve: float = 0.0


def test_reweighting_recomputes_history_from_each_sensors_readings() -> None:
    history = {
        "sensor.speaker": [(100.0, 22.0), (200.0, 23.0)],
        "sensor.far": [(100.0, 21.0)],
        "sensor.desk": [(100.0, 24.0), (250.0, None)],  # unavailable from 250
    }
    rows = [_Row(50, 19.5), _Row(150, 22.4), _Row(220, 22.4), _Row(300, 22.4, valve=40)]
    out = reweight(rows, history, parse_weights("60, 30, 10", SENSORS))
    assert out[0].t_room == 19.5  # before any stored reading: as recorded
    assert out[1].t_room == pytest.approx(0.6 * 22 + 0.3 * 21 + 0.1 * 24)
    assert out[2].t_room == pytest.approx(0.6 * 23 + 0.3 * 21 + 0.1 * 24)
    assert out[3].t_room == pytest.approx((0.6 * 23 + 0.3 * 21) / 0.9, abs=1e-3)
    assert out[3].valve == 40  # everything else stays
    # Other weights, same readings: no relearning needed, just a recount.
    equal = reweight(rows, history, parse_weights("", SENSORS))
    assert equal[1].t_room == pytest.approx((22 + 21 + 24) / 3, abs=1e-3)


def test_only_changes_are_kept() -> None:
    assert changes([(3, 20.0), (1, 20.0), (2, 20.0), (4, None), (5, None), (6, 20.5)]) == [
        (1, 20.0),
        (4, None),
        (6, 20.5),
    ]
