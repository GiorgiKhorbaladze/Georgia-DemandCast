# Historical analytics (experimental branch)

Branch `claude/historical-analytics`, built on PR #3 (which contains PR #2). Experimental:
no UI page and no model yet. Outputs are private derived observations and are written to
`data/analytics/` (ignored by Git). This file contains no data values.

Run: `python -m src.analytics` (reads `data/processed/demand.csv`). Writes ten CSV tables,
`duration_curves.csv` and a self-contained Plotly `report.html`.

## Methodological status

| Item | Treatment |
|---|---|
| Unit | **UNCONFIRMED.** Values are summed and averaged as stored. "Sum" is the sum of hourly source values, not a confirmed energy total; charts say "unit UNCONFIRMED" |
| Hour labels 1-24 | Source labels; interval convention **UNCONFIRMED**; no clock timestamps are built |
| Day types | Weekday = Mon-Fri, weekend = Sat-Sun, calendar only |
| Public holidays | **Not applied.** `prepare(frame, holidays=...)` accepts a list, to be supplied only once verified against the Labour Code and the government decrees for each year (matsne.gov.ge) |
| Precision | No rounding in calculations; display only rounds |
| Growth | Growth of the annual sum (affected by the 2024 leap day) and of the mean per hour (leap-year neutral) are both reported, plus peak growth |
| Non-integer values from 2023-11 | Included as stored; a per-month precision table and chart flag the change (Q6) |

## Outputs

| Requirement | Table / chart |
|---|---|
| Annual profile, peaks and minima, growth | `annual`: hours, sum, mean, peak and minimum with date and hour label, load factor, growth % |
| Monthly profile, seasonality | `monthly` (sum, mean, peak, min, seasonal index = monthly mean / annual mean); `seasonality` (mean and range of the index by calendar month) |
| Weekly profile | `weekly_profile`: weekday x hour label |
| Hourly profiles | `hourly_profile_season`, `hourly_profile_month` |
| Working vs rest days | `day_types` (by hour label, with weekend/weekday ratio), `day_types_by_year` |
| Load duration curve | `duration_curves` (full, per year), `duration_summary` (P0.1 ... P100) |
| Data quality context | `precision_profile` |

## Observations for review (qualitative; values in the private report)

- The annual level fell in 2023 and recovered in 2024-2025; the cause is not established.
- The 2024 and 2025 annual peaks fall in summer (August, July), the 2021-2023 peaks in
  winter, and the 2025 duration curve is steeper at the top. The 2025 change coincides with
  the change in stored precision (Q6) and must be checked with the data provider before it
  is read as a change in demand.
- The weekend level is only slightly below the weekday level in every year, which points
  to a large continuous base load (inference).
- Some annual minima fall in daytime hours on single days; they may be events, data
  substitutions or holidays, and need checking against operational records.

## Acceptance criteria for this stage

- [x] All requested views computed from the validated archive, in one reproducible command.
- [x] Unit, hour convention, weekend definition and missing holidays stated in every table
  (first line) and in the report banner.
- [x] Synthetic-data tests with hand-checkable answers for totals, leap-neutral growth,
  peak/minimum labels, weekly and day-type profiles, seasonal index, duration curve,
  holiday separation and precision (tests/test_analytics.py); CI needs no private data.
- [x] Outputs written only under `data/` (ignored); a test checks this.
- [ ] Verified public-holiday list (blocked: needs a documented source per year).
- [ ] Unit and interval convention confirmed (blocked: Q2, Q3).
- [ ] Owner review of the observations above before any of them is used in a model or
  shown in the dashboard.
