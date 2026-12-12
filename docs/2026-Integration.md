# 2026 data integration and blackout-aware evaluation

Status: RESEARCH. Not an operational forecast; no production model is selected (needs CENTRAL).
Units, demand definition and hour convention remain UNCONFIRMED. Private data stays out of Git:
this page gives aggregate results only.

## 1. 2026 workbook (final: 2026-01-01 to 2026-12-10)
Owner/CENTRAL decision 2026-12-12: the later workbook "მოხმარება 2026.xlsx" is final for this release;
the archive is 52,080 hours (2021-01-01 to 2026-12-10). Its first 7,056 hours are identical (date, hour,
value) to the earlier 2026.xlsx described below; 1,200 hours (2026-10-22 to 2026-12-10) are added.
Recorded, not changed: 2026-10-01 and 2026-11-01 have identical 24-hour profiles; 2026-11-16 differs
from the workbook's daily column by more than 2% (units of that control UNCONFIRMED).

### Earlier workbook (2026-01-01 to 2026-10-21), as first integrated
- Parser `ingest.headed_observations`: columns located by header (`პერიოდი`, `1`-`24`, `Max`, `Min`,
  `Deviation`, year column), summary rows (`ოპერატიული`, `ფაქტი`, `სხვაობა`) skipped, empty template days
  allowed only at the end. Hourly values are taken unchanged; the daily column is a control only.
- 294 days, 7,056 hours, 0 duplicates, 0 gaps; Max/Min/Deviation agree with the hours on every day.
- Combined archive 2021-2026: 50,880 hours; the 2021-2025 part (43,824 lines) is byte-identical to before.
- Control (sum of hours / 1000 vs daily column, units assumed, UNCONFIRMED): total -0.082%; daily median
  -0.051%, range -2.36% to +0.81%; 29 days beyond ±0.5%. Not explained; recorded, nothing adjusted.
- The workbook's 2024/2025 comparison columns do not equal the archive sums exactly (likely operational
  figures); May "ფაქტი" for 2024/2025 equals April's (probable copy error). Reported to the owner.

## 2. System events (`config/system_events.json`, `src/events.py`)
Blackout dates 2026-07-24, 2026-07-25, 2026-08-05 are confirmed by the owner. Start, end and recovery
times are UNCONFIRMED and stored as null. Hour regimes are CANDIDATES from a ratio to the median of
the previous four same-type non-event days (BLACKOUT < 0.6, RECOVERY < 0.9 after a blackout hour):
7 BLACKOUT and 3 RECOVERY hours. An hour label is not the event start time. Actual values are never
changed; `expected_normal` is an ESTIMATE (reference × level of the 24 hours before the event).
22.10.2026 onward is MISSING_DATA.

## 3. Frozen 2026 test (models and parameters as fixed before 2026; no weather)
Weather vintage could not be fetched (Open-Meteo previous-runs HTTP 429), so weather models were not run
in the first run (labelled "no weather"); see the rerun below. MAE (units UNCONFIRMED):

| Horizon | daily naive | ridge | LightGBM | CatBoost |
|---|---|---|---|---|
| Rolling 24h | 64.0 | 54.2 | 53.8 | 53.0 |
| Fixed day-ahead | 72.8 | 63.5 | 61.9 | 62.1 |
| 7 days | 86.4 | 70.5 | 72.2 | 71.8 |
| 30 days | 107.9 | 83.5 | 81.1 | - |

2025 test (full year, with weather) vs 2026 (Jan-Oct, no weather), day-ahead MAE: ridge 57.1 -> 63.5,
LightGBM 58.0 -> 61.9, CatBoost 57.5 -> 62.1; 30-day MAE improved (LightGBM 111.1 -> 81.1). Periods differ
in season mix and weather input, so this is indicative only. Day-ahead bias is negative in both years.

**Rerun with weather (same frozen configuration, 2026-12-12, after the rate limit cleared).** Weather
vintage: Open-Meteo previous_runs day 2, Tbilisi; coverage 100%. Models without weather give identical
results. Fixed day-ahead MAE: LightGBM+weather 57.1 (without 61.9, -7.8%; 2025: 54.5), Ridge+weather 61.8
(2025: 55.8). Persistent negative day-ahead bias (LightGBM+weather -18.2) remains, as in 2025.

