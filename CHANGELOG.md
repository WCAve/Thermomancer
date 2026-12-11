# Changelog

All notable changes to Thermomancer are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- *Comfort control* is gone as a name: Thermomancer simply heats the room. The room option to stop that is now **Learn only** (`learn_only`, off by default), which leaves the TRV to its own thermostat while Thermomancer keeps learning. The old `control_enabled` setting isn't read anymore, so a room that had it off starts heating; switch on Learn only to keep it hands-off. The thermostat's `blocked_reason` for it is now `learn_only`.

## [0.3.0] - 2026-12-11

### Added

- Shadow mode: every 5 minutes, each room's model replays the last 1 and 3 hours over the inputs that really occurred and is scored against what happened and against "the temperature stays the same". Scores are kept for 7 days and survive restarts. The shadow check passes after a week within ±0.3 °C at 3 hours.
- Sensors per room: predicted temperature in 1 hour and in 3 hours, and the rolling shadow error.
- A thermostat per room with comfort, eco and away presets, a weekly schedule (default: comfort from 07:00, eco from 23:00; change it with the `thermomancer.set_schedule` service) and manual overrides that last until the next schedule change.
- Comfort control: a predictive planner that looks 6 hours ahead and pre-heats for the schedule, with a PI fallback while the model isn't confident. Safety rules always win: frost protection, a hard maximum, an open window closes the valve, and a stale room sensor holds the valve at 30%. It only drives the valve when the room's *Comfort control* option is on, the model has passed a week of shadow mode, and the thermostat is set to Heat. Any outside change to the valve switches it off and puts the TRV back. A séance takes precedence and control resumes after it.
- Room settings: comfort and eco temperatures, and the *Comfort control* option (off by default).
- Repairs issues per room, which clear themselves: the model has drifted (the last day's 3-hour error is above twice its validated error, at least 0.4 °C; also sends a notification suggesting a séance), the room temperature sensor hasn't reported for an hour, and the TRV or its valve entity has been unavailable for 30 minutes.
- A **Thermomancer** sidebar panel with "stats for nerds" per room: live telemetry with séance and control periods, the séance timeline, the model sheet, prediction vs reality, the confidence breakdown, the controller's plan and schedule, data health, and CSV/JSON export.
- A **Thermomancer card** for dashboards, bundled with the integration (no resource to add).
- Open-window detection from the room temperature: a drop of 0.5 °C within 6 minutes closes the valve until the temperature rises again, at most 45 minutes. On by default, alongside window sensors; switch it off per room with *Detect open windows*.
- A `thermomancer.reset_model` service that forgets a room's model and shadow scores and learns only from new data, for rooms that changed for good.
- A **Thermomancer thermostat** card: a thick ring that fills up to the target, which you grab anywhere and drag around to change it (relative to where it was; a tap changes nothing). Configurable ring and −/+ steps (0.5 °C by default) and preset buttons. During a séance the ring turns bright magenta with the end time, and the controls are locked.
- Thermostat attributes for séances (`seance_active`, `seance_phase`, `seance_until`) and for Off (`resume_target`).

### Changed

- Frost protection now wins over an open window.
- Thermomancer never switches a TRV off. Restoring a TRV that was off turns it down to its lowest setpoint in heat mode instead, because Sonoff TRVZBs ignore valve positions after an off command and may heat by themselves.
- The thermostat's **Off** now holds the room at its *Never colder than* temperature instead of handing the TRV back, and **Heat** restores the previous target. Setting a temperature or preset while off switches to Heat.
- Comfort control is now on by default (opt-out per room); existing rooms are switched on when you update. It starts with the PI controller on the room sensor. The predictive planner takes over once the model has passed a week of shadow mode. Heat is the default.
- A new target, preset, schedule or Heat/Off acts on the valve right away instead of at the next 5-minute control step.
- Control that stopped after an outside change stays stopped until you press Heat or Off.
- Resetting a model keeps comfort control running on the PI controller.
- Restoring a TRV now waits until the TRV and its valve entities are online and checks that the old values landed; until then the snapshot is kept and the restore retried every minute (with a notification after 15 minutes). Before, a restore during Home Assistant's startup, while ZHA was still connecting, silently did nothing and the TRV stayed at the séance setpoint.
- A séance doesn't start while the TRV is offline or still waiting to be handed back.
- Uses the `native_*` climate temperature properties on Home Assistant 2026.12 and newer.

## [0.2.0]

### Added

- Learning: after every séance, nightly and on request, each room's model is fitted to up to 60 days of its own recordings in the background, then tested on séance data it hasn't seen against "the temperature stays the same".
- Sensors per room: model confidence (with errors and coefficients as attributes), warm-up time, heat loss and cooling time constant.
- A **Learn now** button per room.
- A notification after every séance summarising what was learned.
- Diagnostics download with each room's configuration, readings and model.

### Changed

- Once a room's model passes its accuracy check (within ±0.3 °C at 3 hours on unseen séances, and better than "stays the same"), séances time the reheat from the model instead of the configured lead.
- Requires numpy (already part of Home Assistant).

## [0.1.0]

### Added

- Rooms, added as subentries of the Thermomancer entry: temperature sensor, TRV, valve opening and closing entities, heat sources, window sensors, comfort limits.
- Observation store: every room is recorded once a minute to `/config/thermomancer/observations.db`.
- Séance mode: a switch and a "back by" time per room. While you're away, Thermomancer takes over the valve, runs step experiments within the comfort limits, and reheats the room in time. It puts the TRV back exactly as it was when it's done, when you switch it off, when the room sensor goes stale, when something else moves the valve or switches the TRV off, or when Home Assistant restarts.
- Séance phase and séance data sensors per room.

## [0.0.1]

### Added

- Skeleton integration: installs through HACS, single config entry, loads and unloads cleanly.
- Hassfest, HACS validation, Ruff and pytest in CI.
- README note that this is a personal project without support.
