# Milestone 1 - Source discovery and governance

Status: **partial**. The workbook structure and integrity checks are verified. Every
question that needs the source owner, the public GSE site or GitHub settings is open,
and is listed below with what would close it. Nothing here is a conclusion about the
meaning of the data.

Evidence date: 2026-12-06. This file holds no observation values: magnitudes, totals and
private files stay outside Git (SECURITY.md).

## 1. Verified: owner-supplied workbooks

Checked on the five workbooks in `data/raw/gse/` (registered in
`metadata/raw_gse_manifest.csv` by size and SHA-256).

| Item | Finding |
|---|---|
| Files | `2021.xlsx` to `2025.xlsx`; no 2026 workbook supplied |
| Layout | 12 sheets `01`-`12`; row 2 holds headers `პერიოდი`, `0`, `1`-`24`, `Max`, `Min`; one row per calendar day |
| Coverage | 1,826 days, 43,824 hourly values (8,760 per year; 8,784 in 2024), no duplicates, no gaps |
| Hours | Every day has 24 values, including the last Sundays of March and October: no 23- or 25-hour days |
| Daily total (column `0`) | Equals the sum of the 24 hourly values / 1000 on every day (tolerance 1e-6) |
| `Max` / `Min` columns | Equal the maximum and minimum of the 24 values on every day (0 mismatches); now enforced by `src/ingest.py` |
| Text in workbooks | Only `პერიოდი`, `Max`, `Min`: **no unit, source name, definition or issue date** |
| File metadata | No author; all five last modified 2026-03-26 (13:10-13:15). These are prepared copies, not shown to be GSE originals |
| Reproducibility | `python src/ingest.py` rebuilds the packaged `data/processed/demand.csv` byte for byte, before and after this PR's added check |
| Owner audit file | The annual row counts, minima, maxima and sums in `docs/private-audit.csv` match the processed data exactly |

### Anomaly for owner review: non-integer values

Values to 2022 are integers. From November 2023 some values carry up to 13 decimals:

| Period | Non-integer hourly values |
|---|---|
| 2023-11 | 192 (8 whole days) |
| 2024 | 311, mostly in whole-day blocks of 24 |
| 2025-01 to 2025-05 | 118 |
| 2025-06 to 2025-12 | 4,912 (almost every hour) |

Whole-day blocks and long decimal tails suggest computed values (estimated, corrected or
aggregated from sub-hourly data) rather than metered hourly readings, and the switch in
June 2025 suggests a change of source system or method. This is an inference, not a
finding: it must be confirmed with the data provider before these hours are treated as
equivalent to earlier ones in model training or evaluation.

## 2. Open: needs the owner or the data provider

| # | Question | Why it matters | What closes it |
|---|---|---|---|
| Q1 | Demand definition: what does the series include (transmission and distribution losses, exports, generator own use, pumping, consumption in Abkhazia, large direct consumers)? | Comparability with any independent source and with any public statistic | Written definition from the provider |
| Q2 | Unit of hourly values (MW average or MWh per hour) and of the daily column (sum / 1000 suggests GWh if hourly is MWh) | All metrics, totals and charts | Provider confirmation; the workbooks state no unit |
| Q3 | Hour convention: does label `1` mean 00:00-01:00 (hour ending 01:00)? Time zone? | Alignment with weather and with Day-Ahead products | Provider confirmation. Constant 24 hours per day is consistent with fixed UTC+4 without DST; that is background knowledge to verify, not a proof |
| Q4 | Rights: may the series, derived statistics and forecasts be published, and under which terms? | Public launch (Backlog 8) and any download page | Provider terms or written permission; owner decision |
| Q5 | Revisions: are past values revised, and how is a revision announced? | Immutable archive and fair prospective scoring | Provider practice; `src.manifest --check` now detects any changed file |
| Q6 | Non-integer values from 2023-11 and 2025-06 (section 1) | Training and evaluation consistency | Provider explanation |
| Q7 | 2026 coverage and authorized source | Live scoring needs a current series | Owner authorization; until then a 2026 file is reported as `unregistered` |
| Q8 | Independent source for monthly and annual reconciliation (Backlog 2) | Validation of totals | Owner selects source (e.g. a published statistical or market-operator series) |

## 3. Blocked in this session

- **Public GSE pages** (`www.gse.com.ge`, `gse.com.ge`): refused by this session's network
  policy, so publication format, latency, history, definitions and terms of use could not
  be checked. Allowing these hosts in the cloud environment, or a manual check by the
  owner, closes this.
- **Repository protection**: the repository is confirmed private. Branch protection and
  rulesets are **not available**: the GitHub API answers "Upgrade to GitHub Pro or make
  this repository public". Nothing technically prevents a direct push or an unreviewed
  merge to `main`; the "independent audit before merge" rule is procedural only. Options
  for the owner: GitHub Pro (recurring cost, against the zero-cost target), a public
  repository (unacceptable while private data rules apply), or a written procedural
  control with audit evidence on each PR.
- **Actions settings** could not be read through this session's proxy; whether CI runs on
  this PR must be checked on the PR page.

## 4. Controls added in this milestone

- `metadata/raw_gse_manifest.csv` and `python -m src.manifest --check`: fails on a changed,
  missing or unregistered workbook. Run it before `python src/ingest.py`.
- `src/ingest.py` now also rejects a day whose `Max`/`Min` columns disagree with its
  hourly values; the last good `demand.csv` is kept, as before.
- Synthetic-workbook tests (`tests/test_source_checks.py`) cover a full leap year, the new
  check, the daily-total check and the manifest. CI needs no private data.

Parquet and DuckDB layers are deferred until Q1-Q3 are answered, as CLAUDE.md requires
schema verification first.
