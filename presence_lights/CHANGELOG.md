# Changelog

## 0.1.0 — 2026-12-14
- Initial release.
- Records watched lights (on/off, brightness, colour) into a local SQLite DB,
  tagged by weekday and time of day.
- Presence simulation: replays the most recent matching-weekday profile with
  per-event time jitter.
- Ingress control panel: record on/off, simulate on/off, data stats.
- Options: `record_days` (1–90), `entities`, `include_switches`,
  `jitter_minutes`, `min_events_per_day`, `away_entity`, `restore_off_on_stop`.
