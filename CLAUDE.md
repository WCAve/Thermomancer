# Thermomancer: notes for AI coding sessions

Thermomancer is a Home Assistant custom integration (domain `thermomancer`) that replaces
Versatile Thermostat with a learned thermal model plus predictive valve control.

## Ground rules

- Everything ships inside `custom_components/thermomancer/`: entities, card, panel and
  notifications. Never require the user to create automations or helpers.
- Safety beats cleverness. Any code path that writes to a valve needs hard limits, frost
  protection and a fallback when inputs are stale or unavailable.
- No valve writes until shadow mode (phases 3–4) has validated the model. Gate real control
  behind an explicit per-room option.
- Heavy numeric work (scipy fits) runs in the executor, never on the event loop.
- Keep `strings.json`, `translations/en.json` and `translations/nl.json` in sync.

## Layout

- `custom_components/thermomancer/`: the integration
- `tests/`: pytest with `pytest-homeassistant-custom-component`
- `.github/workflows/`: Hassfest, HACS validation, Ruff, pytest

## Before committing

```bash
ruff check . && ruff format --check . && pytest -q
```

Update `CHANGELOG.md` under *Unreleased* for user-visible changes. Bump the version in
`manifest.json` and `pyproject.toml` together when releasing.
