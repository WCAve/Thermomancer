# Thermomancer: notes for AI coding sessions

Thermomancer is a Home Assistant custom integration (domain `thermomancer`) that replaces
Versatile Thermostat with a learned thermal model plus predictive valve control.

## Ground rules

- Everything ships inside `custom_components/thermomancer/`: entities, card, panel and
  notifications. Never require the user to create automations or helpers.
- Safety beats cleverness. Any code path that writes to a valve needs hard limits, frost
  protection and a fallback when inputs are stale or unavailable.
- Valves are only written by a séance the user started or planned (within the comfort band) or by
  heating control, which runs unless the room is set to Learn only. Both produce learning
  data: the model trusts the valve position whenever Thermomancer holds it. Who holds the TRV
  (`held_by`) is persisted before anything is written. A séance and heating control hand the
  TRV to each other directly, without letting go in between.
- When Thermomancer lets go of a TRV (shutdown or restart, unload, disable, delete, the
  watchdog, giving up after outside changes) it leaves it in frost protection: setpoint 7 °C
  (or the TRV's minimum), opening 100 %, closing 100 %, so the valve is shut unless the TRV's
  own sensor drops below 7 °C. The user never wants the TRV to regulate a heated room by
  itself. Only a Learn only room gets the TRV's own settings back (`trv_own`, recorded the
  first time Thermomancer takes it over). Once a room starts letting go, no valve write may
  land, and during an unload nothing takes the TRV again. The valve is never held across a
  restart.
- An outside change to a held TRV (valve, opening degree, setpoint, switched off) is put
  right and the user is told; after 3 within an hour Thermomancer stops (séance and heating
  control) and leaves frost protection until the user presses Heat or Off. The TRVs are on
  child lock, so outside changes are glitches (a reboot after a battery change), not people.
- A séance that a restart or reload interrupts resumes by itself (`seance_resume`, set
  when it starts, cleared whenever it ends otherwise) once the TRV, room sensor and first model
  fit are back, within 30 minutes and before `back_by`. Thermomancer never controls other
  thermostat integrations (such as Versatile Thermostat); the user disables those by hand.
  Heating control is on by default; the per-room option *Learn only* (`learn_only`) switches
  it off. It starts with the PI controller; the predictive planner is only used once the
  model has passed a week of shadow mode. The PI works in heat share and goes through a
  valve curve (`valve_for_heat`) that gives nothing up to the room's dead band (measured by
  the séance's opening test, else 12%): the standard shape, or the room's learned one once
  the planner's own condition holds. Safety and cap openings are heat shares too. The room option *Use the learned model*
  (`use_model`, on by default) keeps a room on the PI with the standard curve. The thermostat's Off holds `comfort_min`; Heat holds
  the temperature the user set. A schedule only applies when the user switched on the
  per-room option *Follow a schedule* (`use_schedule`, off by default): never add
  behaviour that changes a room's target by itself without an opt-in. A séance takes precedence over heating control.
- While Thermomancer holds a TRV with both degree entities, the TRV's setpoint is 7 °C (the
  frost backstop) and the opening degree 100%; the valve is steered with the closing degree
  alone (position = 100 - closing). TRVs with only an opening degree are held at 30 °C.
- A watchdog on its own timer hands a TRV back when a room's tick hasn't completed for 10
  minutes, without waiting for the room's lock. Don't route it through the tick.
- Never send `hvac_mode: off` (or `turn_off`) to a TRV, anywhere: Sonoff TRVZBs then
  ignore valve writes and may heat by themselves. `Room._call` turns such calls into the
  TRV's lowest setpoint, and the test FakeHome fails any test that tries.
- Thermomancer only records and learns an air conditioner (room option `airco`); it never writes to it. Its model terms (`h`, `k`) are used only when cross-validation beats the model without them. Writing to an airco is a separate phase that needs the user's approval.
- A room can have several temperature sensors with weights (`extra_temperature_sensors`,
  `temperature_weights`). Each sensor's changes go to `sensor_values` (None marks it
  unavailable; rooms with one sensor store nothing extra; kept for `LEARN_WINDOW`, thinned
  to 5 minutes after a week) and the learn job recounts `t_room` from them with the current weights
  (`sensors.reweight`), so changing the weights never means relearning. `backfill.py` copies
  each sensor's history from the recorder once (a `meta` marker per room and sensor).
- Heavy numeric work (model fits, planning) runs in the executor, never on the event loop.
- Keep `strings.json`, `translations/en.json` and `translations/nl.json` in sync.

## Layout

- `custom_components/thermomancer/`: the integration
  - `seance.py`: séance planner with targeted tests (valve opening/dead band, cool-down, warm-up), pure Python (no HA imports), unit-tested
  - `room.py`: per-room runtime: readings, recording, séance takeover and restore
  - `store.py`: SQLite observation store (`/config/thermomancer/observations.db`), nightly pruning, moves a corrupt file aside
  - `model.py`: room model fit, validation and prediction, numpy only (no HA imports), unit-tested
  - `shadow.py`: shadow scoring and live forecasts, pure Python, unit-tested
  - `controller.py`: schedule, predictive planner, PI fallback and safety rules, pure Python, unit-tested
  - `climate.py`: the room thermostat entity and the `set_schedule`, `reset_model`, `plan_seance`
    and `cancel_seance` services
  - `history.py`: downsampling, segments and gaps for charts, CSV export, pure Python, unit-tested
  - `websocket_api.py`: `thermomancer/rooms`, `thermomancer/history`, `thermomancer/export` for the frontend
  - `frontend/`: card, panel and shared chart code (plain JS modules, no build step), registered by `frontend/__init__.py`
  - `health.py`: rules for Repairs issues (drift, stale sensor, unavailable TRV, failing valve writes, TRV offset or external sensor, TRV reading near the backstop, target out of reach), pure Python, unit-tested
  - `repairs.py`: fix flows for drift (back to PI, or reset the model) and TRV settings (offset to 0, external sensor off); never acts without the user
  - `diagnostics.py`: the diagnostics download
  - `airco.py`: reads an air conditioner (heating, cooling or idle; the compressor decides), pure Python, unit-tested
  - `coverage.py`: hours of data per valve regime and the séance suggestion, pure Python, unit-tested
  - `shower.py`: shower detection from a bathroom's humidity, pure Python, unit-tested
  - `sensors.py`: weights, the weighted room temperature and recounting history, pure Python, unit-tested
  - `backfill.py`: copies each room sensor's history from the recorder
- Optional model inputs (inside doors, showers, night setback, supply-pipe probe, the airco) are
  candidates: a term is kept only when blocked cross-validation beats the model without it,
  and its status (`*_status` on ModelFit) says what happened. Inside doors never stop
  heating; window sensors do.
- `tests/`: pytest with `pytest-homeassistant-custom-component`. The room fixture defaults
  to Learn only; anything about holding, handing over or letting go of the TRV must also be
  tested with `learn_only=False`, the way the rooms really run.
- `.github/workflows/`: Hassfest, HACS validation, Ruff, pytest

## Before committing

```bash
ruff check . && ruff format --check . && pytest -q
```

Update `CHANGELOG.md` under *Unreleased* for user-visible changes.

## Releasing

Releases are published by `.github/workflows/release.yml`, not by hand: this session can't
push tags or create releases. To release, open a PR that bumps the version in
`manifest.json` and `pyproject.toml` together and moves *Unreleased* into a
`## [x.y.z] - date` section. Once it's merged and Tests pass on main, the workflow tags
`vx.y.z` and publishes the release with that CHANGELOG section as its notes. Versions
ending in `a`/`b`/`rc` plus a number become prereleases.
