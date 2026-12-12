# GSE public data sources - findings

Status: **checked directly at the official source on 2026-12-06** (Tbilisi afternoon),
after the network for this repository's cloud environment was opened to the GSE, ESCO,
Geostat, GNERC, Matsne and Pipeworx hosts. The Pipeworx documentation was used only as a
pointer; every item below marked *verified* was read from a GSE server or the GSE web
application itself. Items marked *inference* or *open* are not facts.

No GSE data values are stored in Git. Downloaded samples stay in the private session
scratch area.

## 1. Primary sources

| Dataset | Official location | Format | Verified |
|---|---|---|---|
| Real-time system export, 3-minute | `https://admin.gse.com.ge/storage/uploads/fact/GSE_EXPORT_NEW_PERIOD_03M_DDMMYYYY_HHMM.XML` | XML, ISO-8859-1, DTD `GSE_V1.DTD` | yes |
| Real-time frequency, 1-minute | `.../fact/GSE_EXPORT_PERIOD_01M_*.XML` | XML | named by Pipeworx; not opened |
| Day-ahead consumption and supply forecast | `https://admin.gse.com.ge/storage/uploads/consumption_files/excel/FORECAST-YYYYMMDD.xls` | Excel 97 (BIFF8, OLE2) | yes |
| GSE web page that uses both | `www.gse.com.ge`, "Production and Consumption" (React app, `DemandTracking` module) | - | yes, by reading the app's JavaScript |
| Monthly balances | ESCO "Electricity Balance" pages; GNERC open-data workbooks (`data.gnerc.org/excel/`, named by Pipeworx) | HTML / XLSX | esco.ge reachable, content not yet reviewed; data.gnerc.org not checked |

The file name pattern `DDMMYYYY_HHMM` was taken from the GSE web application's own code,
not from Pipeworx (whose page gives only `GSE_EXPORT_NEW_PERIOD_03M_*.XML`).

## 2. Real-time 3-minute export (verified)

- One file per 3-minute slot; the newest file appeared about 3 minutes behind the Tbilisi
  clock at the time of checking.
- `Export Time` attribute (e.g. `06.12.2026 15:30:00`) equals the file name time in all
  480 files of 2026-12-05. File names use Tbilisi local time (UTC+4) - consistent with
  Pipeworx and with the GSE app, which builds names from the browser's local date.
- Blocks: hydro, thermal, wind, solar, total generation, tie lines (Azerbaijan, Armenia,
  Russia with Salkhino/Java/Nakaduli, Turkey), total consumption. Every value has
  `EL='P'` and `IN='MvAvr03m'`: active power, 3-minute moving average (inference from the
  codes; the file states no unit; MW is likely but **UNCONFIRMED**).
- Whether a slot's average covers the 3 minutes before or after its time stamp is **open**.
- **Retention: rolling ~30 days.** 2026-11-06 12:00 was available, 2026-11-05 12:00 was not.
  History cannot be downloaded later: it must be archived while it exists.
- `TOTAL CONSUMPTION` equals total generation plus the sum of all tie-line values
  (imports positive) to within numerical noise in the median slot of 2026-12-05 (largest
  deviation about 24). It is therefore a **derived balance figure**, not an independent
  metered demand (inference from the arithmetic).

### QUALITY flags

Observed in the 480 files of 2026-12-05 (6,240 values):

| Code | Count | Meaning |
|---|---|---|
| `ACT` | 2,554 | actual telemetry (Pipeworx; not in a GSE document) |
| `SUB` | 2,564 | substituted by the operator (Pipeworx) |
| `NRE` | 444 | not received (Pipeworx) |
| `BLS` | 480 | **undocumented** (always on one Russia tie line) |
| `INV` | 12 | **undocumented**, presumably invalid |
| `?-0015`, `?-001a` | 186 | **undocumented** |