Intervals calibrated on 2025 residuals: 80% coverage 0.75-0.79 on 2026 (slightly under-covering), 0 on
blackout hours.

## 4. Slices and blackout treatments (`src/forecast/blackout_study.py`)
Slices by target hour now partition every hour (QA 2026-12-12): normal, event_day_normal (NORMAL hours
on the three event days), blackout, recovery, after7 (NORMAL hours in the 7 days after an event day,
event days excluded), suspected_anomaly. Hours in 2026: 6,648 + 62 + 7 + 3 + 336 + 0 = 7,056.
The earlier after7 (357 h) included the 21 NORMAL hours of 25.07, which is itself an event day.
The complete regime table (`events.regimes`) labels every hour of the archive; the slices are its
target-hour view for the test period only.

Sample counts (pairs / origins, every model of the horizon on the same grid):

| Horizon | full | normal | event_day_normal | blackout | recovery | after7 |
|---|---|---|---|---|---|---|
| Rolling 24h | 169,344 / 7,079 | 159,552 / 6,717 | 1,488 / 114 | 168 / 76 | 72 / 72 | 8,064 / 382 |
| Fixed day-ahead | 7,056 / 294 | 6,648 / 277 | 62 / 3 | 7 / 3 | 3 / 3 | 336 / 14 |
| 7 days | 49,392 / 300 | 46,536 / 295 | 434 / 15 | 49 / 15 | 21 / 15 | 2,352 / 24 |
| 30 days | 30,240 / 47 | 28,488 / 47 | 269 / 6 | 30 / 6 | 13 / 6 | 1,440 / 7 |

Blackout and recovery slices are tiny (3 events); their MAE (≈ 1,200-1,300 on blackout hours) only
shows that no model forecasts an outage. They are reported apart, never inside a headline figure.

Treatments: A all data; B exclude flagged training targets; C weight 0.1; D estimated-normal history.
- B and C change little (10 flagged hours among ~50,000 training targets); C helps LightGBM day-ahead
  after events (after7 66.5 -> 62.9).
- **D is an ORACLE SENSITIVITY, not a deployable method.** The retrospective registry has no
  verifiable known_at / receipt time and flags are selected by hour position, so D assumes the event
  was known when the hour was observed. D is excluded from deployable performance and model
  selection. Under that assumption, after7 MAE: rolling 24h daily naive 75.5 -> 58.3, ridge 67.2 -> 48.6,
  LightGBM 56.4 -> 51.5; day-ahead ridge 76.4 -> 60.1, LightGBM 66.5 -> 57.3.
- Reading: the damage after an event comes from lag24/lag168 and recent means. A deployable version
  needs a real-time, time-stamped event flag (not available today); CENTRAL decides whether to build one.
- Weather is the Open-Meteo previous_runs day-2 lead-time proxy without exact receipt provenance.

## 5. Temperatures in the workbook
2026: complete (294/294), integers, tmax ≥ tmean everywhere. Against the Open-Meteo 10-point mean:
r = 0.982, bias -2.64 °C; summer mean never above 22 °C, so the location/definition is UNCONFIRMED.
Workday sensitivity (base 18 °C, blackout days excluded): winter +26.5 per HDD (r 0.73), summer +82.9 per
CDD (r 0.73). The 2024/2025 blocks are inconsistent (2025: 77 days with tmax < tmean; 2024 biased +4-5 °C)
and are not used. Forecast tests use only vintage forecasts; the day-ahead rerun uses the previous_runs vintage.

## 6. Data after 2026-10-21 (superseded: the final workbook covers it to 2026-12-10)
GSE 3-minute exports: on 2026-12-12 slots from 2026-11-12 exist, 2026-11-10 and earlier do not (~30-day
retention). 2026-10-22 to ~11-11 is no longer on GSE. The exports' equivalence with the workbook demand
is UNCONFIRMED, so nothing was imported. Pipeworx retention was not tested (key only in GitHub Secrets).
Recommended: the owner provides the workbook for 22.10 onward.
