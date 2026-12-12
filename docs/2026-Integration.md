# 2026 data integration and blackout-aware evaluation (method)

Status: RESEARCH. Not an operational forecast; no production model is selected (needs CENTRAL).
Units, demand definition and hour convention remain UNCONFIRMED.

**Publication rule.** This public page describes methods only. Owner-derived material - the event
registry, data-quality findings, evaluation results and any figure computed from the private
workbooks - is kept out of the repository until the owner approves its publication
(CENTRAL: derived results need separate authorisation). Locally it lives under `data/private/`
(ignored by Git); the dashboard shows it only to the signed-in owner, or publicly once approved in
`config/public_datasets.json`.

## 1. 2026 workbook
- Parser `ingest.headed_observations`: columns located by header (`პერიოდი`, `1`-`24`, `Max`, `Min`,
  `Deviation`, year column); summary rows (`ოპერატიული`, `ფაქტი`, `სხვაობა`) skipped; empty template
  days allowed only at the end. Hourly values are taken unchanged; Max/Min/Deviation must agree with
  the hours on every day; the daily column is a control only (`ingest.control_report`), never used to
  change a value.
- One dispatcher (`ingest.workbook_observations`) serves both the CLI build and the dashboard upload.
- The archive build keeps the 2021-2025 part byte-identical; a year must appear once.

## 2. System events (`src/events.py`)
- Registry: `events.registry_path()` - `DEMANDCAST_EVENTS`, else `data/private/system_events.json`,
  else the empty template `config/system_events.example.json`. Dates only; start, end and recovery
  stay null until documentary evidence is recorded.
- Hour regimes are CANDIDATES from a ratio to the median of the previous four same-type non-event
  days (BLACKOUT < 0.6; RECOVERY < 0.9 right after a blackout hour). An hour label is not the event
  start time. A confirmed date where no hour passes the rule stays a date without flagged hours.
- Actual values are never changed; `expected_normal` is an ESTIMATE, always labelled as such.

## 3. Frozen 2026 test
`tournament.PERIODS["test2026"]` runs the models and parameters fixed before 2026, unchanged; the
period end follows the final workbook. Results are split by target date so that hours added by a
later workbook are reported separately (`test2026_split.json` in the private results bundle).
Weather runs use only vintage forecasts (Open-Meteo previous_runs, day-2 lead), labelled as a proxy
without exact receipt provenance.

## 4. Slices and blackout treatments (`src/forecast/blackout_study.py`)
Slices by target hour partition every hour: normal, event_day_normal, blackout, recovery, after7
(NORMAL hours in the 7 days after an event day), suspected_anomaly. Each slice reports pairs and
origins. Blackout and recovery slices are reported apart, never inside a headline figure.
Treatments: A all data; B exclude flagged training targets; C weight 0.1; D estimated-normal history.
**D is an ORACLE SENSITIVITY**: the retrospective registry has no verifiable known_at, so D assumes
the event was known when the hour was observed; it is excluded from deployable performance and model
selection. A deployable version needs a real-time, time-stamped event flag (CENTRAL decision).
