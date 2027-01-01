# Changelog

All notable changes to Thermomancer are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0a14] - 2027-01-01

### Changed

- **The valve shuts when a room reaches its target and is still warming up.** It used to stay a
  few percent open, which was enough to heat a small room on for another 20 to 50 minutes.
- Above the target, the heat a room seems to need now drops four times as fast.

## [1.0.0a13] - 2027-01-01

### Fixed

- **The heat each room seems to need is reset once after this update**, to at most 13%. Warm-ups
  with earlier versions had pushed it up, so the next one would still have overshot. Rooms whose
  valve only opens fully keep theirs.

## [1.0.0a12] - 2027-01-01

### Changed

- **Rooms overshoot less after warming up.** The part of the controller that remembers how much
  heat a room needs no longer grows while the room is already on its way to the target. It used
  to keep the valve open after the room got there. The last few tenths of a degree take longer.

## [1.0.0a11] - 2026-12-31

### Changed

- **Measuring the dead band finds openings below 4% too.** It starts at 1% and goes up 1% at a
  time to 6%, then 2% at a time. It used to start at 4%.
- A rise of 0.5 °C on the TRV's sensor no longer gets missed when the room warms a little as well.

## [1.0.0a10] - 2026-12-31

### Changed

- **Measuring the dead band starts sooner when the radiator is already cold.** The time the
  valve was shut before you pressed the button now counts as cooling down, also across a
  restart of Home Assistant.

## [1.0.0a9] - 2026-12-31

### Changed

- **Measuring the dead band is more precise**, so a small flow counts as heat too. It used to
  come out too high.
  - A rise of 0.5 °C on the TRV's sensor is enough (was 1 °C), and it has to be a rise compared
    with the room too, so sunshine doesn't count.
  - It waits until the radiator has really cooled down (at most 3 hours, was 90 minutes).
  - It waits 40 minutes at each opening by default (was 20).

## [1.0.0a8] - 2026-12-31

### Changed

- **Valve settings are no longer refused.** *Largest valve opening* can be at or below the dead
  band (the radiator then gives no heat), and below the smallest openings (the largest wins).
- *Dead band* and *Largest valve opening* now go from 0% to 100%.

## [1.0.0a7] - 2026-12-31

### Fixed

- *Valve opening without heating* and *Smallest valve opening while heating* can be set up to
  100%. They stopped at 50% for no good reason.

## [1.0.0a6] - 2026-12-31

### Added

- **An icon**: Thermomancer now shows its own icon in Home Assistant (2026.3 or newer) instead of
  "icon not available".

## [1.0.0a5] - 2026-12-31

### Added

- **Exercise the valve**: a valve that hasn't moved for 7 days goes fully open and shut once, in
  the daytime, so it doesn't get stuck over the summer. A switch per room, on by default. Safety
  rules go first.

## [1.0.0a4] - 2026-12-31

### Changed

- **A room's settings are now entities** on its device page: ten numbers (temperatures, dead
  band, valve openings, the measurement's wait, preheat time) and four switches (follow a
  schedule, detect open windows, warn when the target can't be reached, only record). Your
  current values carry over. A change applies right away, without letting go of the radiator
  valves; only *Only record* still reloads Thermomancer.
- The room's form is only for its name and devices.
- The panel only shows things: its *Controller* section is gone, with the Measure button (use
  the room's *Measure dead band* button). With a schedule, *Now* shows the next change.

## [1.0.0a3] - 2026-12-31

### Added

- **An opening the valve always keeps**, also when no heat is needed: *Valve opening without
  heating*, per room, 0% by default. An open window, a cooling air conditioner, a room above
  27 °C and the dead band measurement still shut the valve.
- **The dead band measurement's wait per step** is a setting per room (5 to 120 minutes, 20 by
  default).

### Changed

- *Smallest valve opening* is now called *Smallest valve opening while heating*.

## [1.0.0a2] - 2026-12-31

### Added

- **Measure a room's dead band** with the new *Measure dead band* button (also on the panel).
  It is the séances' opening test on its own: a few hours, only when you start it, and the
  result is filled in as the room's setting.
