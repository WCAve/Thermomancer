# Thermomancer: notes for AI coding sessions

Thermomancer is a Home Assistant custom integration (domain `thermomancer`) that replaces
Versatile Thermostat with a PI controller per room that steers the valve directly. Version 1.0
removed all learning (models, planner, séances) on purpose: keep it simple, and don't bring
it back unless the user asks.

## Ground rules

- Everything ships inside `custom_components/thermomancer/`: entities, card, panel and
  notifications. Never require the user to create automations or helpers.
- Safety beats cleverness. Any code path that writes to a valve needs hard limits, frost
  protection and a fallback when inputs are stale or unavailable.
- Valves are only written by heating control, which runs unless the room is set to Only record
  (`learn_only`, its key from before 1.0). Who holds the TRV (`held_by`) is persisted before
  anything is written.
- When Thermomancer lets go of a TRV (shutdown or restart, unload, disable, delete, the
  watchdog, giving up after outside changes) it leaves it in frost protection: setpoint 7 °C
  (or the TRV's minimum), opening 100 %, closing 100 %, so the valve is shut unless the TRV's
  own sensor drops below 7 °C. The user never wants the TRV to regulate a heated room by
  itself. Only a room set to Only record gets the TRV's own settings back (`trv_own`, recorded the
  first time Thermomancer takes it over), once, when the option is switched on. Once a room starts letting go, no valve write may
  land, and during an unload nothing takes the TRV again. The valve is never held across a
  restart.
- An outside change to a held TRV (valve, opening degree, setpoint, switched off) is put
  right and the user is told; after 3 within an hour Thermomancer stops
  heating and leaves frost protection until the user presses Heat or Off. The TRVs are on
  child lock, so outside changes are glitches (a reboot after a battery change), not people.
- Thermomancer never controls other thermostat integrations (such as Versatile Thermostat);
  the user disables those by hand.
- The PI works in heat share and goes through a valve curve (`valve_for_heat`) that gives
  nothing up to the room's dead band (the room option `valve_dead_band`, else 12%). Safety and
  cap openings are heat shares too. The room's
  `valve_min_opening`, `valve_idle_opening` (kept when no heat is asked) and
  `valve_max_opening` limit every opening except safety rules and
  the dead band test's small steps (which do respect the maximum). Leave its gains alone unless recordings show a problem.
  The user would rather have a room end up a little short and fix itself slowly than overshoot.
- The thermostat's Off holds `comfort_min`; Heat holds the temperature the user set. A
  schedule only applies when the user switched on *Follow a schedule* (`use_schedule`, off by
  default), and preheating for it only with `preheat_minutes` above 0: never add behaviour
  that changes a room's target by itself without an opt-in.
- While Thermomancer holds a TRV with both degree entities, the TRV's setpoint is 7 °C (the
  frost backstop) and the opening degree 100%; the valve is steered with the closing degree
  alone (position = 100 - closing). TRVs with only an opening degree are held at 30 °C.
- A watchdog on its own timer hands a TRV back when a room's tick hasn't completed for 10
  minutes, without waiting for the room's lock. Don't route it through the tick.
- Never send `hvac_mode: off` (or `turn_off`) to a TRV, anywhere: Sonoff TRVZBs then
  ignore valve writes and may heat by themselves. `Room._call` turns such calls into the
  TRV's lowest setpoint, and the test FakeHome fails any test that tries.
- Thermomancer never writes to an air conditioner (room option `airco`). While it cools, the
  valve is shut (`airco_cooling` in `apply_safety`); only frost protection goes before that.
- Database work runs in the executor, never on the event loop.
- A valve that sat still for a week is exercised (`_run_exercise`), after the safety rules and
  never around them.
- Don't limit or refuse the user's valve settings, even ones that give no heat: they asked for
  that. The safety rules are what protects the home.
- Room settings are entities (`settings.py`, `number.py`, `switch.py`), stored in the subentry
  and applied by the running room without a reload. The room form is only for name and devices,
  and the panel only shows things: don't put settings in either.
- Keep `strings.json`, `translations/en.json` and `translations/nl.json` in sync.

## Layout

- `custom_components/thermomancer/`: the integration
  - `room.py`: per-room runtime: readings, recording, heating control, TRV takeover and hand-back
  - `store.py`: the recorded `Row` and the SQLite observation store (`/config/thermomancer/observations.db`), nightly pruning, moves a corrupt file aside
  - `controller.py`: schedule, PI controller, valve curve and safety rules, pure Python, unit-tested
  - `climate.py`: the room thermostat entity and the `set_schedule` service
  - `settings.py`: the room settings that are entities: defaults, ranges and checks, pure Python, unit-tested
  - `dead_band.py`: the dead band test (started by the user with a button), pure Python, unit-tested
  - `history.py`: downsampling, segments and gaps for charts, CSV export, pure Python, unit-tested
  - `websocket_api.py`: `thermomancer/rooms`, `thermomancer/history`, `thermomancer/export` for the frontend
  - `frontend/`: card, panel and shared chart code (plain JS modules, no build step), registered by `frontend/__init__.py`
  - `health.py`: rules for Repairs issues (stale sensor, unavailable TRV, failing valve writes, TRV offset or external sensor, TRV reading near the backstop, target out of reach), pure Python, unit-tested
  - `repairs.py`: fix flows for TRV settings (offset to 0, external sensor off); never acts without the user
  - `diagnostics.py`: the diagnostics download
  - `airco.py`: reads an air conditioner (heating, cooling or idle; the compressor decides), pure Python, unit-tested
  - `shower.py`: shower detection from a bathroom's humidity, pure Python, unit-tested
- Inside doors never stop heating; window sensors do. Doors and showers only pause the
  detection of open windows from a temperature drop.
- The database keeps its columns and the séance modes, because old recordings use them.
- `tests/`: pytest with `pytest-homeassistant-custom-component`. The room fixture defaults
  to Only record; anything about holding, handing over or letting go of the TRV must also be
  tested with `learn_only=False`, the way the rooms really run.
- `README.md` is for users and stays short; technical details go in `docs/how-it-works.md`.
  Update both when behaviour or defaults change. The README links to it with a full URL,
  because HACS shows the README outside GitHub.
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
