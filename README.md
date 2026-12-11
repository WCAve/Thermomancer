# Thermomancer

*A self-learning thermostat for Home Assistant that reads the future of your rooms.*

[![Validate](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml)
[![Tests](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [!WARNING]
> **Early development.** Thermomancer records your rooms and runs séance experiments when you start one, but it doesn't regulate rooms on its own yet. Keep your existing thermostat.

> [!NOTE]
> **Personal project, 100% vibe-coded.** I build Thermomancer for my own home, and all of its code is written by AI with me steering. You're welcome to use it, but I don't offer support, and issues and feature requests may go unanswered. It comes with **no warranty of any kind** (see the [MIT licence](LICENSE)): you use it at your own risk, including any effect on your heating, comfort or energy bill.

Thermomancer is a multi-room heating controller for apartments and houses with a central boiler and smart radiator valves (TRVs). Instead of tuning a fixed formula, it learns a physical model of each room and plans valve openings ahead of time. The model covers how fast a room heats, how fast it loses heat to the outside, and how much warmth comes from other sources such as a PC, the sun or an air conditioner.

It is meant to replace thermostat integrations like Versatile Thermostat or Better Thermostat entirely. Everything is in one integration: the thermostats, the learning, the dashboard card and the notifications. You don't need any extra automations or helpers.

## Why

Formula-based thermostats (TPI, PID) work with one or two tuned coefficients. They don't know that your gaming PC puts 300 W into the bedroom, that the living room keeps radiating heat for hours after the valve closes, or that the sun hits the south windows at 2 pm. The result is overshoot, undershoot and endless re-tuning. Thermomancer models those effects directly.

## Planned features

- **One `climate` entity per room**, a drop-in replacement for your current thermostats.
- **Learned thermal model per room.** A small grey-box model with two nodes, room air and radiator. It is updated continuously with a Kalman filter and refitted nightly.
- **Predictive control.** It plans valve openings for the next few hours, so it stops heating before the room reaches its setpoint instead of after. A simple PI controller takes over whenever the model isn't trusted.
- **Other heat sources.** Power plugs (PCs, heaters), air conditioning, solar gain and outdoor temperature all go into the model.
- **Window detection.** From contact sensors, or from a sudden temperature drop.
- **Direct valve control.** For TRVs that expose a valve position (for example Sonoff TRVZB `valve_opening_degree`), with a fallback to setpoint control for other TRVs.
- **Séance mode** (curious mode). While you're away, Thermomancer runs deliberate heating experiments to learn faster. You tell it when you'll be back, and the room is at temperature by then. It ends itself once the model is confident.
- **Confidence tracking.** If the model's predictions start drifting, for example because furniture moved or the season changed, you get a notification suggesting another séance.
- **Built-in Lovelace card and sidebar panel.** These show the forecast, the learned parameters and the confidence for each room, with no separate install.
- **Safety first.** Hard limits on temperature and valve position, and frost protection. If anything looks wrong, Thermomancer falls back to a safe state.

## Séance mode

Thermostats keep rooms at a steady temperature, so the history they leave behind says almost nothing about how a room heats up or cools down. A séance generates that information on purpose.

1. Set **Séance back by** on the room's device to when you'll be home again.
2. Switch **Séance** on and leave.
3. Thermomancer takes over the TRV: it sets the TRV's own setpoint to 30 °C so the TRV doesn't close itself, and drives the valve through its opening and closing degrees. It runs a sequence of valve steps (shut, partly open, fully open) of 30 minutes to 2 hours each, never letting the room go below *Never colder than* or above *Never warmer than*. An open window closes the valve.
4. Before you're back (3 hours by default, until it has learned the room), it opens the valve fully until the room reaches *Temperature when you're back*. Then it puts the TRV back exactly as it was.

The séance stops early, and puts the TRV back, if you switch it off, the room sensor stops reporting for an hour, something else moves the valve or switches the TRV off, or Home Assistant restarts.

> [!IMPORTANT]
> Thermomancer never controls other thermostat integrations. Disable Versatile Thermostat, Better Thermostat or similar for a room before starting a séance there, or they will fight over the valve (Thermomancer then stops the séance). You get a notification every time a séance ends.

## Installation

> Not useful yet. These steps are here for testing during development.

### HACS (custom repository)

1. In Home Assistant, open **HACS** → ⋮ → **Custom repositories**.
2. Add `https://github.com/WCAve/Thermomancer` with category **Integration**.
3. Install **Thermomancer** and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Thermomancer**, and optionally pick your outdoor temperature sensor.
5. On the Thermomancer entry, choose **Add room** for each room.

### Manual

Copy `custom_components/thermomancer` into your Home Assistant `config/custom_components/` folder and restart.

## Roadmap

| Phase | What | Status |
|---|---|---|
| 0 | Repository, skeleton integration, CI | ✅ |
| 1 | Offline model fitting on recorded history | ⚠️ ordinary history is too flat to learn from; the model will learn from séance data instead |
| 2 | Room configuration (config subentries) and observation store | ✅ |
| 3 | Live model updates, **read-only shadow mode** | ⏳ |
| 4 | Predictive controller in shadow mode | ⏳ |
| 5 | Controlling real valves, one room first | ⏳ |
| 6 | Séance (curious) mode: experiments and recording | ✅ (learning from it is next) |
| 7 | Confidence tracking and notifications | ⏳ |
| 8 | Lovelace card and sidebar panel | ⏳ |
| 9 | Polish, docs and a HACS default listing | ⏳ |

Outside a séance you started, no valve is touched until the model has proven itself in shadow mode.

## Requirements

- Home Assistant 2026.6 or newer
- A temperature sensor per room (the TRV's built-in sensor works, but a separate sensor is better)
- TRVs exposed as `climate` entities, ideally with a valve-position `number` entity
- Optional: outdoor temperature, window/door sensors, power plugs on heat-producing devices

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
ruff check . && ruff format --check .
pytest
```

Every pull request runs Hassfest, HACS validation, Ruff and the test suite.

## License

[MIT](LICENSE)
