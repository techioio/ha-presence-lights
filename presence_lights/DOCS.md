# Presence Lights

Records your light activity over a rolling window of days, then replays a
recent real day — matched to the current weekday and with per-event time
jitter — so your home looks lived-in while you are away.

## How it works

1. **Record.** The add-on subscribes to Home Assistant's state stream and logs
   every change of the watched lights (on/off, brightness, colour) into a local
   SQLite database, tagged with the weekday and time of day.
2. **Simulate.** When you start a simulation (manually, or automatically via an
   away entity), it looks up the most recent real day for *today's weekday* that
   has enough data, and replays those exact light changes — each nudged by a
   random offset up to the jitter you set — so the pattern is realistic but
   never identical two weeks running.
3. When the simulation stops it can switch the simulated lights back off.

Recording pauses automatically while a simulation is running, so the replay is
never recorded back into your history.

## Options

| Option | Default | Meaning |
|---|---|---|
| `record_days` | `14` | How many days of history to keep and record. Older events are pruned hourly. |
| `entities` | `[]` | Specific entities to record (e.g. `light.lounge`). Leave empty to auto-watch **all** lights. |
| `include_switches` | `false` | When auto-watching, also include `switch.*` (for lamps on smart plugs). Ignored if `entities` is set. |
| `jitter_minutes` | `15` | Maximum random time shift applied to each replayed event. `0` = exact replay. |
| `min_events_per_day` | `2` | A candidate source day must have at least this many events to be chosen for replay. |
| `away_entity` | `""` | Optional. An entity that starts/stops the simulation automatically. States `on`/`away`/`not_home` start it; `off`/`home` stop it. Works with an `input_boolean`, a `person`, or a zone-presence helper. |
| `restore_off_on_stop` | `true` | When a simulation stops, turn off the lights it had switched on. |

## Control

Open **Presence** in the sidebar (ingress) to:

- Pause/resume recording,
- Start/stop a simulation,
- See how much data has been gathered and which lights are watched.

## Notes

- Give it at least a few days of recording before the first simulation so each
  weekday has something to replay. Until then it falls back to the richest day
  it has.
- For automatic away triggering, create an `input_boolean` (or use a `person`)
  and set it as `away_entity`, then toggle it from your own "everyone left"
  automation.
