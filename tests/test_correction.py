"""The planner's correction: a model that is a little off still reaches the target."""

from __future__ import annotations

from custom_components.thermomancer.controller import HORIZON_STEPS, PlanInput, plan
from custom_components.thermomancer.model import STEP_SECONDS, ModelFit, fit_room
from custom_components.thermomancer.shadow import ShadowScorer

from .test_model import START, simulate


def _run(fit: ModelFit, real: ModelFit, hours: float, use_correction: bool) -> float:
    """Closed loop: the planner steers `real` with `fit` to 21 °C.

    Returns the average error over the last 8 hours.
    """
    scorer = ShadowScorer()
    t_room, t_rad, t_out = 20.0, 25.0, 11.0
    errors: list[float] = []
    blocks: tuple[float, ...] = ()
    ts = START
    for _ in range(int(hours * 12)):
        correction = scorer.correction(ts) if use_correction else None
        result = plan(
            fit,
            PlanInput(
                t_room=t_room,
                t_rad=t_rad,
                t_out=t_out,
                p_kw=0.0,
                targets=[21.0] * HORIZON_STEPS,
                previous=blocks,
                previous_age_steps=1,
                correction=correction or 0.0,
            ),
        )
        blocks = result.blocks
        u = blocks[0]
        for _ in range(5):  # five minutes of readings
            scorer.add_minute(ts, t_room, t_rad, t_out, 100 * u, 0.0, False, fit)
            ts += 60
        t_room, t_rad = real.step(t_room, t_rad, u, t_out, 0.0)
        errors.append(t_room - 21.0)
        assert ts - START <= hours * 3600 + STEP_SECONDS
    last = errors[-8 * 12 :]
    return sum(last) / len(last)


def test_the_correction_brings_a_slightly_wrong_model_to_its_target() -> None:
    """Holding 21 °C with a model that is off in different ways.

    Without the correction the room settles off target; with it, within 0.1 °C.
    """
    fit = fit_room(simulate(48, seed=3), now=START)
    k = fit.coefficients
    for change in (
        {"d": k["d"] - 0.3},  # the room loses more heat than the model knows
        {"d": k["d"] + 0.3},  # or gets more from elsewhere
        {"a": k["a"] * 0.7},  # the radiator warms the room less
        {"b": k["b"] * 1.5},  # more is lost to outside
    ):
        real = ModelFit(
            coefficients=k | change, status="fitted", default_outdoor=fit.default_outdoor
        )
        without = _run(fit, real, 16, use_correction=False)
        with_correction = _run(fit, real, 16, use_correction=True)
        assert abs(without) > 0.14, change
        assert abs(with_correction) < 0.1, change


def test_no_correction_without_enough_replays() -> None:
    assert ShadowScorer().correction(START) is None


def test_the_correction_is_limited() -> None:
    scorer = ShadowScorer()
    for k in range(12):
        scorer.errors.append((START + 300 * k, 12, 20.0, 25.0, 20.0))
    assert scorer.correction(START + 3600) == 1.0
