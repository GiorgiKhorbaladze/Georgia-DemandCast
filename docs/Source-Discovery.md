# Milestone 1 - Source discovery and governance

Status: **partial**. Workbook structure and integrity are verified. Display units and the
hour-label rule are owner-specified (section 4b); the official composition of the demand series
and the meaning of GSE quality codes stay **UNCONFIRMED** until documentary evidence is
recorded here. Questions that need the data provider, the public GSE site or the owner are
open and listed with what would close them. External data that has not been verified is
not used.

Evidence date: 2026-12-06. This file holds no observation values, totals, file hashes or
sizes: those stay in the owner's private environment (SECURITY.md; CLAUDE.md).

## 1. Status of the key definitions

| Item | Status | Evidence so far |
|---|---|---|
| Unit of hourly values | **OWNER-SPECIFIED** (2026-12-13) | MW for hourly average power and live demand; MWh for energy over complete hours (section 4b). No provider document is stored here |
| Demand definition (what is included) | Target **OWNER-CONFIRMED**; composition **UNCONFIRMED** | Target: GSE's published consumption series, exactly as published (section 4b). Which components it includes is not documented |
| Hour-interval convention (meaning of labels 1-24, time zone) | **OWNER-CONFIRMED** (2026-12-26) | A label marks the start of a one-hour interval, Asia/Tbilisi; GSE index 0 = 00:00-01:00; hour label h = GSE index h-1 (section 4b). No provider document is stored here |
| Publication rights (GSE public sources) | **OWNER-CONFIRMED / CLEARED** (2026-12-26) | Project owner confirmed that the relevant GSE demand data are publicly available and that GSE agrees to their use in this project. Scope: GSE public sources only (section 4a). Not covered: owner/private workbooks, Pipeworx relay, visibility changes. No written GSE document is stored in this repository |
| Revision practice | **UNCONFIRMED** | Unknown; any change to a registered file is now detected (section 5) |
| 2026 coverage | **NOT SUPPLIED** | No 2026 workbook; a new file is reported as `unregistered` until authorized |

## 2. Owner-supplied workbooks

The owner's workbooks are checked locally against the private manifest and the validation in
`src/ingest.py`. Their structure, statistics and check results are private owner material and
are kept in the owner's private environment, not in this repository. Source values are kept
exactly as stored; nothing is rounded, scaled or reinterpreted.

## 3. Open: needs the data provider or the owner

| # | Question | What closes it |
|---|---|---|
| Q1 | Demand definition: inclusion of transmission and distribution losses, exports, generator own use, pumping, consumption in Abkhazia, large direct consumers | Written definition from the provider |
| Q2 | Unit | Owner-specified MW/MWh (section 4b); provider documentation would add written evidence |
| Q3 | Hour convention and time zone of labels 1-24 | Owner-confirmed rule (section 4b); provider documentation would add written evidence |
| Q4 | Rights to publish the series, derived statistics and forecasts | GSE public sources: owner-confirmed 2026-12-26 (section 4a). Private workbooks: still open |
| Q5 | Revision practice and how revisions are announced | Provider practice |
| Q6 | Questions about the owner workbooks | Tracked in the owner's private environment |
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

Consequences: the public website evidence alone does not confirm unit, demand definition or
hour convention; the owner decisions in section 4b, not this evidence, set the unit and hour rule. The public display of GSE values rests on the owner's decision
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
- Validation: `src/ingest.py` rejects invalid cells, missing or extra rows, changed headers and
  internal consistency mismatches; the last good `demand.csv` is kept.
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

**Still open, unaffected by this record:** the official composition of the demand series and the meaning of GSE quality codes. Unit, hour rule, target series and cutoff are recorded as owner decisions in section 4b.

**Attribution (to show wherever GSE values are displayed or exported):** „წყარო: სს „საქართველოს სახელმწიფო ელექტროსისტემა“ (სსე), gse.com.ge“ / "Source: Georgian State Electrosystem (GSE), gse.com.ge". Exports keep the source file name, the received time (UTC) and the source modified time where available.

**Provenance:** each stored GSE record keeps the channel, the received time (UTC), the source last-modified time and a content hash. Forecast versions are insert-only. DemandCast forecasts are issued immutably and scored prospectively only.

## 4b. Owner decisions record (2026-12-26, corrected)

| Item | Decision | Status |
|---|---|---|
| Target series | GSE's publicly published consumption series, **exactly as published** | **Owner-confirmed.** No component is added or removed, and no generation + import - export formula is built |
| Series composition | Unknown | **Open.** Which components the published series includes (losses, own use, pumping, direct consumers, territorial scope) is still to be clarified with GSE |
| Units | MW for power and live demand; MWh for energy over complete hours | **Owner-specified.** Applied in the UI in #46 |
| Hour-label rule | A label marks the **start** of a one-hour interval, Asia/Tbilisi; GSE index 0 = 00:00-01:00; hour label h = GSE index h-1 | **Owner-confirmed** |
| Day-ahead forecast cutoff | D-1 17:00 Asia/Tbilisi | **Owner-confirmed;** applied to the research study in #49 |
| Quality-code rule | Unknown | **Open.** The provisional working rule (all 20 slots ACT) stays labelled provisional |
| final_mappings | Unknown | **Open.** Stays empty; finals do not replace provisional values |
| db/004 (provisional hours schema) | - | **Pending explicit authorization.** Not applied; `PROVISIONAL_SYNC_APPROVED` stays off |
| Prospective holdout | Recommended protocol (not owner-approved) | Shadow test over **30 eligible days**. Start only once the daily issue archive and GSE forecast vintages received in advance are stored reliably. Models and metrics are frozen beforehand; no tuning during the holdout; comparison only on common issue origins and targets. No start date is set. No superiority claim before results |
| Repository/app visibility | Public | **Owner decision 2026-12-26.** No setting is changed. Private workbooks, their values and notes derived from them stay out of Git |
| Commit ca9d953 (reverted note) | No history rewrite | Owner reviewed the diff: no workbook values. No force-push |

