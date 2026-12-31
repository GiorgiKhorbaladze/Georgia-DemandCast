# Historical analytics (experimental branch)

Branch `claude/historical-analytics`, built on PR #3 (which contains PR #2). Experimental:
no UI page and no model yet. Outputs are private derived observations and are written to
`data/analytics/` (ignored by Git). This file contains no data values.

Run: `python -m src.analytics` (reads `data/processed/demand.csv`). Writes thirteen CSV tables,
`duration_curves.csv` and a self-contained Plotly `report.html`.

## Methodological status

| Item | Treatment |
|---|---|
| Unit | **Owner-specified** (docs/Source-Discovery.md section 4b): hourly values are MW, used as stored. "Sum" is the sum of a day's observed hourly values: MWh only for a day with all 24 hours, otherwise not an energy total. Charts say "MW (hourly value, as stored)" |
| Hour labels 1-24 | Label h = GSE index h-1, the hour starting (h-1):00 Asia/Tbilisi (**owner rule**, no provider document). Kept as source labels; no clock timestamps are built |
| Series composition, QUALITY codes | **UNCONFIRMED** |
| Day types | Weekday = Mon-Fri, weekend = Sat-Sun, calendar only |
| Public holidays | **Not applied by default.** `--holidays bundled` applies `src/calendar_ge.py`, frozen from python-holidays 0.110 (community-maintained) and marked **UNVERIFIED**: not checked against the Labour Code or the yearly decrees on matsne.gov.ge. Every table then says so in its first line |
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
| Daily peak and minimum timing | `peak_timing`, `minimum_timing`: days per month on which the daily peak (minimum) falls on each hour label |
| Days for review | `unusual_days`: daily mean against the same weekday in the surrounding four weeks, robust score (median and MAD), listed at abs(score) >= 3.5; no cause assumed |
| Month and year comparisons | `monthly_yoy` (mean per hour of each month and change vs the same month a year before, leap-neutral); `compare_periods(data, a, b)` for any two years or months (hours, sum, mean, peak, min, difference); `cagr` |
| Holidays (only with `--holidays bundled`) | `holiday_impact`: each listed holiday's daily mean against the same weekday in the surrounding four weeks |
| Hours for review | `hourly_anomalies`: each hour against the same hour label on the surrounding +/- 7 days, robust score >= 6; `flat_runs`: 3 or more consecutive hours with exactly the same stored value. Listed, never removed |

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

- The most frequent daily-peak hour label moves from the evening in winter to the afternoon
  in July-August, consistent with the summer annual peaks above (label h = the hour starting
  (h-1):00 Asia/Tbilisi, owner rule). Peak timing becomes a forecast metric later, so this is the
  baseline to beat.
- About 30 days in five years are flagged as unusual; they include 1 January and dates in
  the Orthodox Easter period. They are review candidates, not exclusions: a verified holiday
  list would explain part of them.
- No overlap yet between this archive (ends 2025-12-31) and the live GSE 3-minute data
  (rolling 30 days, 2026-11 onwards): the hour convention cannot be tested by
  reconciliation until a 2026 workbook covering the live period is available.
- Holidays: matsne.gov.ge refused automated access on 2026-12-06, so the Labour Code list
  and the yearly decrees could not be read. With the unverified bundled calendar
  (2026-12-11 run, 88 holidays in 2021-2025): the median holiday daily mean is 0.98 of the
  same-weekday neighbours (range 0.86-1.13), i.e. a small effect on average.
- Review lists on the full archive: 93 hours with robust score >= 6 against the same hour
  label nearby, and 2 runs of three identical hours (2022-05-24 and 2025-02-07, hour labels
  14-16). Causes not established.

## Acceptance criteria for this stage

- [x] All requested views computed from the validated archive, in one reproducible command.
- [x] Unit, hour convention, weekend definition and missing holidays stated in every table
  (first line) and in the report banner.
- [x] Synthetic-data tests with hand-checkable answers for totals, leap-neutral growth,
  peak/minimum labels, weekly and day-type profiles, seasonal index, duration curve,
  holiday separation and precision (tests/test_analytics.py); CI needs no private data.
- [x] Outputs written only under `data/` (ignored); a test checks this.
- [x] Daily peak and minimum timing, and days for review, with synthetic tests.
- [x] Month and year comparisons, holiday impact (unverified calendar, opt-in), hourly
  anomalies and flat runs, with synthetic tests.
- [ ] Verified public-holiday list (blocked: needs a documented source per year; matsne.gov.ge
  refuses automated access, so the owner or CENTRAL should supply the official texts).
- [ ] Unit and interval convention confirmed (blocked: Q2, Q3).
- [ ] Owner review of the observations above before any of them is used in a model or
  shown in the dashboard.