- **Limits on the valve opening**: *Smallest valve opening* and *Largest valve opening* per
  room. The valve can always shut, and frost protection ignores the largest.

## [1.0.0a1] - 2026-12-31

An alpha of 1.0.0, to try out before the real release.

Thermomancer is now a plain multi-room thermostat. Everything that learned is gone; the PI
controller that already did nearly all the heating stays exactly as it was.

### Removed

- **The learned room model and everything built on it**: the predictive planner, shadow mode,
  predictions, confidence, drift warnings and the nightly learning.
- **Séances**, guided ones included. A séance that was running or planned during the update
  is dropped, and heating carries on.
- Their entities (Séance and its times, Learn now, and the model, forecast and séance
  sensors), which are removed from Home Assistant by themselves; the actions `plan_seance`,
  `cancel_seance`, `guide_seance`, `seance_status` and `reset_model`; and the settings
  *Temperature when you're back*, *Start reheating this long before you're back*, *Use the
  learned model* and the supply-pipe probe.
- The thermostat's attributes about séances and the model (`controller`, `seance_*`,
  `model_correction`, `planned_*`).

### Added

- **The radiator stays shut while the room's air conditioner cools**, whatever the target.
  Before, it opened to hold the target (or *Never colder than* with the thermostat Off) and
  the two worked against each other. Frost protection still applies.
- **Start heating early for the schedule**: a fixed number of minutes per room, 0 (off) by
  default. Only used by rooms that follow a schedule.

### Changed

- **A dead band that a séance measured is now the room's own setting**, *Valve opens at (dead
  band)*. A value you set yourself is kept.
- *Learn only* is now called *Only record*.
- Recordings are kept, and the panel still shows and exports them, old séances included.
- Thermomancer no longer needs NumPy.

### Fixed

- Switching a heated room to *Only record* (*Learn only* before) gives the TRV its own
  settings back, as documented. It used to stay in frost protection.

## [0.16.0] - 2026-12-26

### Added

- **The model can learn a room's walls and furniture as a second store of heat.** Room air
  warms within minutes of the valve opening and then levels off while the walls soak the
  heat up. With one store of heat per room the model could only get one of the two right.
  The new *Walls and furniture* term needs 72 hours of data and is only used in a room where
  it predicts better on held-out data. On two real rooms it brought the 3-hour error from
  0.54 to 0.42 °C and from 0.62 to 0.50 °C. Heating control still only uses a model that
  stayed within 0.3 °C for a week.
- **Set a room's valve dead band yourself**, with *Valve opens at (dead band)* in the room's
  settings. It goes before what a séance's opening test measured; empty, nothing changes.

## [0.15.1] - 2026-12-22

### Fixed

- **A model that puts all of a radiator's heat in the outdoor term is no longer called
  "needs more data".** When a room's model learned that the radiator's heat depends
  entirely on how cold it is outside, Thermomancer took that for not knowing how the valve
  heats the room, however much data it had. Such a model is now scored and can be used
  like any other. While it is too mild outside for it to expect any heat from the valve,
  heating uses the PI controller.

## [0.15.0] - 2026-12-22

### Added

- **Switch off the "can't reach its target" warning per room.** The new room option *Warn
  when the target can't be reached* is on by default. Off, the room gets no notification
  and no Repairs issue when its radiator can't deliver enough; heating stays the same.

## [0.14.0] - 2026-12-22

### Added

