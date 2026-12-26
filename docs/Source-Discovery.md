# Milestone 1 - Source discovery and governance

Status: **partial**. Workbook structure and integrity are verified. Unit, demand definition
and hour-interval convention are **UNCONFIRMED** and stay so until documentary evidence is
recorded here. Questions that need the data provider, the public GSE site or the owner are
open and listed with what would close them. External data that has not been verified is
not used.

Evidence date: 2026-12-06. This file holds no observation values, totals, file hashes or
sizes: those stay in the owner's private environment (SECURITY.md; CLAUDE.md).

## 1. Status of the key definitions

| Item | Status | Evidence so far |
|---|---|---|
| Unit of hourly values | **UNCONFIRMED** | No unit appears anywhere in the workbooks. The daily column equals the hourly sum divided by 1000; this is internal arithmetic only and identifies no unit |
| Demand definition (what is included) | **UNCONFIRMED** | No definition in the workbooks or the package |
| Hour-interval convention (meaning of labels 1-24, time zone) | **UNCONFIRMED** | Labels 1-24 are kept as source labels. Every day has 24 values, so no clock change appears in the data; that alone does not establish the convention |
| Publication rights (GSE public sources) | **OWNER-CONFIRMED / CLEARED** (2026-12-26) | Project owner confirmed that the relevant GSE demand data are publicly available and that GSE agrees to their use in this project. Scope: GSE public sources only (section 4a). Not covered: owner/private workbooks, Pipeworx relay, visibility changes. No written GSE document is stored in this repository |
| Revision practice | **UNCONFIRMED** | Unknown; any change to a registered file is now detected (section 5) |
| 2026 coverage | **NOT SUPPLIED** | No 2026 workbook; a new file is reported as `unregistered` until authorized |

## 2. Verified: owner-supplied workbooks

Checked locally on the five workbooks in `data/raw/gse/`.

| Item | Finding |
|---|---|
| Files | `2021.xlsx` to `2025.xlsx` |
| Layout | 12 sheets `01`-`12`; row 2 holds headers `პერიოდი`, `0`, `1`-`24`, `Max`, `Min`; one row per calendar day; 30-day months end with one fully empty row; no summary rows |
| Coverage | 1,826 days, 43,824 hourly values (8,760 per year; 8,784 in 2024), no duplicates, no gaps |
| Daily column `0` | Equals the sum of the 24 hourly values / 1000 on every day (tolerance 1e-6) |
| `Max` / `Min` columns | Equal the maximum and minimum of the 24 values on every day (0 mismatches); enforced by `src/ingest.py` |
| Text in workbooks | Only `პერიოდი`, `Max`, `Min`: no unit, source name, definition or issue date |
| File metadata | No author; all five last modified 2026-03-26 (13:10-13:15). These are prepared copies; that they are unaltered provider originals is not shown |
| Reproducibility | `python src/ingest.py` rebuilds the packaged `data/processed/demand.csv` byte for byte with the validation in this PR |
| Owner audit file | Annual row counts, minima, maxima and sums in `docs/private-audit.csv` match the processed data exactly |

### Precision and the non-integer values

Values are kept exactly as stored. `src/ingest.py` writes each value with Python's
shortest round-trip representation, the dashboard loads it with round-trip precision and
its CSV download copies the archive lines byte for byte. Nothing is rounded.

Values to 2022 are integers. Non-integer values appear from November 2023:

| Period | Non-integer hourly values |
|---|---|
| 2023-11 | 192 (8 whole days) |
| 2024 | 311, mostly in whole-day blocks of 24 |
| 2025-01 to 2025-05 | 118 |
| 2025-06 to 2025-12 | 4,912 (almost every hour) |

They are stored with up to 17 significant digits; some trailing digits are typical of
binary floating-point results (for example a value ending in `...00001`). Whole-day
blocks and long fractional parts are consistent with computed values (estimated,
corrected or aggregated) and with a change of method around June 2025. This is an
inference, not a finding. The values are not altered; the provider must explain them
before these hours are treated as equivalent to earlier ones in training or evaluation.

## 3. Open: needs the data provider or the owner

