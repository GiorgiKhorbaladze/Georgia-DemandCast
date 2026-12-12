# 2026 data integration and blackout-aware evaluation

Status: RESEARCH. Not an operational forecast; no production model is selected (needs CENTRAL).
Units, demand definition and hour convention remain UNCONFIRMED. Private data stays out of Git:
this page gives aggregate results only.

## 1. 2026 workbook (2026-01-01 to 2026-10-21)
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
Slices by target hour: normal 6,648 h, blackout 7 h, recovery 3 h, after7 (normal hours within 7 days
after an event) 357 h. Blackout hours are not forecastable by any model (MAE ≈ 1,200-1,300) and must be
reported separately, never mixed into a headline figure without a note.

Treatments (A all data, B exclude flagged training targets, C weight 0.1, D estimated-normal history):
- B and C change almost nothing (10 flagged hours among ~50,000 training targets).
- D removes most of the lag contamination after events: after7 MAE, rolling 24h ridge 73.9 -> 48.9,
  daily naive 84.7 -> 57.1; day-ahead daily naive 93.7 -> 66.1, ridge 82.5 -> 62.4, LightGBM 70.7 -> 61.0.
  Normal-slice MAE is unchanged; full MAE improves by about 1-2%.
- Conclusion (research): the damage comes from lag24/lag168 and recent means reading blackout hours as
  history. Replacing them in model inputs with a labelled estimate helps; scoring stays on actuals.
  D in operation would need the event flagged in near real time; that is not available today.

## 5. Temperatures in the workbook
2026: complete (294/294), integers, tmax ≥ tmean everywhere. Against the Open-Meteo 10-point mean:
r = 0.982, bias -2.64 °C; summer mean never above 22 °C, so the location/definition is UNCONFIRMED.
Workday sensitivity (base 18 °C, blackout days excluded): winter +26.5 per HDD (r 0.73), summer +82.9 per
CDD (r 0.73). The 2024/2025 blocks are inconsistent (2025: 77 days with tmax < tmean; 2024 biased +4-5 °C)
and are not used. Forecast tests use only vintage forecasts; the day-ahead rerun uses the previous_runs vintage.

## 6. Data after 2026-10-21
GSE 3-minute exports: on 2026-12-12 slots from 2026-11-12 exist, 2026-11-10 and earlier do not (~30-day
retention). 2026-10-22 to ~11-11 is no longer on GSE. The exports' equivalence with the workbook demand
is UNCONFIRMED, so nothing was imported. Pipeworx retention was not tested (key only in GitHub Secrets).
Recommended: the owner provides the workbook for 22.10 onward.