- **Guided séances.** While a séance experiments, an assistant such as Claude (through
  Home Assistant's MCP server) can choose each valve step from the readings, with
  `thermomancer.guide_seance`: an opening, how long to hold it (5 to 60 minutes) and why.
  `thermomancer.seance_status` returns the limits, what decides the valve and the last
  three hours of readings. The comfort limits, an open window, a silent room sensor and
  the reheat still win, and without a new instruction in time the séance's own tests carry
  on. The panel shows the step and its reason. A guided séance never sets the dead band.

## [0.13.0] - 2026-12-17

### Added

- **"Why the valve is at X%" on the panel.** Says who decided the valve (a séance and
  its test, a safety rule, the PI controller or the planner) and, for the PI controller,
  the sum: how far the room is below target, what it built up over time, how much it
  holds back for other heat in the room (an oven at 1.6 kW takes off 80%), the heat it
  asks for, and the opening that gives that heat past the valve's dead band.

### Changed

- **Other heat sources no longer block heating.** The PI controller asked for 50% less
  heat per kW of other heat, so a 1.6 kW oven cancelled 80% and kept the valve shut with
  the room 0.7 °C below target. Now it is 25% per kW, at most 30%: much of an oven's heat
  stays inside it or goes out through the hood, and it switches on and off.

## [0.12.0] - 2026-12-17

### Changed

- **Séances run targeted tests instead of random valve steps.** Random steps of half an
  hour to two hours never settled and carried heat over from one step to the next. A
  séance now runs:
  - an **opening test** (the first time, and again after 60 days): from a settled, shut
    radiator it opens the valve 4%, 6%, 8% ... up to 40%, 20 minutes each, until the TRV's
    reading rises. That gives the room's *dead band*: the opening below which the valve
    passes nothing. On 17 December both living room and bedroom gave nothing at 10-12% and
    nearly full heat at 25%;
  - a **cool-down test**: the valve stays shut and the room's cooling is measured;
  - a **warm-up test**: the reheat measures the delay and how fast the room warms. Once
    known, the reheat starts as late as it can, judged every minute from the room's
    temperature, instead of a fixed time before *Back by*.
- **Heating control and the model respect the dead band.** The valve curve gives no heat
  up to the dead band (measured, else 12%) and half the heat about 10 points above it, so
  control never asks for an opening that does nothing. The model's valve curve starts at
  the measured dead band too.
- The panel shows the dead band, the warm-up and the cooling for each room.

## [0.11.1] - 2026-12-17

### Fixed

- **A steady room no longer makes the valve jump.** A room sensor that reports only
  changes goes silent when a room holds its temperature, and after an hour the valve
  was cut to 5% "in case the sensor died", until the room dropped and the sensor
  reported again. On the night of 16 December that cycled the bathroom radiator four
  times while it couldn't even reach its target. Now a silent sensor is only suspect
  when the TRV's own reading has moved 1 °C or more since the sensor's last report.

## [0.11.0] - 2026-12-16

### Changed

- **Séances look closely at small valve openings.** Measured on your radiators, 20% open
  already gives about full heat and 10% about half. Séance steps are now 2, 4, 6, 8, 10,
  12, 15, 20, 25 or 30%, plus shut and the odd fully open step; a warm room gets 4% or
  less. "Slightly open" data (needed for a séance suggestion) now means 1–35%.
- **Heating control works through a valve curve.** The PI controller asks for a share
  of full heat, and a curve turns that into an opening: a standard one (half the heat
  at about 10%, nearly all of it by 25%) until a room's own learned curve has passed
  shadow mode. Control used to be nearly on/off below 30%. The safe opening for a
  silent or dead room sensor is now 30% of full heat (about 5% open) instead of 30% open,
  which was almost full heat.
- The model can learn steeper valve curves (up to n = 12).

### Added

- **Room option *Use the learned model*** (on by default). Off: the room always heats
  with the PI controller and the standard curve, never the model, which is still
  learned and shown; no séance suggestions or drift warnings for it.

## [0.10.5] - 2026-12-15

### Changed

- **No schedule unless you switch one on.** Until now every room silently followed a
  built-in schedule (comfort from 07:00, eco from 23:00), so a temperature you set was
  replaced every night and morning. Now a temperature or preset you set holds until you
  change it, also across restarts. The schedule is a new room option, *Follow a
  schedule*, off by default; existing rooms have it off and keep the temperature they
  had when the update came in. `thermomancer.set_schedule` only works for a room that
  follows a schedule.

## [0.10.4] - 2026-12-14

### Fixed

- **A quiet room sensor no longer counts as dead after an hour.** Sensors that only
  report when the temperature changes stay silent in a steady room; on 14 December
  that stopped the bathroom's séance and raised a "sensor stale" issue. Now a sensor
  counts as dead when it is unavailable or hasn't reported for 3 hours. After one
  silent hour, séances and heating control keep the valve at no more than 30% (a dead
  sensor can't overheat the room, and a live one reports as soon as that changes the
  temperature), and control waits for a fresh reading instead of acting on the old one.
- **The drift check judges a new model on its own forecasts.** After an update, or
  when a room's model becomes usable again, forecasts made before that no longer
  count. Forecasts made within half an hour of a shower or the airco running, while the
  model has no term for them, are skipped too. The bathroom's drift issue came from
  forecasts by the model that 0.10.3 replaced.
- **Frost protection no longer reads as a 100% open valve.** Right after a restart
  (TRV at 7 °C, opening and closing degree 100) the valve was recorded as fully open
  for a minute. A TRV that isn't heating now reads as 100 - closing degree.

## [0.10.3] - 2026-12-14

### Fixed

- **A shower no longer spoils the room model.** While the model has no shower term (or
  airco term), those minutes and the half hour after are left out of its training, as an
  open window is. They still count when testing whether a shower term would help, so it
  can still be learned. The bathroom's model had dropped to "needs data" after a shower
  took the room from 22.4 to 27.8 °C; refitted this way it predicts 3 hours ahead within
  0.55 °C, against 0.64 °C for "the temperature stays the same".
- **A séance no longer ends at the reheat time when there is nothing to reheat.** If the
  room is still above the return temperature, it keeps experimenting until the room
  cools to that temperature or back-by arrives. On 14 December all three séances
  stopped three hours early with the rooms at 22-24 °C.
  The panel shows when a séance is extended this way.

## [0.10.2] - 2026-12-14

### Fixed

- A daily shower no longer raises "the room model has drifted". Predictions that overlap
  something the model hasn't learned yet (a shower, the air conditioner running, an open
  inside door) aren't scored, so they don't count towards the drift check, the one-week
  shadow check or the planner's correction. Once the model has learned that input, they
  count again. In the bathroom one shower had pushed the day's average error from 0.58 °C
  to 1.00 °C.