| # | Question | What closes it |
|---|---|---|
| Q1 | Demand definition: inclusion of transmission and distribution losses, exports, generator own use, pumping, consumption in Abkhazia, large direct consumers | Written definition from the provider |
| Q2 | Unit of the hourly values and of the daily column | Provider documentation |
| Q3 | Hour convention and time zone of labels 1-24 | Provider documentation |
| Q4 | Rights to publish the series, derived statistics and forecasts | GSE public sources: owner-confirmed 2026-12-26 (section 4a). Private workbooks: still open |
| Q5 | Revision practice and how revisions are announced | Provider practice |
| Q6 | Origin of the non-integer values (section 2) | Provider explanation |
| Q7 | Authorized 2026 source | Owner authorization |
| Q8 | Independent source for monthly and annual reconciliation (Backlog 2) | Owner selects a source after the check in docs/GSE-Source-Check.md |

## 4. Public sources: checked 2026-12-26 (hosts now allowed in the session)

Only what the source itself shows is recorded. Code of the GSE website is evidence of how the
website presents data, not a provider definition; nothing below moves a status in section 1
from UNCONFIRMED.

| Item | Evidence (accessed 2026-12-26) | What it shows | What it does not show |
|---|---|---|---|
| Page | `https://gse.com.ge/ka/momkhmareblebistvis-60/monatsemebi-eleqtroenergetikuli-sistemidan-61/tsarmoeba-da-mokhmareba-121` (menu id 121, „წარმოება და მოხმარება“) | A browser application; content comes from the component `assets/DemandTracking-*.js`; `admin.gse.com.ge/api/ka/menu/tsarmoeba-da-mokhmareba-121` holds no page text | No documented API and no hourly export file on the server |
| Data files | same component | It reads `admin.gse.com.ge/storage/uploads/fact/GSE_EXPORT_NEW_PERIOD_03M_DDMMYYYY_HHMM.XML` (3-minute) and `.../consumption_files/excel/FORECAST-YYYYMMDD.xls` (day-ahead): the files DemandCast already collects (src/live/gse.py) | Publication schedule, revision policy |
| Series name | same component | Block `TOTAL CONSUMPTION` is shown as „სულ მოხმარება“; forecast-file rows read: „სულ მოხმარება“, „სულ მიწოდება“, generation by type, export (-), import (+) | What „სულ მოხმარება“ includes (losses, own use, Abkhazia, pumping, direct consumers) |
| Unit on screen | same component | Chart tooltips label fact and forecast values „MW“ | Provider documentation of the unit |
| Hourly values | same component | The website's hourly table averages the 20 three-minute files named HH:00 ... HH:57 for hour HH (hour-START grouping, missing tie-line slots counted as 0), rounds to 2 decimals and labels the downloaded sheet „მგვტ.სთ“ | That this is GSE's official hourly method. DemandCast keeps both groupings (docs/Live-Channels.md, item 6), never fills gaps and does not round |
| Terms | site footer (`admin.gse.com.ge/api/{ka,en}/translations`, key `rights`) | „GSE. ყველა უფლება დაცულია“ / "GSE. All rights reserved." No terms-of-use or open-data page in the site menu (`api/ka/menu`); „კონტრაქტის პირობები“ (id 35) concerns procurement | Any permission to republish values. "All rights reserved" is not a licence |

