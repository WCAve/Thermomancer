# Thermomancer: notes for AI coding sessions

Thermomancer is a Home Assistant custom integration (domain `thermomancer`) that replaces
Versatile Thermostat with a learned thermal model plus predictive valve control.

## Ground rules

- Everything ships inside `custom_components/thermomancer/`: entities, card, panel and
  notifications. Never require the user to create automations or helpers.
- Safety beats cleverness. Any code path that writes to a valve needs hard limits, frost
  protection and a fallback when inputs are stale or unavailable.
- Valves are only written by a séance the user started (within the comfort band) or by
  comfort control the user switched on. Either way a snapshot is persisted first and
  restored on stop, unload, restart, stale sensors (séance) or any outside change to the
  valve. Thermomancer never controls other thermostat integrations (such as Versatile
  Thermostat); the user disables those by hand. Comfort control stays off until the
  model has passed a week of shadow mode, and then sits behind an explicit per-room
  option (`control_enabled`) plus the room thermostat set to Heat. A séance takes
  precedence over comfort control.
- Heavy numeric work (model fits, planning) runs in the executor, never on the event loop.
- Keep `strings.json`, `translations/en.json` and `translations/nl.json` in sync.

## Layout

- `custom_components/thermomancer/`: the integration
  - `seance.py`: experiment planner, pure Python (no HA imports), unit-tested
  - `room.py`: per-room runtime: readings, recording, séance takeover and restore
  - `store.py`: SQLite observation store (`/config/thermomancer/observations.db`)
  - `model.py`: room model fit, validation and prediction, numpy only (no HA imports), unit-tested
  - `shadow.py`: shadow scoring and live forecasts, pure Python, unit-tested
  - `controller.py`: schedule, predictive planner, PI fallback and safety rules, pure Python, unit-tested
  - `climate.py`: the room thermostat entity and the `set_schedule` service
  - `history.py`: downsampling, segments and gaps for charts, CSV export, pure Python, unit-tested
  - `websocket_api.py`: `thermomancer/rooms`, `thermomancer/history`, `thermomancer/export` for the frontend
  - `frontend/`: card, panel and shared chart code (plain JS modules, no build step), registered by `frontend/__init__.py`
  - `health.py`: rules for Repairs issues (drift, stale sensor, unavailable TRV), pure Python, unit-tested
- `tests/`: pytest with `pytest-homeassistant-custom-component`
- `.github/workflows/`: Hassfest, HACS validation, Ruff, pytest

## Before committing

```bash
ruff check . && ruff format --check . && pytest -q
```

Update `CHANGELOG.md` under *Unreleased* for user-visible changes. Bump the version in
`manifest.json` and `pyproject.toml` together when releasing.