## [0.10.1] - 2026-12-14

### Fixed

- A shower now ends as soon as the humidity drops 3% below its peak (the water stopped).
  With the bathroom door shut, the humidity falls only slowly, so a 20-minute shower
  used to count until the 45-minute cap, and the cooling afterwards was learned as
  shower heat.
- The panel's confidence section explains the data bar: séance hours plus a third of every
  hour of normal heating, with the sum shown. It said "24 hours of séance data", so a room
  with fewer séance hours could show 100% without explanation. The accuracy bar now says
  it is scored on data the model wasn't fitted on (séances and normal heating), and the
  shadow check lists all its conditions.

## [0.10.0] - 2026-12-13

### Added

- **Inside doors.** A new room option, *Inside door sensors*, for doors to other rooms. An
  open inside door never stops heating; the model learns how much heat it costs, kept
  when it predicts better. Door-open times are shaded on the charts.
- **Showers.** A new room option, *Humidity sensor*. A sudden rise of at least 8% within 5
  minutes, to 12% above the hour before, counts as a shower, which the model can learn
  as a heat source. Showers are shaded on the charts.
- **The building's night setback.** The model tries whether the water is cooler at night
  (a few windows from 22:00 to 07:00) and keeps it when it predicts better.
- **Supply-pipe probe.** A new hub option, *Supply water temperature*. With a probe on a
  radiator's incoming pipe, the radiator's heat follows the real water temperature,
  replacing the outdoor and night guesses once it validates.
- The panel's model sheet shows what became of each of these, and the new coefficients.

### Changed

- Open-window detection also pauses while a shower runs and for 15 minutes after an
  inside door opens.
- CSV exports include door, shower, humidity and supply-water columns when a room has them.

## [0.9.1] - 2026-12-13

### Added

- **The predictive planner corrects for a model that is a little off.** It tracks how far
  the room has been from the model's 1-hour predictions over the last 2 hours and adds
  that to its plan, once the target has stayed the same for 2 hours, so the room no longer
  settles just short of (or above) its target. Shown as *model correction* in the panel
  and as `model_correction` on the thermostat. The forecasts under the PI controller use
  it too.