Consequences: unit, demand definition and hour convention stay UNCONFIRMED, for the owner's
workbooks and officially. The public display of GSE values rests on the owner's decision
(docs/Release-v1.md, "Publishing real data"; PR #25), not on a stated licence. Note that the
website groups hours by START while DemandCast's experimental live models use hour END
(src/compare_live.py); which matches the owner's archive is open (Q3). ESCO, Geostat and GNERC
are reachable now but were not reviewed in this pass (Q8 stays open).

## 5. Governance and controls

- Repository: **public** on GitHub as of 2026-12-26 (observed), although this document and the
  project instructions describe it as private. Visibility is an owner decision; the development
  session does not change it. GitHub Free. Branch protection and rulesets are unavailable (API
  answers 403). Owner decision: stay on the free plan. The rules are therefore procedural
  and written in CLAUDE.md: no direct push to `main`, no force-push, no self-approval, no
  merge without independent QA of the exact HEAD.
- Private manifest: `python -m src.manifest --write` registers the raw workbooks by size
  and SHA-256 in `data/manifest/raw_gse_manifest.csv`, which is ignored by Git.
  `--check` fails on a changed, missing or unregistered file and should run before
  `python src/ingest.py`.
- Validation: `src/ingest.py` rejects Excel booleans and text, missing or extra rows,
  changed headers, daily-total and `Max`/`Min` mismatches; the last good `demand.csv` is kept.
- CI uses synthetic workbooks only, and fails if a tracked file matches a private pattern.

Parquet and DuckDB layers are deferred until Q1-Q3 are answered, as CLAUDE.md requires
schema verification first.

## Owner clarification, 2026-12-13
Display hourly average power and live demand in MW and energy over complete hours in MWh. The owner supplied these units. Hour boundaries, source comparability, losses and geographic scope remain open. Do not splice 3-minute samples into the hourly archive.


## 4a. Public-data rights and attribution (owner confirmation, 2026-12-26)

**Decision record.** The project owner confirmed on 2026-12-26 that the relevant GSE demand data are publicly available and that GSE agrees to their use in Georgia DemandCast. The public-data rights gate is therefore **cleared for the GSE public sources listed below**. The evidence is the owner's statement; no GSE letter or licence text is held in this repository. If a written GSE confirmation exists, record its reference here.

**Scope: cleared**
- GSE 3-minute demand export (XML) read from the GSE website, and the derived hourly aggregates;
- GSE published day-ahead forecast files (FORECAST xls), stored as published and received (versions kept, never edited).

**Scope: not cleared by this record**
- owner/private Excel workbooks (2021-2025 and 2026), and any value or layout derived from them;
- the Pipeworx relay (stays excluded from public display);
- any change to repository or app visibility, which remains a separate owner decision.

**Still UNCONFIRMED, unaffected by this record:** the unit, the demand perimeter, the hour convention (including the workbook `0` column), the official forecast cutoff and the quality-code meaning.

**Attribution (to show wherever GSE values are displayed or exported):** „წყარო: სს „საქართველოს სახელმწიფო ელექტროსისტემა“ (სსე), gse.com.ge“ / "Source: Georgian State Electrosystem (GSE), gse.com.ge". Exports keep the source file name, the received time (UTC) and the source modified time where available.

**Provenance:** each stored GSE record keeps the channel, the received time (UTC), the source last-modified time and a content hash. Forecast versions are insert-only. DemandCast forecasts are issued immutably and scored prospectively only.

## 4b. Owner decisions record (2026-12-26)

| Item | Decision | Status |
|---|---|---|
| Display units | MW for power and live demand; MWh for energy over complete hours | **Owner-specified;** applied in the UI in #46 on the owner's explicit "კი, გააკეთე". Source-file metadata (e.g. the workbook daily-total formula) is not treated as proof of a unit and is recorded separately |
| Hour-label convention | Owner: a label marks the **start** of a one-hour interval, Asia/Tbilisi; "0 = 00:00-01:00" | **Owner-confirmed as a counting rule.** It does **not** explain the owner workbooks: there, column C is headed `0` but holds a daily-total formula (`=SUM(D:AA)/1000`), and the hourly values are in D:AA headed `1`-`24`. Workbook column `0` is therefore **not** an 00:00-01:00 value. Open: does the 0-01 rule refer to the GSE live timestamps / first interval while column C is a daily total, and how do workbook columns `1`-`24` map to clock intervals (to be confirmed with GSE or the owner)? `final_mappings` stays empty until then |
| Day-ahead forecast cutoff | Issued before 17:00 Asia/Tbilisi on D-1 | **Owner-confirmed;** applied to the research study in #49 on the owner's explicit "კი, გააკეთე". Replaces the research-only 10:30 assumption for the official day-ahead comparison |
| db/004 (provisional hours schema) | - | **Pending explicit authorization.** Additive schema change (no data deletion found), but still a schema change: not applied; `PROVISIONAL_SYNC_APPROVED` stays off |
| final_mappings | Unknown | **Open.** Stays empty; finals do not replace provisional values |
| Quality rule | Unknown | **Open.** The provisional working rule (all 20 slots ACT) stays labelled provisional |
| Prospective holdout | Recommended protocol (not owner-approved) | Shadow test over **30 eligible days**. Start only once the daily issue archive and GSE forecast vintages received in advance are stored reliably. Models and metrics are frozen beforehand; no tuning during the holdout; comparison only on common issue origins and targets. No start date is set. No superiority claim before results |
| Repository/app visibility | Public | **Owner decision 2026-12-26**, explicit; supersedes the earlier "private" project instruction. GitHub already reports the repository public, so no setting is changed. Private workbooks and their values stay out of Git |
| Commit ca9d953 (reverted workbook-layout note) | No history rewrite | Owner reviewed the diff: layout/header and formula description only, no workbook values. If even the layout should not be public, simplify it with a new commit; no force-push |
| Target series / demand perimeter | Operational target: GSE's publicly published consumption series, **exactly as published** | **Owner-confirmed.** No component is added or removed, and no generation + import - export formula is built. The official composition (source methodology) is still to be clarified |
