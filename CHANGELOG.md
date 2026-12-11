# Changelog

All notable changes to Thermomancer are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Rooms, added as subentries of the Thermomancer entry: temperature sensor, TRV, valve opening and closing entities, heat sources, window sensors, a thermostat to pause, comfort limits.
- Observation store: every room is recorded once a minute to `/config/thermomancer/observations.db`.
- Séance mode: a switch and a "back by" time per room. While you're away, Thermomancer takes over the valve, runs step experiments within the comfort limits, and reheats the room in time. It hands the room back (and switches your old thermostat back on) when it's done, when you switch it off, when a sensor goes stale, when something else moves the valve, or when Home Assistant restarts.
- Séance phase and séance data sensors per room.

## [0.0.1]

### Added

- Skeleton integration: installs through HACS, single config entry, loads and unloads cleanly.
- Hassfest, HACS validation, Ruff and pytest in CI.
- README note that this is a personal project without support.