- **A Repairs issue and a notification when a room can't reach its target**: the valve
  fully open for 3 hours and the room still more than 0.3 °C short.

## [0.9.0] - 2026-12-13

### Changed

- **Letting go of a TRV means frost protection.** Whenever Thermomancer lets go of a TRV in
  a room it heats (shutdown or restart, reload, disable, delete, the watchdog, giving up
  after outside changes), it leaves the TRV at 7 °C with the valve shut, instead of putting
  back the settings it had before. Only *Learn only* rooms get the TRV's own settings back.
- **Outside changes are put right.** Something else changing a held TRV (a reboot after a
  battery change, a glitch) no longer stops the séance or heating: Thermomancer puts its
  own settings back and tells you. After three within an hour it stops and leaves frost
  protection until you press Heat or Off.
- **A séance and heating control hand the TRV to each other directly**, without putting it
  back in between.
- **Heat after Off follows the schedule** (or a temperature you set by hand that is still
  running), instead of the target from when you pressed Off.
- **The model knows more about real radiators.** It learns the valve curve (small openings
  give most of the heat) and, when it predicts better, that the building's water is hotter
  when it's colder outside. Heat loss to outside no longer collapses to zero. The model is
  refined on 3-hour forecasts, kept only when that validates better, and ignores sudden
  sensor jumps. On the recordings so far this brings the living room and the bathroom from
  worse than "the temperature stays the same" to better.
- **A model that can't say how the valve heats the room isn't used** (no forecasts, no
  warm-up times); it shows as needing data.
- **Faster PI controller that remembers.** It makes up a lasting shortfall about twice as
  fast, keeps what it learned across restarts and séances, and doesn't wind up behind an
  open window or other safety rule.
- **Forecast sensors under heating control** show what control will actually do (the plan,
  or the PI controller), not the valve held for 3 hours.
- **Open-window detection pauses while the air conditioner runs**, so its cooling is learned
  instead of mistaken for an open window.
- **The séance keeps a 0.3 °C margin inside the comfort band**, so the valve doesn't flip
  every minute at the edge.

### Fixed

- Disabling, reloading or deleting Thermomancer during a séance could leave the TRV held,
  because heating control took it again while Thermomancer unloaded.
- A valve write still on its way when the watchdog or shutdown let go could land afterwards.
- Starting a séance could collide with the minute tick and be refused.
- The one-week shadow check could pass on a rounding effect, or on a handful of scores; it
  now needs a full week and at least 1,000 3-hour scores.
- CSV exports wrote every timestamp as `1.797e+09`.
- After a window closed, heating waited up to 5 minutes; it now resumes the same minute.
- The TRV-unavailable check now watches the closing-degree entity too.
- The dashboard counts the database at most every 10 minutes instead of every minute.

## [0.8.1] - 2026-12-13

### Fixed

- The Thermomancer panel (and sometimes the room card) could stay **blank**, most often in the mobile app. Since 0.7.5 they waited for the chart code before registering, so Home Assistant could hand them their connection too early and it never arrived. They now register at once, pick up anything set before that, and say so if the chart code fails to load.

## [0.8.0] - 2026-12-12

### Added

- **Air conditioner support, phases 1 and 2.** In a room's settings you can now pick an air conditioner (its climate entity, and optionally its compressor frequency, its power and its defrost sensor). Thermomancer **only records and learns from it; it never switches it.**
  - Each minute it records whether the unit is really heating or cooling (the compressor decides, so fan only counts as nothing), its power, its compressor speed and whether it is defrosting. A dropout of the unit counts as unknown, never as off.
  - The model gets separate heating and cooling terms for it, fitted per kilowatt. They are used only when cross-validation shows they predict better than the same model without them; the model sheet says which happened. Until then they are learned in the background and the old model keeps running. Defrosts and the ten minutes after one are left out of learning.
  - The charts shade when the airco heats, cools or defrosts, the CSV export gets its columns, and the shadow scorer and the live forecast take it into account (the forecast assumes it keeps running for an hour).
  - New Repairs issues: the airco unavailable for 30 minutes, its compressor, mode and power disagreeing for 10 minutes, and a defrost sensor stuck on for 90 minutes.