For `TOTAL CONSUMPTION` alone that day: 329 `SUB`, 147 `NRE`, 4 `INV`, **0 `ACT`**. The value
still changed in 472 of 480 slots, so the flag most likely propagates the worst quality of
its inputs (inference). Any use of this series must keep the flag on every value.

## 3. Day-ahead forecast workbook (verified)

- One sheet `ინფორმაციის ფორმა (Eng)`; row 1 holds the target date as an Excel serial; rows:
  Total Consumption, Total Supply, Thermal, Hydro (Regulated, Seasonal), Wind, Export (-),
  Import (+); columns `Daily` and hours `1`-`24`. No solar row. No unit stated.
- `Daily` equals the sum of the 24 hourly values (in the owner workbooks the daily column
  is the sum / 1000).
- The layout (hours 1-24 plus a daily column) resembles the owner workbooks; whether they
  come from the same GSE process is **open**.
- **Publication time** (HTTP `Last-Modified`, sampled every 9 days): normally the day before
  the target day, 11:49-14:17 GMT (15:49-18:17 Tbilisi) in the samples; files up to 2026-05-11 were all written on 2026-05-14 (back-filled). Saturday, Sunday and Monday files
  are published on Friday, so Monday's forecast is 3 days ahead. One file (2026-10-29) was
  last modified on the target day at 06:33 GMT, i.e. revised or late.
- **Revisions overwrite the file**; no version history is kept. `Last-Modified` gives only
  the last write.
- **History**: the earliest file found is 2026-04-23 (written 2026-05-14). Samples on
  2026-05-29, 06-07 and 06-16 were missing. Files before 2026-04-23 were not found (2015-2026
  binary search plus spot checks). Tomorrow's file (2026-12-07) was already available.

## 4. Terms of use

- The GSE site footer reads "© GSE. All rights reserved." ("ყველა უფლება დაცულია"). No open
  licence, data-reuse policy or API terms were found in the site menu or translations.
- Pipeworx describes its service as keyless and free to start, but it is a third-party
  intermediary; it adds nothing that the official files do not provide, and is not used.
- Consequence: archiving for private analysis is technically possible; **publishing GSE
  values, or forecasts derived from them, needs GSE permission and an owner decision**.

## 5. Can GSE's day-ahead forecast serve as a reference benchmark?

Yes as a **comparison benchmark**, not as ground truth, and only under conditions:

| Condition | Why |
|---|---|
| Archive each file at first sight with download time, `Last-Modified`, ETag and SHA-256, and keep later versions | Files are overwritten; scoring must use the version available at our own issue time |
| Score on the same issue-time basis as our models (e.g. information available by 12:00 Tbilisi on D-1) | GSE issues around 16:00-18:30 Tbilisi on D-1 and on Fridays for three days; a later issue is an information advantage |
| Score against one agreed actual series | The owner hourly series and the 3-minute balance figure are not yet shown to be the same quantity or unit |
| Keep QUALITY flags of the 3-minute actuals; report hours with no `ACT` input separately | The consumption figure was never `ACT` on the day checked |
| Treat 2026-04-23 onward as the only overlap; there is none with the 2021-2025 owner series | No historical backtest of the GSE forecast is possible now |

**Pilot, 2026-12-05 (one Saturday, n = 24 hours; not evidence of general accuracy):** the
hourly mean of the 3-minute consumption values was higher than GSE's forecast in 22 of 24
hours. MAE 90 and bias -87 (forecast minus actual), WAPE 4.4 %, in the files' common unit
(UNCONFIRMED). Peak hour label 19 in both. The two possible slot-to-hour mappings changed
MAE by about 1. All 480 consumption values that day were `SUB`, `NRE` or `INV`.

## 6. Remaining blockers

1. Unit, interval convention and definition of both GSE series - need GSE documentation.
2. Relation between the owner workbooks and these public files - need GSE confirmation.
3. Reuse rights - need GSE permission.
4. A zero-cost archiver for the 3-minute files and forecasts (not built: it needs a
   scheduled runner and storage, which are owner decisions on cost and hosting).
