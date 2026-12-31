# Thermomancer

*A multi-room thermostat for Home Assistant that drives your radiator valves from a real room sensor.*

[![Validate](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml)
[![Tests](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [!NOTE]
> **Personal project, 100% vibe-coded.** I build Thermomancer for my own home, and all of its code is written by AI with me steering. You're welcome to use it, but I don't offer support, and issues and feature requests may go unanswered. It comes with **no warranty of any kind** (see the [MIT licence](LICENSE)): you use it at your own risk, including any effect on your heating, comfort or energy bill.

Thermomancer is a multi-room heating controller for apartments and houses with a central boiler and smart radiator valves (TRVs). It reads a temperature sensor in each room, and a small PI controller decides how far the radiator valve opens. That works better than the TRV's own thermostat, which measures the temperature right next to the hot radiator.

It is meant to replace thermostat integrations like Versatile Thermostat or Better Thermostat entirely. Everything is in one integration: the thermostats, the dashboard cards and the notifications. You don't need any extra automations or helpers.

Up to version 0.16, Thermomancer also learned a model of each room and could plan ahead with it. In practice the PI controller did nearly all the work, and the learning made things harder to understand and to fix, so version 1.0 removed it.

## What it does

- **Heats from your room sensor**, with a PI controller per room and direct control of the valve position (for example Sonoff TRVZB).
- **Allows for other heat.** Pick power plugs of devices that warm the room (PCs, an oven), and it eases off while they run.
- **Doesn't fight the air conditioner.** The radiator stays shut while a room's air conditioner cools. Thermomancer never switches the air conditioner itself.
- **Notices open windows**, from contact sensors or from a sudden temperature drop.
- **Follows a weekly schedule if you want one**, and can start heating a fixed time before it.
- **Puts safety first.** Hard limits, frost protection, a watchdog, and a safe state whenever something looks wrong.
- **Shows its reasoning.** The panel says why each valve is where it is.

> [!IMPORTANT]
> Thermomancer never controls other thermostat integrations. Disable Versatile Thermostat, Better Thermostat or similar for a room before adding it, or they will fight over the valve (Thermomancer then stops after three corrections).

## Settings

A room's settings are entities, under *Configuration* on its device page (Settings → Devices & services → Thermomancer → the room's device). You can also put them on a dashboard or change them from an automation; a change applies right away.

- **Temperatures:** *Comfort temperature*, *Eco temperature*, *Never colder than* and *Never warmer than*.
- **Valve:** *Dead band*, *Valve opening without heating*, *Smallest valve opening while heating*, *Largest valve opening*, and *Dead band measurement wait per step*.
- **Schedule:** *Follow a schedule* and *Preheat time for the schedule*.
- **Other:** *Detect open windows*, *Exercise the valve*, *Warn when the target can't be reached* and *Only record*.

Settings that contradict each other, such as a comfort temperature above *Never warmer than*, are refused with a message. The room's form (⋮ → Reconfigure) is only for its name and devices. A new room starts heating with the standard settings; switch on *Only record* if it shouldn't.

## Heating

Every room gets a thermostat (`climate.<room>`) with three presets: comfort and eco (set per room) and away (the room's *Never colder than*). A temperature or preset you set holds, day and night, until you change it. If you want a weekly schedule, switch on *Follow a schedule* (off by default). The room then follows comfort from 07:00 and eco from 23:00 until you set your own, and a temperature set by hand lasts until the schedule's next change. To set the schedule, call `thermomancer.set_schedule` (only for a room that follows one), for example:

```yaml
action: thermomancer.set_schedule
target:
  entity_id: climate.slaapkamer
data:
  schedule:
    - {days: [mon, tue, wed, thu, fri], time: "06:30", preset: comfort}
    - {days: [sat, sun], time: "08:30", preset: comfort}
    - {time: "22:30", preset: eco}
```

To have the room warm *at* the scheduled time instead of starting then, set *Preheat time for the schedule* to the number of minutes the room needs. It is 0 (off) by default, and only brings warmer temperatures forward, never colder ones. The thermostat keeps showing the schedule's own target meanwhile.

### The controller

The PI controller asks for a share of full heat. It looks at how far the room is below its target, and at what the room has needed lately; that second part is what holds the temperature steady, and it survives restarts. Other heat sources take off 25% per kW, at most 30%, so an oven never blocks heating. While a safety rule holds the valve, the controller sits out, so the room doesn't overshoot after a window closes.

A valve curve turns that share into an opening, because a radiator valve gives nothing at all up to some opening, the *dead band*, and most of its heat soon after. Half the heat takes only about 10 points more than the dead band, so control works in small steps where they matter. The dead band is 12% unless you change *Dead band*, or have it measured (see below). If a room overshoots at small openings, lower it; if it stays cold until the valve is well open, raise it.

### Measuring the dead band

Press **Measure dead band** (a button on the room's device page) to let Thermomancer find it. The valve stays shut until the radiator has cooled down (at most 90 minutes), then opens 4%, 6%, 8% ... up to 40%, until the TRV's own reading rises 1 °C. The step before that gave no heat: that is the dead band, and it is filled in as the room's setting. You get a notification with the result. It waits 20 minutes at each opening; change that with *Dead band measurement wait per step*. A slow radiator needs longer: with too short a wait the valve has already opened further by the time the warmth shows, and the result comes out too high.

It takes a few hours and the room cools meanwhile, so pick a moment when that's fine and the building's water is hot. It stops, and heating carries on as usual, when you change the thermostat or press the button again, when a safety rule takes over, when the room drops below *Never colder than*, or when Home Assistant restarts. A TRV that sits away from its radiator may never feel it get warm; then nothing changes. It only ever runs when you start it.

### Limits on the valve

Three settings per room say how far the valve may open:

- *Smallest valve opening while heating*: when the room needs heat, the valve opens at least this far.
- *Valve opening without heating*: the valve stays at least this far open, also when the room is warm enough. Above the dead band the radiator then keeps giving some heat, so the room can get warmer than its target.
- *Largest valve opening*: heating never opens the valve further.

An open window, a cooling air conditioner, a room above 27 °C and the dead band measurement still shut the valve fully, and so does frost protection of the TRV when Thermomancer lets go of it. The largest opening can keep a strong radiator quiet or stop it from overheating the room. A room below 12 °C still opens it fully. By default there are no limits (0%, 0% and 100%).

### Exercising the valve

A radiator valve that stays in one place for months, such as shut all summer, can get stuck. When a valve hasn't moved at all for 7 days, Thermomancer moves it fully open and shut once, about 2 minutes each, between 10:00 and 20:00, also with the thermostat Off. It ignores *Largest valve opening*, because the point is a full stroke. It waits while a safety rule holds the valve (an open window, a cooling air conditioner, a room above 27 °C) and runs as soon as that ends. Switch it off per room with *Exercise the valve*. A room set to *Only record* is left alone.

### How Thermomancer holds a TRV

A Sonoff TRVZB has two valve settings: the *opening degree*, where the valve goes while the TRV wants to heat (its own sensor reads below its setpoint), and the *closing degree*, where it goes otherwise. While Thermomancer holds a TRV, it sets the TRV's own setpoint to **7 °C** and the opening degree to 100%. The TRV's sensor never reads that low in normal life, so it never wants to heat, and the valve sits wherever the closing degree puts it: Thermomancer steers the valve with the closing degree alone.

That 7 °C is a frost backstop. If Home Assistant crashes or the power goes out and the room gets really cold, the TRV opens fully by itself. It doesn't guard against overheating: after a crash the valve stays where Thermomancer last put it until Home Assistant is back. If a TRV's lowest setpoint is above 7 °C, that is used instead.

A TRV without a closing-degree entity is held the old way: setpoint 30 °C, so it always wants to heat, and Thermomancer steers the opening degree.

The frost backstop only works if the TRV reads its real temperature. A *local temperature offset* (often left behind by Versatile Thermostat's auto-calibration) or the TRV's *external temperature sensor* switch can make it think it's freezing, and it then opens the valve fully by itself. Thermomancer raises a Repairs issue for either, with a Fix button (see [Repairs](#repairs)).

A valve change that doesn't get through (a Zigbee timeout, a TRV that's asleep) is retried every minute; control carries on meanwhile. If the TRV doesn't accept the takeover itself, whatever did change is put back and the takeover is tried again a minute later.

### Only record

To leave a room's TRV to its own thermostat, switch on *Only record*. Thermomancer then gives the TRV its own settings back (as they were before Thermomancer first took it over) and keeps recording, but moves nothing; the thermostat shows why (`blocked_reason: learn_only`). Heat, Off and the target you set are remembered for when you switch it off again.

### Heat, Off and the safety rules

**Heat** holds the temperature you set (or follows the schedule, if the room has one). **Off** doesn't switch anything off: it holds the room at its *Never colder than* temperature, and Heat goes back to the temperature you set (with a schedule: to the schedule, or to a temperature you set by hand that is still running). Thermomancer never sends "off" to a TRV, anywhere: Sonoff TRVZBs ignore valve positions after that and may start heating on their own. Where it would have to, it turns the TRV down to its lowest setpoint instead. Safety rules always win: frost protection (even with a window open), a hard maximum of 27 °C, an open window closes the valve, an air conditioner that is cooling keeps it shut, and a room sensor that stops reporting holds the valve at 30% of full heat (about 17% open on the standard curve). A sensor counts as stopped when it goes unavailable or hasn't reported for 3 hours; after one hour without a report while the TRV's own reading has moved 1 °C or more, control already keeps the valve at no more than 30% of full heat and waits for a fresh reading. A sensor that is silent in a steady room (the TRV's reading steady too) is left alone. A window counts as open when a window sensor says so, or, unless you switch *Detect open windows* off, when the room drops 0.5 °C within 6 minutes; that lasts until the temperature rises 0.2 °C again, and at most 45 minutes. Detection pauses while an air conditioner in the room heats or cools or a shower runs, for 15 minutes after either, and for 15 minutes after an inside door opens, because each of those drops the room just as fast. Inside doors (*Inside door sensors* in the room's settings) never stop heating. A shower is recognised from a bathroom's humidity sensor: a sudden rise of at least 8% within 5 minutes, to 12% above the hour before. Any outside change to the valve, the opening degree or the TRV's setpoint, or switching the TRV off, is put right and you're told; after three within an hour, control stops and leaves the radiator in frost protection until you press Heat or Off.

The radiator also stays shut while the room's air conditioner is cooling, whatever the target, so the two never work against each other. That goes for *Never colder than* too: an air conditioner set colder than that wins until it stops. Frost protection still applies.

### When Thermomancer lets go

Whenever Thermomancer lets go of a TRV in a room it heats, it leaves it in **frost protection**: the TRV's setpoint at 7 °C, opening and closing degree at 100%, so the valve is shut unless the TRV's own sensor drops below 7 °C. That happens when Home Assistant shuts down or restarts (Thermomancer takes the room again right after), when you disable, reload or delete Thermomancer, when the watchdog trips, and when it stops after repeated outside changes. A TRV is never left at a random opening with nothing controlling it. Only a room set to *Only record* gets the TRV's own settings back, because there the TRV is meant to regulate the room.

A watchdog checks every minute that each room's control step still completes; after 10 minutes without one, it lets go, stops heating that room and notifies you (press Heat or Off to start again). At shutdown the hand-back happens first thing, before Home Assistant stops Zigbee, and takes at most 15 seconds; a TRV that doesn't confirm in time is handled as soon as Home Assistant starts again. Once a room starts letting go, no valve change still on its way can land. If Home Assistant crashes or the host goes down, the TRV stays as it was until Home Assistant is back.

## Repairs

Thermomancer raises an issue under **Settings → System → Repairs**, which clears by itself once the problem is gone, when:

- a room can't reach its target: heating control has had the valve fully open (or at its *Largest valve opening*) for 3 hours and the room is still more than 0.3 °C below the target. The radiator can't deliver more (water not hot enough, a stuck valve, a radiator too small for the target). You also get a notification; Thermomancer keeps heating. Switch this warning off for a room with *Warn when the target can't be reached*;
- a room temperature sensor hasn't reported for 3 hours, or is unavailable;
- a TRV or its valve entity has been unavailable for 30 minutes;
- valve changes haven't got through to the TRV for 5 minutes;
- a TRV held at the frost backstop has a temperature offset, or uses its external temperature sensor. The **Fix** button sets the offset to 0 or switches the external sensor off, after you confirm;
- a TRV held at the frost backstop reads less than 2 °C above its 7 °C setpoint, so it may open the valve by itself.

If the observation database can't be read at startup, Thermomancer moves it aside, starts a new one and tells you; heating carries on.

## Recordings

Thermomancer records each room every minute in its own database (`thermomancer/observations.db` in your configuration folder), separate from Home Assistant's recorder. The panel's charts and export use it. Every night it tidies up:

- minutes older than three months are merged into one row per 5 minutes (minutes from the séances of before 1.0 after a year);
- recordings older than *Keep recordings for* (Settings → Devices & services → Thermomancer → Reconfigure; 1, 2 or 5 years, or forever; 2 years by default) are deleted.

Once merged, a year of three rooms takes a few tens of megabytes.

## Card and panel

Both ship with the integration; there is nothing to add under dashboard resources.

- **Thermomancer** in the sidebar shows every room: what it's doing now, **why the valve is where it is** (a safety rule, or the PI controller's own sum: how far below target, what it built up over time, how much it holds back for other heat, the heat it asks for, and the opening that gives that), 6 hours to 30 days of telemetry, a timeline of when it heated, data health, and CSV/JSON export of the raw rows.
- **Thermomancer card** in the dashboard card picker shows a room's last 24 hours, and opens the panel when clicked:

```yaml
type: custom:thermomancer-card
room: <room id>   # optional, the first room otherwise
```

- **Thermomancer thermostat** is a thermostat card with a thick ring that fills up to the target. With a mouse or pen, grab the ring anywhere and drag around it: the target moves by how far you drag, from where it was, and a click changes nothing. On a touch screen the ring is left to scrolling the page; use − and + or the presets. Everything can be set in the card editor:

```yaml
type: custom:thermomancer-thermostat-card
entity: climate.slaapkamer
ring_step: 0.5       # °C per step when dragging the ring
button_step: 0.5     # °C per press of − and +
show_presets: true   # comfort / eco / away buttons
```

For your own dashboards and automations, each room also has a **Valve position** sensor: how far the valve is open, in %. Use this rather than the TRV's opening degree, which Thermomancer keeps at 100% while it steers with the closing degree.

## Installation

### HACS (custom repository)

1. In Home Assistant, open **HACS** → ⋮ → **Custom repositories**.
2. Add `https://github.com/WCAve/Thermomancer` with category **Integration**.
3. Install **Thermomancer** and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Thermomancer**, and optionally pick your outdoor temperature sensor.
5. On the Thermomancer entry, choose **Add room** for each room.

### Manual

Copy `custom_components/thermomancer` into your Home Assistant `config/custom_components/` folder and restart.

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