- The controller and planner don't use the airco yet, and séances don't run it.

## [0.7.5] - 2026-12-12

### Added

- A running séance now **resumes after a restart or reload** of Home Assistant or Thermomancer. The TRV is still handed back for the restart; once the TRV, the room sensor and the first model fit are back, the séance starts again with the same *Back by* time, aimed at the data still missing. It gives up, and tells you, if *Back by* has passed, there's no time left for it, or nothing comes back within 30 minutes. A séance you switch off yourself never resumes.

### Fixed

- The room card and the panel load the chart code with the same version as themselves, so an update can no longer leave a cached old chart next to a new card.

## [0.7.4] - 2026-12-11

### Added

- A **Valve position** sensor per room: how far the valve is open while Thermomancer holds the TRV, updated as soon as the TRV reports. The TRV's opening degree no longer shows this, because Thermomancer keeps it at 100% and steers with the closing degree.

## [0.7.3] - 2026-12-11

### Changed

- Thermostat card: the ring is dragged with a mouse or pen only. On a touch screen a swipe over the ring scrolls the page; − / + and the presets set the temperature.

### Fixed

- Thermostat card: scrolling the dashboard with a finger that started on the ring could change the target by a step. A drag the browser cancels now changes nothing.
- Thermostat card: dragging with a mouse put the target slightly off from the pointer, most near the ends of the ring.

## [0.7.2] - 2026-12-11

### Fixed

- The room temperature on the thermostat shows straight after a restart or reload, instead of after the first one-minute update, and follows the room sensor as it changes.

## [0.7.1] - 2026-12-11

### Fixed

- Thermostat card: the séance badge no longer overlaps the ring; it now sits below the dial. The − and + buttons fit between the ring's ends at any card width. A planned séance that starts and ends on the same day shows the weekday once.

## [0.7.0] - 2026-12-11

### Added

- Plan a séance ahead. The new **Séance planner** on the Thermomancer panel takes a start and a back-by time; a planned séance waits and starts by itself at the start time, also after a restart, and can be cancelled. A plan that leaves no room for experiments before the reheat is refused with the reason. Also available as a **Séance start** entity next to *Séance back by* (switch **Séance** on to arm it) and as the services `thermomancer.plan_seance` and `thermomancer.cancel_seance`. The phase sensor has a new state, *Planned*, and both cards show a planned séance.

### Changed

- Séances aim at missing data. About three in four experiment steps now go to the kind of data the model is furthest behind on (valve shut, partly open, or full heat, weighted by the hours missing), and those steps last at least 45 minutes so they count. Once the séance has made up a shortfall it stops favouring it. The phase sensor shows the current step's aim (`step_target`) and what's still missing (`still_missing_hours`).
- The séance suggestion points to the Séance planner.

## [0.6.0] - 2026-12-11

### Added

- Recordings are pruned every night after learning. Minutes older than three months are merged into one row per 5 minutes (5-minute stretches with a séance minute in them after a year), and rows older than the new *Keep recordings for* setting (1, 2 or 5 years, or forever; 2 years by default) are deleted.
- Repairs issues for TRV settings that defeat the frost backstop: a local temperature offset, or the TRV's external temperature sensor switched on. Their **Fix** button sets the offset to 0 or switches the external sensor off, after you confirm. Another issue warns when a TRV held at 7 °C reads less than 2 °C above that.
- A Repairs issue when valve changes haven't reached the TRV for 5 minutes.
- The diagnostics download now includes each room's control state, the TRV and valve entities as Home Assistant sees them, open issues, last-day prediction accuracy, minutes recorded per mode and the database size.

### Fixed

- A valve change that fails (a Zigbee timeout) no longer breaks the room's control step. It used to, every minute, until the watchdog handed the TRV back after 10 minutes; now it is retried every minute and control carries on. A takeover the TRV doesn't accept is undone and tried again a minute later, and a séance that can't take over says so.
- Recordings are kept in memory and written later when the database is locked, instead of being lost.
- An unreadable observation database is moved aside and a new one started, with a notification, instead of stopping Thermomancer from loading.

