# Thermomancer

*A simple, predictable thermostat per room for Home Assistant. It steers your radiator valves directly, from a real room sensor.*

[![Validate](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml)
[![Tests](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [!NOTE]
> **Personal project, 100% vibe-coded.** I build Thermomancer for my own home, and all of its code is written by AI with me steering. You're welcome to use it, but I don't offer support, and issues and feature requests may go unanswered. It comes with **no warranty of any kind** (see the [MIT licence](LICENSE)): you use it at your own risk, including any effect on your heating, comfort or energy bill.

> [!IMPORTANT]
> **Version 1.0 is in alpha.** This page describes the 1.0 pre-releases. The latest stable release, 0.16, is a different, more complicated Thermomancer that learned a model of each room; see [Coming from 0.16](#coming-from-016).

## What it is

Thermomancer is for apartments and houses with central heating and smart radiator valves (TRVs), such as the Sonoff TRVZB. A TRV's own thermostat measures the temperature right next to the hot radiator, so it's often wrong about the room. Thermomancer reads a sensor in the room instead, and a small PI controller per room decides how far the valve opens.

It replaces thermostat integrations like Versatile Thermostat or Better Thermostat. The thermostats, settings, dashboard cards and notifications are all in one integration; you don't need extra automations or helpers.

**What it does**

- **Heats from your room sensor**, by setting the valve's position directly.
- **Allows for other heat.** Pick the power plugs of devices that warm the room (a PC, an oven), and it eases off while they run.
- **Doesn't fight the air conditioner.** The radiator stays shut while the room's air conditioner cools.
- **Notices open windows**, from contact sensors or a sudden drop in temperature.
- **Measures your valve's dead band** when you ask it to: the opening below which the radiator gives no heat.
- **Exercises the valve** when it hasn't moved for a week, so it doesn't get stuck over the summer.
- **Follows a weekly schedule**, if you want one.
- **Puts safety first**, with hard limits, frost protection and a watchdog.
- **Shows its reasoning.** The panel says why each valve is where it is.

**What it doesn't do**

- It doesn't learn, predict or plan. The same situation gives the same result, and every setting is yours.
- It doesn't switch your boiler or your air conditioner.
- It doesn't control other thermostat integrations.

## Requirements

- Home Assistant 2026.6 or newer.
- A temperature sensor in each room, away from the radiator.
- A TRV per room with a `climate` entity and a `number` entity for the valve's opening degree. One with a closing degree too, like the Sonoff TRVZB, is best: it's held more safely.
- Optional: an outdoor temperature sensor, window and inside door sensors, a humidity sensor in the bathroom, an air conditioner, and power plugs on devices that give heat.

## Installation

1. In HACS, open ⋮ → **Custom repositories** and add `https://github.com/WCAve/Thermomancer` as an **Integration**.
2. Install **Thermomancer**. For the 1.0 alpha, pick the newest `v1.0.0a…` version instead of the default one.
3. Restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Thermomancer**. You can pick an outdoor temperature sensor here.

Or copy `custom_components/thermomancer` from a release into your `config/custom_components/` folder and restart.

## Adding a room

> [!IMPORTANT]
> First switch off Versatile Thermostat, Better Thermostat or anything else that controls the same TRV. Otherwise they fight over the valve, and Thermomancer stops after three corrections within an hour.

On the Thermomancer entry, choose **Add room** and pick the room's temperature sensor, TRV and valve entities, plus any optional sensors. **The room starts heating right away** with the standard settings. To only watch it first, switch on its *Only record* switch.

Each room is a device with:

- a **thermostat**, `climate.<room>`;
- a **Valve position** sensor: how far the valve is open. Use this rather than the TRV's own opening degree, which Thermomancer uses in its own way;
- a **Measure dead band** button;
- its **settings**.

To change a room's name or devices later, choose **Reconfigure** on the room.

## Using the thermostat

- **Heat** holds the temperature you set, day and night, until you change it.
- **Off** holds the room at *Never colder than*. Safety rules keep working.
- **Presets:** comfort, eco, and away (*Never colder than*).

### A weekly schedule

Switch on *Follow a schedule*. The room then switches to comfort at 07:00 and to eco at 23:00, until you set your own schedule. A temperature set by hand lasts until the schedule's next change.

```yaml
action: thermomancer.set_schedule
target:
  entity_id: climate.bedroom
data:
  schedule:
    - {days: [mon, tue, wed, thu, fri], time: "06:30", preset: comfort}
    - {days: [sat, sun], time: "08:30", preset: comfort}
    - {time: "22:30", preset: eco}
```

To have the room warm *at* that time, set *Preheat time for the schedule* to the minutes the room needs. It only brings warmer temperatures forward, never colder ones.

## Settings

The settings are entities on the room's device page, under **Configuration**. A change applies right away, and you can also use them on dashboards and in automations. Temperatures that contradict each other are refused with a message; valve openings are yours to set as you like.

| Setting | What it does | Default |
|---|---|---|
| Comfort temperature | The comfort preset | 21 °C |
| Eco temperature | The eco preset | 18 °C |
| Never colder than | The lowest target, also held when Off | 17 °C |
| Never warmer than | The highest target you can set | 24 °C |
| Dead band | The opening up to which the radiator gives no heat | 12% |
| Dead band measurement wait per step | How long the measurement waits at each opening | 40 min |
| Valve opening without heating | The valve stays at least this far open, even when no heat is needed | 0% |
| Smallest valve opening while heating | When heat is needed, the valve opens at least this far | 0% |
| Largest valve opening | Heating never opens the valve further | 100% |
| Preheat time for the schedule | Start this long before a warmer scheduled temperature | 0 min |
| Follow a schedule | Use the weekly schedule | off |
| Detect open windows | Treat a sudden drop in temperature as an open window | on |
| Exercise the valve | Move a valve that sat still for 7 days | on |
| Warn when the target can't be reached | Tell you when the radiator can't keep up | on |
| Only record | Leave the TRV to its own thermostat and only record | off |

If the valve openings conflict, *Largest valve opening* wins. With that at or below the dead band, the radiator gives no heat, except for frost protection.

With *Valve opening without heating* above the dead band, the radiator always gives some heat, so the room can get warmer than its target.

### Measuring the dead band

A radiator valve gives nothing at all up to some opening, the *dead band*, often between 10% and 25%. A correct value keeps the temperature steadier.

Press **Measure dead band** when the building's water is hot and it's fine for the room to cool for a while: a dead band of a few percent takes 2 to 6 hours, a high one most of a day. The valve stays shut until the radiator has cooled down (at most 3 hours; time it was already shut counts), then opens a little further each step, up to 40%, until the TRV's sensor reads 0.5 °C warmer. The result is filled in as the room's *Dead band*, and you get a notification.

- It stops when you press the button again, change the thermostat or a setting that affects heating, when a safety rule takes over, when the room gets colder than *Never colder than*, or when Home Assistant restarts. The dead band then stays as it was.
- If your radiator warms up slowly, use a longer wait per step. With too short a wait, the result comes out too high.
- A TRV that sits away from its radiator may never feel it get warm. Then nothing changes.

You can also set it by hand: lower it if the room overshoots at small openings, raise it if the radiator stays cold until the valve is well open.

### Exercising the valve

A valve that stays in one place for months can get stuck. When a valve hasn't moved for 7 days, Thermomancer moves it fully open and shut once, about 2 minutes each, between 10:00 and 20:00, also when the thermostat is Off. It ignores *Largest valve opening*, because the point is a full stroke, and waits while a safety rule holds the valve.

## Safety

These rules always go before the controller, in this order:

1. **Frost:** below 12 °C the valve opens fully, even with a window open.
2. **Open window:** the valve shuts.
3. **Room sensor stopped reporting:** the valve holds a modest opening until it's back.
4. **Too hot:** above 27 °C the valve shuts.
5. **Air conditioner cooling:** the valve shuts.

When Home Assistant stops, or Thermomancer is removed or gives up, it leaves the TRV in frost protection: shut, unless the TRV itself measures less than 7 °C. If Home Assistant crashes, the valve stays where it was until it's back.

[How it works](https://github.com/WCAve/Thermomancer/blob/main/docs/how-it-works.md) has the details: the controller, how the TRV is held, window detection and the watchdog.

## Panel and cards

They come with the integration; there's nothing to add under dashboard resources.

**The Thermomancer panel**, in the sidebar, shows for each room why the valve is where it is, charts of 6 hours to 30 days, when it heated, data health, and an export to CSV or JSON. It only shows things; you change settings with the entities.

**Thermostat card**, with a ring you can drag:

```yaml
type: custom:thermomancer-thermostat-card
entity: climate.bedroom
ring_step: 0.5       # °C per step when dragging the ring
button_step: 0.5     # °C per press of − and +
show_presets: true   # comfort / eco / away buttons
```

Drag from anywhere on the ring with a mouse or pen; a click changes nothing. On a touch screen, use − and + or the presets, so scrolling the page never changes the temperature.

**Room card**, with the last 24 hours; click it to open the panel:

```yaml
type: custom:thermomancer-card
room: <room id>   # optional, the first room otherwise
```

## When something is wrong

Thermomancer raises an issue under **Settings → System → Repairs**, which clears by itself once the problem is gone:

- **The room can't reach its target.** The valve has been as far open as it may go for 3 hours, and the room is still more than 0.3 °C too cold. The water may not be hot enough, the valve may be stuck, or the radiator may be too small.
- **The room sensor** is unavailable or hasn't reported for 3 hours.
- **The TRV** or its valve entity has been unavailable for 30 minutes, or valve changes haven't got through for 5 minutes.
- **The TRV measures wrongly**, because of a temperature offset or its external sensor setting. A **Fix** button puts it right.
- **The TRV reads close to 7 °C**, so it may open the valve by itself.
- **The air conditioner** is unavailable, or its readings contradict each other.

For anything else, the panel's *Why the valve is at …* is the best place to start. The integration's **Download diagnostics** has the full picture.

## Your data

Thermomancer records each room every minute in its own database, `thermomancer/observations.db` in your configuration folder. Nothing leaves your home. After three months, minutes are merged into steps of 5 minutes. After 2 years, recordings are deleted; change that with **Reconfigure** on the Thermomancer entry (1, 2 or 5 years, or forever). Three rooms take a few tens of megabytes a year.

Deleting the integration deletes the database too.

## Coming from 0.16

Up to 0.16, Thermomancer learned a model of each room, ran experiments (séances) to do so, and could plan ahead. In practice the PI controller did nearly all the work, and the learning made things harder to understand and to fix. Version 1.0 removed it.

- Your rooms, target temperatures, schedules and recordings carry over, and so do dead bands that a séance measured.
- The séance, model and forecast entities are removed. Check your dashboards and automations for them.
- Settings moved from the room's form to entities on its device page.

See the [changelog](https://github.com/WCAve/Thermomancer/blob/main/CHANGELOG.md) for everything that changed.

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
ruff check . && ruff format --check .
pytest
```

Every pull request runs Hassfest, HACS validation, Ruff and the test suite. [CLAUDE.md](CLAUDE.md) has the design rules and the code layout.

## License

[MIT](LICENSE)