## 7. ECMWF IFS forecast vintages via Open-Meteo (Issue #55, stage 1, research/shadow only)

Collector: `src/weather/ecmwf.py`. Model `ecmwf_ifs025`; cities Tbilisi, Rustavi, Kutaisi, Batumi and Zugdidi; variables `temperature_2m`, `relative_humidity_2m`, `apparent_temperature`, `shortwave_radiation`, `wind_speed_10m` and `cloud_cover`. Every snapshot keeps three times apart:
- `issued_utc`: run initialisation, from Open-Meteo model metadata, read before and after the request. A run change in between sets `issued_uncertain`.
- `received_utc`: receipt time.
- Valid times: the hourly grid, Asia/Tbilisi.

Hours of the grid that fall before `issued_utc` are not forecasts. A model input may use only `valid > issued_utc` and only snapshots `received_utc <=` its cutoff.

**Probe result (GitHub Actions, PR #56 run 52326208478, 2026-12-28; Tbilisi, one day per sample, 24 hourly values):**

| Sample day | `previous_runs` (day-1 vintage) | `historical_forecast` |
|---|---|---|
| 2021-06-01 | no values (0/24, all six variables) | no values |
| 2022-06-01 | no values | no values |
| 2023-06-01 | no values | no values |
| 2024-03-01 | 24/24 except `shortwave_radiation` 0/24 | same |
| 2024-06-01, 2025-06-01 | 24/24 all six | 24/24 all six |
| 2026-12-01 | 24/24 all six | request timed out (not counted as missing) |

- **Observed only on the sample days in the table** (one day each, Tbilisi):
  - No ECMWF IFS 0.25° values were returned for 2021-06-01, 2022-06-01 and 2023-06-01.
  - All six variables were returned for 2024-06-01, 2025-06-01 and 2026-12-01 (`previous_runs`).
  - This does not establish coverage of whole years, of other days or cities, or of a continuous period.
  - A live 5-city × 6-variable snapshot (7 days, 0 null values) was collected and validated on the runner.
- **Not verified:**
  - Coverage of any day other than the samples, the first day of coverage, and whether coverage is continuous.
  - Whether `previous_runs` day-1 values come from a run issued before the D-1 17:00 cutoff. The run time is not attached per value.
  - The model metadata reports a native resolution of 10 800 s (3 h); whether the hourly values are interpolated is not verified.
- **Consequence for later stages:** before any forecast-vintage backtest, the full span it uses must be checked day by day for gaps. On the samples, no vintages exist before 2024. Earlier years can only be studied with actual weather (archive), labelled separately.

**Limits and terms: UNVERIFIED in this session.** The open-meteo.com terms pages are not reachable from here. Earlier project documentation records the free API as non-commercial use, CC BY 4.0 attribution and about 10 000 calls a day. Data from a shared IP was refused on 2026-12-28 with "Daily API request limit exceeded"; metadata was still served. Any official or commercial (GSE operational) use needs the owner's legal check and decision first. The collector and probe use 3 and 15 requests per run.


## 8. Pipeworx relay and the public database projection (Issue #1; owner-rights blocker)
Status: **NOT AUTHORIZED** for public reuse (section 4a scope). This is not a decision to keep or stop collecting it.
- **Collection (unchanged):**
  - `pg-sync.yml`, `ingest.yml` and `source-probe.yml` call the relay as a failover when GSE cannot be reached;
  - records go to `demandcast.live_records` with `channel='pipeworx'`.
- **Risk before db/006 (conditional):**
  - `public_live` chose the newest version per slot without a channel filter, so a slot with no GSE record returned the relay row;
  - `demandcast_reader` may read `public_live`, and db/002 grants that role to Supabase `anon` and `authenticated`;
  - whether this is reachable from outside depends on the Supabase API exposing the `demandcast` schema. That setting is **not verified**, so this is a conditional API exposure, not a confirmed leak;
  - the app itself already dropped relay rows for anonymous visitors (`PUBLIC_CHANNELS`).
- **Fail-closed change:**
  - `public_live` is GSE-only, in db/001 (canonical) and db/006 (migration for existing databases);
  - db/006 adds `owner_live`, the previous projection, readable only by `demandcast_app` and revoked from PUBLIC, `demandcast_reader`, `anon` and `authenticated`;
  - the owner gate reads `owner_live`, and the public gate reads `public_live` plus the channel filter;
  - the public UI no longer names the relay as a fallback; the owner view still does.
- **Rollout (owner; migration first):**
  1. Review and apply db/006 in the SQL editor **before** any merge or deployment of the app change. Until then the database's `public_live` still returns relay rows to the reader/anon role, so the conditional exposure is **not closed**.
  2. Then merge and deploy the app code.
  Between steps 1 and 2 the old owner view loses its relay fallback rows (diagnostics only); the new code restores them through `owner_live`. If the hosting auto-deploys on merge, the owner applies db/006 before merging.
- **Still the owner's decision:**
  - whether relay collection continues;
  - whether `demandcast_app`, which both gates use, should be split into separate public and owner logins;
  - the Supabase exposed-schema setting.
