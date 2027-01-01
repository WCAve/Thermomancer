# How Thermomancer works

The details behind the [README](../README.md). You don't need them to use Thermomancer.

## The controller

Each room has a PI controller that asks for a share of full heat, every 5 minutes or as soon as you change something. It adds up:

- how far the room is below its target now;
- what the room has needed lately. This part holds the temperature steady, and survives restarts. It doesn't grow while the room is on its way, meaning that it reaches its target within 3 hours at the pace of the last half hour. Otherwise every warm-up would add to it, and the room would end up too warm. The last few tenths of a degree take longer because of this. Above the target it shrinks four times as fast as it grows below it;
- minus other heat in the room: 25% per kW, at most 30%, so an oven never blocks heating.

When the room reaches its target and is still warming up by more than 0.25 °C per hour, the valve shuts, whatever the sum says. It opens again once the room stops rising and needs heat.

A valve curve turns that share into an opening. A radiator valve gives nothing up to its dead band and most of its heat soon after, so half the heat takes only about 10 points more than the dead band. The room's smallest and largest openings are applied last.

While a safety rule, a dead band measurement or a valve exercise has the valve, the controller sits out. That way the room doesn't overshoot when, for example, a window closes again.

## How the TRV is held

A Sonoff TRVZB has two valve settings: the *opening degree*, where the valve goes while the TRV wants to heat, and the *closing degree*, where it goes otherwise. Thermomancer sets the TRV's own setpoint to 7 °C and its opening degree to 100%. The TRV then never wants to heat in normal life, and Thermomancer steers the valve with the closing degree alone.

That 7 °C is a frost backstop: if Home Assistant is gone and it gets really cold, the TRV opens fully by itself. It doesn't guard against overheating. If the TRV's lowest setpoint is above 7 °C, that is used instead.

The backstop only works if the TRV reads its real temperature. A *local temperature offset* (often left by Versatile Thermostat's auto-calibration) or the *external temperature sensor* switch can make it think it's freezing. Thermomancer raises a Repairs issue for either.

A TRV without a closing degree is held at 30 °C, so it always wants to heat, and Thermomancer steers the opening degree. It has no frost backstop.

Thermomancer never sends "off" to a TRV: Sonoff TRVZBs ignore valve positions after that and may start heating by themselves.

### When a change doesn't get through

A valve change that fails (a Zigbee timeout, a sleeping TRV) is retried every minute. If the TRV doesn't accept the takeover itself, whatever did change is put back, and Thermomancer tries again a minute later.

### When something else changes the TRV

Thermomancer puts its own settings back and tells you. After three times within an hour it stops heating that room and leaves the TRV in frost protection, until you press Heat or Off.

### When Thermomancer lets go

On a restart or shutdown, when you disable, reload or delete it, when the watchdog trips, and after repeated outside changes, it leaves the TRV in **frost protection**: setpoint 7 °C, opening and closing degree both at 100%. The valve is then shut, unless the TRV measures less than 7 °C.

At shutdown this happens before Home Assistant stops Zigbee, and takes at most 15 seconds. A TRV that doesn't confirm in time is handled at the next start.

Only a room set to *Only record* gets the TRV's own settings back, as they were before Thermomancer first took it over, because there the TRV regulates the room.

### The watchdog

If a room's control step hasn't completed for 10 minutes, the watchdog lets go of the TRV, stops heating that room and notifies you. Press Heat or Off to start again.

## Room sensor

A sensor counts as stopped when it's unavailable or hasn't reported for 3 hours. The valve then holds 30% of full heat, about 17% open with the standard dead band.

Already after one hour of silence, if the TRV's own reading has moved 1 °C or more, heating is capped at that same 30% until a fresh reading arrives. A sensor that is silent in a steady room is left alone.

## Open windows

A window counts as open when a window sensor says so, or, with *Detect open windows* on, when the room drops 0.5 °C within 6 minutes. The second kind lasts until the temperature rises 0.2 °C again, at most 45 minutes.

Other things cool a room just as fast, so that detection pauses:

- while the air conditioner heats or cools, and for 15 minutes after;
- during a shower, and for 15 minutes after. A shower is a rise in humidity of at least 8% within 5 minutes, to 12% above the hour before;
- for 15 minutes after an inside door opens. Inside doors never stop heating.

## Air conditioner

Thermomancer only reads the air conditioner; it never switches it. While it cools, the radiator stays shut whatever the target, also below *Never colder than*. Only frost protection goes before that.

## Measuring the dead band

1. The valve shuts. The measurement waits until the TRV's reading has settled: at most 0.5 °C of change in 40 minutes, and no more than 2 °C above the room. After 3 hours it goes on regardless. Time the valve was already shut before the measurement started counts too, from the recordings, so a radiator that is already cold starts right away.
2. The valve opens 1%, then 2%, 3% and so on (from 6% on, 2% at a time), up to 40% or the room's *Largest valve opening*, and waits at each step.
3. When the TRV's reading has risen 0.5 °C, heat came through. The step before gave none: that is the dead band. The reading must also have risen at least 0.3 °C compared with the room, so sunshine doesn't count.

A Sonoff TRVZB measures in steps of 0.1 °C, but by itself it only reports a change of 0.5 °C. It also reports right after every valve change. That is why the threshold is 0.5 °C, and why a rise that shows within 90 seconds of a step counts for the step before.

## Recordings

The database is separate from Home Assistant's recorder. Every night, minutes older than three months are merged into one row per 5 minutes, and rows past the retention time are deleted. Minutes from séances (before 1.0) are merged after a year.

If the database can't be read at startup, Thermomancer moves it aside, starts a new one and tells you. Heating carries on.