## [0.5.0] - 2026-12-11

### Changed

- A frost backstop. While Thermomancer holds a Sonoff TRVZB (heating or a séance), it sets the TRV's own setpoint to 7 °C instead of 30 °C and the opening degree to 100%, and steers the valve with the closing degree alone. Day to day nothing changes, but if Home Assistant crashes and the room gets really cold, the TRV opens fully by itself. TRVs without a closing-degree entity are held at 30 °C as before.
- Changing the TRV's setpoint (turning its knob) or its opening degree while Thermomancer holds it now counts as an outside change: control stops and the TRV is put back.
- The README no longer claims the model accounts for sun or air conditioning; those are listed under *Later*, with room coupling and database pruning. The shared boiler limit is off the roadmap.
- The room form's texts describe heating control and the frost backstop instead of the old séance-only takeover.

## [0.4.0] - 2026-12-11

### Changed

- Thermomancer learns continually, no séances required. Minutes in which heating control sets the valve now count as learning data, just like séance minutes, for fitting, for the accuracy check (still at least 8 hours) and for shadow scoring. Confidence gets full marks for data at 24 séance hours, 72 hours of heating, or a mix. Séances remain the way to learn faster.
- Recent recordings weigh more than old ones (half as much after three weeks), so the model follows the seasons.
- The confidence sensor has new attributes `learning_hours` and `control_hours`; the panel shows both.

### Added

- Séance suggestions. Thermomancer tracks how much data it has of the radiator at full power, the valve shut and the valve partly open. When one falls short it says which in the panel (new *Data coverage* table) and, once a room has recorded for a day, notifies you at most once a week with what a séance would teach it. The confidence sensor has new attributes `coverage_hours` and `seance_suggestion`.
- The drift Repairs issue has a **Fix** button: switch the room back to the PI controller (the predictive planner returns after a new week of good predictions) or reset the model. Nothing changes until you choose.

### Fixed

- TRVs are now actually handed back when Home Assistant shuts down. The hand-back ran at the same moment ZHA closed the Zigbee radio, so it failed and only happened after the restart. It now runs first, before any integration stops, and gives up after 15 seconds.

## [0.3.0] - 2026-12-11

### Added

- Deleting Thermomancer from Home Assistant deletes all its data too: the recordings in `/config/thermomancer/observations.db` and the saved state.
- A watchdog: if a room's control step hasn't completed for 10 minutes (it hangs or keeps failing), Thermomancer puts the TRV back as it was, stops heating that room and tells you. Press Heat or Off to start again.
- When Home Assistant shuts down, Thermomancer puts every TRV it controls back as it was, so none is left at 30 °C during a restart, and takes over again after the start. A running séance ends.
- Shadow mode: every 5 minutes, each room's model replays the last 1 and 3 hours over the inputs that really occurred and is scored against what happened and against "the temperature stays the same". Scores are kept for 7 days and survive restarts. The shadow check passes after a week within ±0.3 °C at 3 hours.
- Sensors per room: predicted temperature in 1 hour and in 3 hours, and the rolling shadow error.
- A thermostat per room with comfort, eco and away presets, a weekly schedule (default: comfort from 07:00, eco from 23:00; change it with the `thermomancer.set_schedule` service) and manual overrides that last until the next schedule change.
- Heating control: a predictive planner that looks 6 hours ahead and pre-heats for the schedule, with a PI controller from day one while the model isn't confident yet. Safety rules always win: frost protection, a hard maximum, an open window closes the valve, and a stale room sensor holds the valve at 30%. Any outside change to the valve stops it and puts the TRV back. A séance takes precedence and control resumes after it.
- Room settings: comfort and eco temperatures, and **Learn only** (off by default), which leaves the TRV to its own thermostat while Thermomancer keeps recording and learning.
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
- Thermomancer heats every room by default, starting with the PI controller on the room sensor; the predictive planner takes over once the model has passed a week of shadow mode.
- A new target, preset, schedule or Heat/Off acts on the valve right away instead of at the next 5-minute control step.
- Control that stopped after an outside change stays stopped until you press Heat or Off.
- Resetting a model keeps heating control running on the PI controller.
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
