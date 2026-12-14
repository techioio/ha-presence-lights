# Presence Lights — Home Assistant add-on

A presence-simulation add-on: it quietly **records your lighting** over a
window of days you choose, then **replays a recent real day** while you're away
so the house looks occupied. Matched to the current weekday, with per-event
time jitter so it's never the same twice.

- Records on/off, brightness and colour of your lights (and optionally lamp
  switches) into a local database.
- Replays the most recent matching weekday with a random time offset per event.
- Control panel in the HA sidebar (ingress): record on/off, simulate on/off,
  data stats.
- Optional `away_entity` to start/stop automatically from your own presence
  logic.
- You choose how many days are recorded (`record_days`, 1–90).

## Install

1. Settings → Add-ons → Add-on store → ⋮ → **Repositories**, and add this
   repository's URL.
2. Install **Presence Lights**, start it, and open **Presence** in the sidebar.
3. Let it record for a few days, then run a simulation.

See [`presence_lights/DOCS.md`](presence_lights/DOCS.md) for all options.

## Safety

Simulating presence is a deterrent, not a guarantee. Only ever point it at your
own Home Assistant and your own lights.
