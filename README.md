# Thermomancer

*A self-learning thermostat for Home Assistant that reads the future of your rooms.*

[![Validate](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/validate.yml)
[![Tests](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml/badge.svg)](https://github.com/WCAve/Thermomancer/actions/workflows/tests.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> [!WARNING]
> **Early development.** Thermomancer records your rooms, runs séance experiments when you start one, and learns a model of each room from them. It heats each room from the room sensor unless you set the room to *Learn only*; the predictive planner takes over from a simple PI controller once the room's model has passed a week of shadow mode.

> [!NOTE]
> **Personal project, 100% vibe-coded.** I build Thermomancer for my own home, and all of its code is written by AI with me steering. You're welcome to use it, but I don't offer support, and issues and feature requests may go unanswered. It comes with **no warranty of any kind** (see the [MIT licence](LICENSE)): you use it at your own risk, including any effect on your heating, comfort or energy bill.

Thermomancer is a multi-room heating controller for apartments and houses with a central boiler and smart radiator valves (TRVs). Instead of tuning a fixed formula, it learns a physical model of each room and plans valve openings ahead of time. The model covers how fast a room heats, how fast it loses heat to the outside, and how much warmth comes from other sources with a power meter, such as a PC.

It is meant to replace thermostat integrations like Versatile Thermostat or Better Thermostat entirely. Everything is in one integration: the thermostats, the learning, the dashboard card and the notifications. You don't need any extra automations or helpers.

## Why

Formula-based thermostats (TPI, PID) work with one or two tuned coefficients. They don't know that your gaming PC puts 300 W into the bedroom, or that the living room keeps radiating heat for hours after the valve closes. The result is overshoot, undershoot and endless re-tuning. Thermomancer models those effects directly.

## Planned features

- **Learned thermal model per room.** A small grey-box model with two nodes, room air and radiator, refitted every night and after every séance.
- **Predictive control.** It plans valve openings for the next few hours, so it stops heating before the room reaches its setpoint instead of after. A simple PI controller takes over whenever the model isn't trusted.
- **An air conditioner.** Pick it per room, with its compressor frequency, power and defrost sensor if it has them. Thermomancer records when it heats or cools (fan only doesn't count), leaves defrosts out of learning, and adds heating and cooling terms to the model once they have proven themselves on held-out data. It never switches the unit.
- **Other heat sources.** Power plugs (PCs, heaters) and the outdoor temperature go into the model.
- **Inside doors and showers.** Door sensors on doors to other rooms (the hallway, the bathroom) and a bathroom's humidity sensor are optional inputs: the model learns how much heat an open door costs and how much a shower adds, and uses each only once it has proven itself on held-out data.
- **The building's water.** Without any extra sensor, the model can learn that the water is hotter when it's colder outside and cooler during the building's night setback. With a temperature probe on a radiator's supply pipe (set once, under the hub's settings), it uses the real water temperature instead.
- **Window detection.** From contact sensors, or from a sudden temperature drop.
- **Direct valve control.** For TRVs that expose a valve position (for example Sonoff TRVZB `valve_opening_degree`), with a fallback to setpoint control for other TRVs.
- **Continuous learning.** Every minute Thermomancer heats a room teaches it something, so the model keeps improving and follows the seasons on its own.
- **Séance mode.** While you're away, Thermomancer runs heating experiments that you start yourself, so it learns faster and sees conditions everyday heating rarely reaches. You tell it when you'll be back, and the room is at temperature by then.
- **Confidence tracking.** If the model's predictions start drifting, for example because furniture moved or the season changed, you get a notification suggesting another séance.
- **Built-in Lovelace card and sidebar panel.** These show the forecast, the learned parameters and the confidence for each room, with no separate install.
- **Safety first.** Hard limits on temperature and valve position, and frost protection. If anything looks wrong, Thermomancer falls back to a safe state.

## Séance mode

Thermostats keep rooms at a steady temperature, so the history they leave behind says little about how a room heats up or cools down. Thermomancer learns from its own heating anyway, but a séance generates the missing information on purpose.

**When to run one.** Thermomancer keeps track of which conditions it has seen enough of, counting only stretches of at least half an hour with a known valve: the radiator at (nearly) full power (4 hours needed), the valve shut (6 hours) and the valve slightly open, up to 35% (4 hours). When one falls short, the panel's séance section says which and why, and once a room has recorded for a day you get a notification suggesting a séance, at most once a week. You always start it yourself.

**Planning one.** Open the **Séance planner** on the Thermomancer panel, pick the room, and fill in:

- **Start**: when the experiments begin, for example when you leave tomorrow morning. Leave it empty to start now.
- **Back by**: when you'll be home again.

Then press **Plan séance** (or **Start séance now**). A planned séance waits until its start time and then starts by itself, also after a restart; the room's thermostat card shows it as planned. **Cancel plan** forgets it. Reheating starts a few hours before *Back by* (3 hours until the model has learned its own lead), and at least 30 minutes of experiments must fit before that, so a plan that's too short is refused with the reason. The same works without the panel: set the room's **Séance start** and **Séance back by** entities and switch **Séance** on, or call `thermomancer.plan_seance` with `start` and `end` (and `thermomancer.cancel_seance` to cancel).

**What it does.**

1. At the start, Thermomancer takes over the TRV and drives the valve itself (see **How Thermomancer holds a TRV** below), heating control pausing meanwhile.
2. It runs targeted tests, each with a clear answer, instead of random valve steps (which never settle and carry heat over from one step to the next):
   - **Opening test**, the first time (and again after 60 days), when at least 3 hours fit before the reheat: with the valve shut until the TRV's reading has settled (at most 90 minutes), it opens the valve 4%, 6%, 8% ... up to 40%, 20 minutes each, until the TRV's reading rises 1 °C. Radiator valves pass nothing at all below some opening (on the radiators measured so far somewhere between 12% and 25%). The result, the room's *dead band*, is the last step that gave no heat; you get a notification, the panel shows it, and from then on heating control and the model never ask for an opening inside it. A TRV whose reading never rises (one mounted away from the radiator) gives no answer, and the standard dead band (12%) stays. You can also set the dead band yourself with *Valve opens at (dead band)* in the room's settings; that goes before any measurement.
   - **Cool-down test**: the valve stays shut and the room cools. The panel shows how fast it loses heat to outside (its time constant).
   - **Warm-up test**: the reheat (step 3) measures how long the room takes to start warming and how fast it then warms.
   The room never goes below *Never colder than* or above *Never warmer than*, and a room within 0.5 °C of *Never warmer than* skips the opening test. An open window closes the valve.
3. Before you're back, it opens the valve fully until the room reaches *Temperature when you're back*. Then heating control takes the room over again, straight from the séance. If the room is still warmer than that when reheating would start, there is nothing to reheat: the séance keeps the valve shut until the room cools to that temperature (then it's done) or *Back by* arrives. Until a warm-up has been measured, reheating starts 3 hours early (configurable per room). After that, Thermomancer judges every minute from the room's temperature how long the reheat needs (with a quarter extra and 15 minutes to spare), so it starts as late as it can.

The séance stops early if you switch it off or the room sensor stops reporting for 3 hours (or goes unavailable); heating control then carries on. Many sensors only report when the temperature changes, so a steady room can stay silent for hours. Silence alone changes nothing: only when the sensor has said nothing for an hour while the TRV's own reading has moved 1 °C or more since its last report does the séance carry on with the valve at no more than 30% of full heat, which a live sensor soon reports on. If something else moves the valve, changes the TRV's setpoint or switches it off, Thermomancer puts its own settings back and tells you; after three times within an hour it stops and leaves the radiator in frost protection (see **When Thermomancer lets go** below). If Home Assistant restarts or Thermomancer reloads while one is running, the TRV goes to frost protection for the restart and the séance resumes by itself once the TRV, the room sensor and the first model fit are back, with the same *Back by* time. It gives up, and says so, if *Back by* has passed, there's no longer time for 30 minutes before the reheat, or the TRV or sensor doesn't come back within 30 minutes. Switching the séance off yourself never resumes.

> [!IMPORTANT]
> Thermomancer never controls other thermostat integrations. Disable Versatile Thermostat, Better Thermostat or similar for a room before starting a séance there, or they will fight over the valve (Thermomancer then stops after three corrections). You get a notification every time a séance ends.

### Guided séances

The séance's own tests follow a fixed script. Something that can reason about the readings, such as Claude connected to Home Assistant through MCP, can choose the steps instead. Start or plan a séance as usual, then:

```yaml
action: thermomancer.guide_seance
target:
  entity_id: climate.slaapkamer
data:
  valve: 16           # percent open
  hold_minutes: 20    # 5 to 60
  reason: "Nothing at 12%, so trying 16%"
```

`thermomancer.seance_status` (it returns a response and changes nothing) gives the limits, when the reheat starts, what decides the valve now and the last three hours of readings in 5-minute steps. `guide_seance` returns the same when you ask for a response.

Only the choice of the valve is handed over. Thermomancer still does the writing, and *Never colder than*, *Never warmer than*, an open window, a silent room sensor and the reheat before *Back by* go before any instruction (`decided_by` in the status says which one did). A new instruction replaces the last; when one runs out without a successor, the séance's own tests carry on, an interrupted opening test from its start if there's still time. After a restart the séance resumes unguided until the next instruction. Guided minutes teach the model like any other séance minute, but they don't set the room's dead band: only the opening test does.

## Learning

After every séance, every night at 03:17, and whenever you press **Learn now**, Thermomancer fits a small model of each room to up to 60 days of its own recordings. Recent data weighs more: a recording three weeks old counts half as much as today's, so the model follows the seasons. The fit runs in the background, so Home Assistant isn't slowed down. The model has two temperatures, the room air and the radiator (as the TRV's own sensor sees it):

- the room warms from the radiator and from other heat sources, and loses heat to the outside;
- the radiator warms with the valve opening and gives its heat to the room.

Two things about real radiators are built in. A radiator valve passes most of its water in the first part of its travel, so the model learns a valve curve: how much of a fully open valve's heat 10%, 20% or 35% give (on the radiators measured so far, 10% gave about half and 20% about all of it). And a building boiler usually sends hotter water when it's colder outside, so the heat a fully open valve brings may depend on the outdoor temperature; that part is only used when it predicts better on held-out data. A room's walls and furniture can be a second store of heat: the air warms within minutes, then levels off while the walls soak the heat up. With at least 72 hours of data, that part too is used only when it predicts better on held-out data. The heat lost to outside is gently pulled towards a plausible value, because in winter the outdoor temperature changes too little to tell it apart from other steady losses.

A few inputs help it further, each kept only when it predicts better on held-out data. **Inside doors**: with door sensors on a room's doors to other rooms, it learns how much an open door costs. **Showers**: with a humidity sensor in the bathroom, a sudden rise of at least 8% within 5 minutes, to 12% above the hour before, counts as a shower, a burst of heat it otherwise couldn't explain. The shower ends when the humidity has dropped 3% below its peak (the water stopped), drops back under that line, or after 45 minutes. **Night setback**: it tries a few night windows (22:00 to 06:00, 23:00 to 06:00 and so on) to see whether the building's water is cooler at night. **Supply-pipe probe**: with a temperature probe on a radiator's incoming pipe (*Supply water temperature* in the hub's settings), the radiator's heat follows the real water temperature, which replaces the outdoor and night guesses. Until the model has a term for showers or the air conditioner, those minutes and the half hour after are left out of its training, so one hot shower can't bend everything else it has learned; they still count when it tests whether such a term would help.

The model is first fitted on 5-minute changes, then refined on what it is judged by: rolled forward for 3 hours from many starting points, its errors against what really happened are made as small as possible. The refinement, too, is only kept when it predicts better on held-out data. A model that can't yet say how the valve heats the room (only data with the valve shut, say) isn't used for anything.

The radiator part needs the real valve position. That is known whenever Thermomancer holds the valve: during a séance, and all the time it heats the room. In a room set to *Learn only*, the TRV moves its valve internally and nobody knows where it is, so only séances teach the radiator part there. Every recorded minute still helps with the room part.

So séances aren't required: a room that Thermomancer heats learns from everyday life, the daily drop to eco and back to comfort included. Séances make it faster and better, because they push the room through conditions everyday heating rarely produces, such as heating flat out from cold or a long stretch with the valve shut.

The model is then tested on data it hasn't seen: the hours with a known valve are cut into blocks, each block is predicted by a model fitted without it, and 1-hour and 3-hour forecasts are compared with what happened, and with simply assuming *the temperature stays the same*. This test needs at least 8 hours with a known valve.

| Entity | What it shows |
|---|---|
| **Model confidence** | 0 to 100%: accuracy at 3 hours, how much better than "stays the same" it does, and how much data it has: full marks at 24 séance hours, or 72 hours of everyday heating, or a mix (an hour of heating counts a third of a séance hour, because it varies less). The attributes hold the errors, the fitted coefficients and the learned reheat lead. |
| **Valve position** | How far the valve is open, in %, while Thermomancer holds the TRV (unknown in a room set to *Learn only*). Use this on dashboards rather than the TRV's opening degree, which Thermomancer keeps at 100% while it steers with the closing degree. |
| **Warm-up time** | Minutes to reach the return temperature from right now with the valve fully open. |
| **Heat loss** | Watts lost to the outside per °C of difference. Only known when a heat source with a power sensor (such as a PC plug) varied during the recordings. |
| **Cooling time constant** | Hours for the room to cover 63% of the gap to the outdoor temperature with the heating off. |
| **Learn now** | Refit the model straight away. |
| **Predicted temperature in 1 hour / 3 hours** | The model's forecast from now. While Thermomancer heats the room: with heating control doing what it will do (its plan, or the PI controller). Otherwise with the current heating effort held. |
| **Shadow error** | How far off 3-hour predictions were over the last 7 days (attributes: 1-hour error, the "stays the same" baseline and whether the shadow check passed). |

Once 3-hour predictions on unseen séances are within ±0.3 °C, and better than "stays the same", the model has passed its accuracy check. Séances then start reheating based on the model instead of the fixed 3 hours. The lead is the predicted warm-up from the bottom of the comfort band, plus 20% and 15 minutes, kept between 1 and 6 hours. You get a notification after every séance with what it learned. The diagnostics download on the integration page contains everything too.

## Shadow mode

Every 5 minutes, Thermomancer replays its model over the last 1 and 3 hours, using the inputs that really occurred, and compares the result with the room temperature now. When the valve position is known (during a séance, or later when Thermomancer controls the room), the whole model is tested. Otherwise the TRV moved its valve by itself, so the measured radiator temperature is fed in and only the room part is tested. A full week of 3-hour errors (at least 1,000 of them) within ±0.3 °C, better than "stays the same", passes the shadow check that the predictive planner waits for.

## Heating

Every room gets a thermostat (`climate.<room>`) with three presets: comfort and eco (set per room) and away (the room's *Never colder than*). A temperature or preset you set holds, day and night, until you change it. If you want a weekly schedule, switch on *Follow a schedule* in the room's settings (off by default). The room then follows comfort from 07:00 and eco from 23:00 until you set your own, and a temperature set by hand lasts until the schedule's next change. To set the schedule, call `thermomancer.set_schedule` (only for a room that follows one), for example:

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

Thermomancer heats every room by default. It controls the valve from your room sensor right away with a PI controller (which eases off when other heat sources are on: 25% less heat per kW, at most 30%, so an oven never blocks heating). The PI controller asks for a share of full heat, and a valve curve turns that into an opening: a curve that gives no heat up to the room's dead band (measured by a séance's opening test, 12% until then) and half the heat about 10 points above it, or the room's own learned curve once its model has passed shadow mode. So control works in small steps where they matter, instead of being nearly on/off below 30%. With *Use the learned model* switched off in a room's settings, that room always uses the PI controller with the standard curve: useful for a radiator the model can't see well, such as one whose TRV sits away from it. The PI controller remembers what the room needs to hold its temperature, across restarts and séances, and sits out while a safety rule holds the valve, so it doesn't overshoot after a window closes. Once the room's model has passed a week of shadow mode (see **Shadow error**) and its confidence is at least 60%, the predictive planner takes over: it plans the valve every 5 minutes for the next 6 hours, so the room reaches the next comfort period on time without overshooting. A model is never exactly right, so the planner keeps track of how far the room has been from the model's 1-hour predictions over the last 2 hours and adds that to its plan once the target has stayed the same for 2 hours. A model that thinks 20% holds 22 °C when the room really needs 30% would otherwise leave the room settled just short of its target (the panel shows this *model correction* under Controller internals).

### How Thermomancer holds a TRV

A Sonoff TRVZB has two valve settings: the *opening degree*, where the valve goes while the TRV wants to heat (its own sensor reads below its setpoint), and the *closing degree*, where it goes otherwise. While Thermomancer holds a TRV (heating or a séance), it sets the TRV's own setpoint to **7 °C** and the opening degree to 100%. The TRV's sensor never reads that low in normal life, so it never wants to heat, and the valve sits wherever the closing degree puts it: Thermomancer steers the valve with the closing degree alone.

That 7 °C is a frost backstop. If Home Assistant crashes or the power goes out and the room gets really cold, the TRV opens fully by itself. It doesn't guard against overheating: after a crash the valve stays where Thermomancer last put it until Home Assistant is back. If a TRV's lowest setpoint is above 7 °C, that is used instead.

A TRV without a closing-degree entity is held the old way: setpoint 30 °C, so it always wants to heat, and Thermomancer steers the opening degree.

The frost backstop only works if the TRV reads its real temperature. A *local temperature offset* (often left behind by Versatile Thermostat's auto-calibration) or the TRV's *external temperature sensor* switch can make it think it's freezing, and it then opens the valve fully by itself. Thermomancer raises a Repairs issue for either, with a Fix button (see [Repairs](#repairs)).

A valve change that doesn't get through (a Zigbee timeout, a TRV that's asleep) is retried every minute; control carries on meanwhile. If the TRV doesn't accept the takeover itself, whatever did change is put back and the takeover is tried again a minute later.

### Learn only

To leave a room's TRV to its own thermostat, switch on *Learn only* in the room's settings (Settings → Devices & services → Thermomancer → the room → Reconfigure). Thermomancer then gives the TRV its own settings back (as they were before Thermomancer first took it over) and keeps recording and learning, but moves nothing; the thermostat shows why (`blocked_reason: learn_only`). Heat, Off and the target you set are remembered for when you switch Learn only off again. Séances you start still run.

**Heat** holds the temperature you set (or follows the schedule, if the room has one). **Off** doesn't switch anything off: it holds the room at its *Never colder than* temperature, and Heat goes back to the temperature you set (with a schedule: to the schedule, or to a temperature you set by hand that is still running). Thermomancer never sends "off" to a TRV, anywhere: Sonoff TRVZBs ignore valve positions after that and may start heating on their own. Where it would have to (a TRV that was off before a séance), it turns the TRV down to its lowest setpoint instead. Safety rules always win: frost protection (even with a window open), a hard maximum of 27 °C, an open window closes the valve, and a room sensor that stops reporting holds the valve at 30% of full heat (about 17% open on the standard curve). A sensor counts as stopped when it goes unavailable or hasn't reported for 3 hours; after one hour without a report while the TRV's own reading has moved 1 °C or more, control already keeps the valve at no more than 30% of full heat and waits for a fresh reading. A sensor that is silent in a steady room (the TRV's reading steady too) is left alone. A window counts as open when a window sensor says so, or, unless you switch *Detect open windows* off in the room's settings, when the room drops 0.5 °C within 6 minutes; that lasts until the temperature rises 0.2 °C again, and at most 45 minutes. Detection pauses while an air conditioner in the room heats or cools or a shower runs, for 15 minutes after either, and for 15 minutes after an inside door opens, because each of those drops the room just as fast. Inside doors (*Inside door sensors* in the room's settings) never stop heating; they are for learning. Any outside change to the valve, the opening degree or the TRV's setpoint, or switching the TRV off, is put right and you're told; after three within an hour, control stops and leaves the radiator in frost protection until you press Heat or Off. A séance takes precedence; control resumes when it ends.

### When Thermomancer lets go

Whenever Thermomancer lets go of a TRV in a room it heats, it leaves it in **frost protection**: the TRV's setpoint at 7 °C, opening and closing degree at 100%, so the valve is shut unless the TRV's own sensor drops below 7 °C. That happens when Home Assistant shuts down or restarts (Thermomancer takes the room again right after), when you disable, reload or delete Thermomancer, when the watchdog trips, and when it stops after repeated outside changes. A TRV is never left at a random opening with nothing controlling it. Only a room set to *Learn only* gets the TRV's own settings back, because there the TRV is meant to regulate the room.

A watchdog checks every minute that each room's control step still completes; after 10 minutes without one, it lets go, stops heating that room and notifies you (press Heat or Off to start again). At shutdown the hand-back happens first thing, before Home Assistant stops Zigbee, and takes at most 15 seconds; a TRV that doesn't confirm in time is handled as soon as Home Assistant starts again. Once a room starts letting go, no valve change still on its way can land. If Home Assistant crashes or the host goes down, the TRV stays as it was until Home Assistant is back.

### Starting over

If a room changes for good (a new radiator, insulation, a different use), call `thermomancer.reset_model` on its thermostat. It forgets the model and the shadow scores and learns only from data recorded afterwards; the recordings themselves are kept. Heating carries on with the PI controller until the new model has passed a week of shadow mode again.

## Repairs

Thermomancer raises an issue under **Settings → System → Repairs**, which clears by itself once the problem is gone, when:

- a room can't reach its target: heating control has had the valve fully open for 3 hours and the room is still more than 0.3 °C below the target. The radiator can't deliver more (water not hot enough, a stuck valve, a radiator too small for the target). You also get a notification; Thermomancer keeps heating. Switch this warning off for a room with *Warn when the target can't be reached* in its settings;
- a room's model has drifted: the last day's 3-hour predictions are off by more than twice what the model managed when it was validated (at least 0.4 °C). After an update to Thermomancer, or when a room's model becomes usable again, only predictions from then on count; forecasts made within half an hour of a shower or the airco running, while the model has no term for them, don't count either. You also get a notification. Thermomancer doesn't change anything by itself: the issue's **Fix** button lets you switch the room back to the PI controller (while the predictive planner is in charge; the planner returns after a new week of good predictions, and the model keeps learning meanwhile) or reset the model. A séance helps it relearn faster;
- a room temperature sensor hasn't reported for 3 hours, or is unavailable;
- a TRV or its valve entity has been unavailable for 30 minutes;
- valve changes haven't got through to the TRV for 5 minutes;
- a TRV held at the frost backstop has a temperature offset, or uses its external temperature sensor. The **Fix** button sets the offset to 0 or switches the external sensor off, after you confirm;
- a TRV held at the frost backstop reads less than 2 °C above its 7 °C setpoint, so it may open the valve by itself.

If the observation database can't be read at startup, Thermomancer moves it aside, starts a new one and tells you; heating carries on, but the rooms learn again from scratch.

## Recordings

Thermomancer records each room every minute in its own database (`thermomancer/observations.db` in your configuration folder), separate from Home Assistant's recorder. Every night, after learning, it tidies up:

- minutes older than three months are merged into one row per 5 minutes. The model only reads the last 60 days, so this only makes old charts coarser;
- 5-minute stretches with a séance minute in them are kept as minutes for a year;
- recordings older than *Keep recordings for* (Settings → Devices & services → Thermomancer → Reconfigure; 1, 2 or 5 years, or forever; 2 years by default) are deleted.

Once merged, a year of three rooms takes a few tens of megabytes. The panel's CSV/JSON export covers whatever is still there.

## Card and panel

Both ship with the integration; there is nothing to add under dashboard resources.

- **Thermomancer** in the sidebar shows every room: what it's doing now, **why the valve is where it is** (who decided: a séance and its test, a safety rule, the PI controller or the planner; for the PI the sum it made: how far below target, what it built up over time, how much it holds back for other heat such as an oven, the heat it asks for, and the opening that gives that past the valve's dead band), 6 hours to 30 days of telemetry with séances, heating control and missing data shaded, the séance timeline, the learned model with every coefficient explained, predictions against what really happened, how confidence is built up, the controller's plan for the next 6 hours, data health, and CSV/JSON export of the raw rows (one per minute, one per 5 minutes once merged).
- **Thermomancer card** in the dashboard card picker shows a room's last 24 hours with the forecast, and opens the panel when clicked:

```yaml
type: custom:thermomancer-card
room: <room id>   # optional, the first room otherwise
```

- **Thermomancer thermostat** is a thermostat card with a thick ring that fills up to the target. With a mouse or pen, grab the ring anywhere and drag around it: the target moves by how far you drag, from where it was, and a click changes nothing. On a touch screen the ring is left to scrolling the page; use − and + or the presets. During a séance the ring turns bright magenta, shows until when the séance runs, and the controls are locked. Everything can be set in the card editor:

```yaml
type: custom:thermomancer-thermostat-card
entity: climate.slaapkamer
ring_step: 0.5       # °C per step when dragging the ring
button_step: 0.5     # °C per press of − and +
show_presets: true   # comfort / eco / away buttons
```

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
| 1 | Offline model fitting on recorded history | ✅ history with the TRV in charge was too flat to learn from; the model learns from séances and Thermomancer's own heating |
| 2 | Rooms, observation store and séance mode | ✅ |
| 3 | Learning from séances: model, validation, confidence, learned reheat time | ✅ (gate: ±0.3 °C at 3 hours on unseen séances) |
| 4 | Shadow mode: predict and score every 5 minutes, control nothing | ✅ |
| 5 | Heating: thermostat, schedule, predictive planner with PI fallback | ✅ (PI from day one, planner after a week of shadow mode) |
| 6 | Drift alerts and Repairs issues | ✅ |
| 7 | Lovelace card, sidebar panel and a "stats for nerds" page | ✅ |
| 8 | All rooms | ✅ |
| 9 | Hardening, v1.0, retire Versatile Thermostat | ⏳ (pruning, write retries, TRV setting checks and diagnostics done) |

### Later

Not planned yet, but wanted eventually:

- **Outdoor forecast.** Let the planner use the outdoor-temperature forecast for the next hours instead of holding today's temperature.
- **Sun.** Model warmth from the sun (its position, and cloud cover from a weather integration), so a sunny afternoon isn't mistaken for a prediction error.
- **Air conditioning, the rest.** The controller and planner counting on the airco's heat, and séances that run it. Recording and learning it is done; see *Air conditioner* above.
- **Heating and cooling in one thermostat.** The room thermostat and card offer Heat, Cool and Auto, so you don't switch entities between summer and winter. It builds on air conditioning support, and the airco is only controlled as safely as a séance step: opt-in, snapshot and restore, compressor protection.
- **Two more health checks.** "The model predicts worse than it used to", and "the air conditioner heated but the room didn't warm".
- **Rooms affecting each other.** Heat flowing between rooms. An open inside door's cost is already learned per room; this would model the rooms together.

In a room set to *Learn only*, no valve is touched outside a séance you started.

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
