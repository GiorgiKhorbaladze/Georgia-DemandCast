# Live channels: GSE (A, primary) and Pipeworx (B, reserve)

Status: experimental, branch `claude/gse-ingestion`. Nothing here confirms the unit,
the demand definition or the hour convention (see docs/Source-Discovery.md). Observations
below were made from the development container and the GitHub-hosted runner on
2026-12-06; each is a dated observation, not a provider guarantee.

## Sources

| | Channel A - GSE (official) | Channel B - Pipeworx (third party) |
|---|---|---|
| 3-minute actuals | `https://admin.gse.com.ge/storage/uploads/fact/GSE_EXPORT_NEW_PERIOD_03M_DDMMYYYY_HHMM.XML` | `POST https://gateway.pipeworx.io/v1/tools/gse_grid_at` (`{"timestamp":"YYYY-MM-DD HH:MM"}`, Tbilisi time), `gse_grid_now` |
| Existence check | `https://admin.gse.com.ge/api/file-exists?path=uploads/fact/<name>` returns `{"exists": bool}` | - |
| Day-ahead forecast | `https://admin.gse.com.ge/storage/uploads/consumption_files/excel/FORECAST-YYYYMMDD.xls` | `POST .../gse_demand_forecast` (`{"date":"YYYY-MM-DD"}`) |
| Upstream | itself | relays the GSE files above (its responses name the GSE URL) |
| Unit | not stated in the XML or XLS files | asserts "MW (3-minute moving average)" and "MWh per hour": a claim, recorded, not adopted |
| Terms | site footer: "© GSE. All rights reserved." No reuse licence found | Terms of service: no reselling or redistributing access; provided as is. Repository `pipeworx-io/mcp-georgia-energy` is MIT but holds only a gateway relay |
| Free use | public files, no key | see "Pipeworx tiers and key" below |

## Observations for the seven checks

1. **3-minute actuals.** File names are Tbilisi local time (UTC+4). `TOTAL CONSUMPTION`
   is one block among generation and tie-line blocks. Empirical check over the 30-day
   backfill (14,075 slots): in slots coded SUB, TOTAL CONSUMPTION equals TOTAL GENERATION
   plus the sum of all tie-line values within 0.01 in 99.6 % of cases; in NRE and INV slots
   the balance does not close (median residual about 5 source units). So the series behaves
   like a computed balance (generation plus net interchange, imports positive), not a metered
   demand. This is evidence, not a definition: whether it includes losses, own use or any
   region is still UNCONFIRMED. The Armenia and Russia total lines are zero in every slot;
   the Russia flow is carried by its sub-lines.
2. **History.** Rolling retention of about 30 days, measured by the hour, not by whole
   days: on 2026-12-06 around 12:15 UTC the earliest slot served was 2026-11-06 07:30.
   Older 3-minute data is not served by either channel; it must be archived as it arrives.
   In that window 500 of 14,575 slots (3.4 %) were never published: GSE's own `file-exists`
   says false, and Pipeworx answers "GSE published no 3-minute export". 447 of them fall on
   2026-11-08 and 2026-11-09. They stay gaps (`source_gap` anomalies), never filled.
3. **Day-ahead forecast.** One Excel 97 sheet per target date: rows Total Consumption,
   Total Supply, Thermal, Hydro, Regulated, Seasonal, Wind, Export, Import; columns Daily
   and hours 1-24 (Daily equals the sum of hours). Published on D-1 around midday GMT;
   files for Saturday to Monday appear on Friday. Revisions overwrite the file in place.
   First file found: 2026-04-23 (2026-04-22 absent); 195 of 229 target dates up to
   2026-12-07 exist, with a block missing from 2026-05-22 to 2026-06-23. The start is found
   by a weekly scan refined day by day, because a binary search stops inside a gap. Lead:
   Monday files appear three days before, Sunday files two, other days one (Last-Modified).
   **Look-ahead risk:** 30 of the 195 files were last modified after their target day had
   begun (clustered at the start of the archive), so they may not be the version available
   at D-1. `forecast_timing` counts them in every run; a benchmark may only use versions with
   a Last-Modified, or better our own receipt time, before the forecast cutoff.
4. **QUALITY.** Codes seen: ACT, SUB, NRE, BLS, INV and `?-...` codes. Meanings are not
   published. Over the 30-day backfill, TOTAL CONSUMPTION is SUB in 54 %, NRE in 44 %, INV
   in 1.5 % of slots and never ACT (no day with any ACT); NRE once lasted 3.6 days without a
   break (2026-11-21 to 11-23 entirely). Its code follows the codes of the other blocks:
   INV if any block is INV, else NRE if any is NRE, else SUB, in 14,074 of 14,075 slots. It is
   never ACT because some components (Armenia line, solar, mostly thermal) are always SUB.
   So SUB on TOTAL CONSUMPTION does not by itself mean the value was substituted; NRE and INV
   coincide with the balance not closing. These are inferences. No code is excluded or ranked: codes travel with every value, every hourly
   aggregate carries its code counts, and `python -m src.live.quality_report` describes
   the distribution (by block, day, hour of day, runs, co-occurrence) in `data/live/`.
5. **Time and delay.** The newest file trails the clock by about 3-5 minutes;
   Last-Modified minus the label was 77-198 s, which suggests the label is the END of the
   3-minute window (inference).
6. **Hourly aggregation.** GSE publishes no hourly method. Two conventions are computed
   side by side, both UNCONFIRMED: `end` (hour ending h = slots (h-1):03 ... h:00) and
   `start` (the GSE website's own chart: slots (h-1):00 ... (h-1):57). An hour is complete
   with 20 slots; gaps are flagged, never filled; means are not rounded.
7. **Terms.** See the table. "All rights reserved" means no permission to republish GSE
   data; the project stays private and the probe artifact carries no values.

## Ingestion design

- **Two independent modules**: `src/live/gse.py` and `src/live/pipeworx.py`, normalised to
  one record shape. Network calls go through `src/live/http.py` (stdlib, never raises).
- **Priority and fallback**: GSE first. Pipeworx is used where GSE cannot be reached
  (network error or HTTP 5xx) and when GSE serves no recent slot at all. A GSE 404 inside
  the window is a gap at the source (`source_gap` anomaly): Pipeworx relays the same files,
  so the call is not spent. The selected view (`Store.selected`) labels every value with
  its channel.
- **Comparison**: each run compares one recent slot and tomorrow's forecast; the
  `crosscheck` mode compares a deterministic, evenly spread sample of stored slots and
  forecasts not compared before, within the call budget. Fields: slot, export time, every
  series value (tolerance 1e-3), QUALITY, element, interval, forecast hours and daily
  totals. Unit claims are recorded.
- **No silent overwrite**: records are append-only, unique on
  (channel, kind, key, content hash). Content holds data only (no fetch times), so a hash
  compares values. A repeat is a `duplicate`; a changed payload is a new revision
  (`revision` anomaly for actuals; `forecast_revision` for forecasts, where new versions
  are expected). Cross-channel differences are `channel_mismatch` anomalies; both
  versions stay stored and GSE stays selected.
- **Forecast versions**: every distinct version is kept with two separate times: the
  source's `Last-Modified` (GSE file time, the closest available proxy for publication;
  not an official stamp) and `received_utc` (when this system first got it). The same
  values re-uploaded later are logged in `republications`, not as a new version.
  `Store.versions("forecast", date)` lists them. Each run fetches today-7 to today+3.
- **Originals and provenance**: every payload body (XML, XLS, Pipeworx JSON) is kept once,
  gzip-compressed, keyed by SHA-256 (`raw_payloads`). Records carry source URL, HTTP status,
  ETag, Last-Modified, payload hash, first and last seen; every attempt is in `fetch_log`.
- **Gap recovery**: `collect` lists every slot from the retention edge (found to the slot)
  to the newest one, fetches those not stored, oldest first (they expire first), up to
  `--max-fetch`; the rest is reported as deferred and taken next run. A 404 within one
  hour of the edge is expiry during the run, not a gap. Commits every 200 records.
- **Status for the UI**: `data/live/status.json` (status, last successful update, latest
  slot, lag, Pipeworx budget), shown in the dashboard sidebar.

Commands: `python -m src.live.collect probe` (two hours, plus the forecast history scan);
`python -m src.live.collect collect --days 31 --forecast-history` (everything GSE still
serves); `python -m src.live.collect crosscheck --sample-actual 30 --sample-forecast 5
--pipeworx-calls 40`. The store lives in `data/live/` and is ignored by Git.

## Pipeworx tiers and key

From [pipeworx.io/docs/concepts/byo-keys](https://www.pipeworx.io/docs/concepts/byo-keys)
and [rate limits](https://www.pipeworx.io/docs/guides/rate-limits), read 2026-12-06:
anonymous 50 calls per UTC day per IP; free account 200 per day with
`Authorization: Bearer <token>` (GitHub sign-up); paid is metered. The
[pricing page](https://www.pipeworx.io/pricing) adds that a free account can buy credits to
continue past the daily cap (auto-refill off by default; a daily spend ceiling applies).

Mechanism (the owner registered and stored the key on 2026-12-06):
1. Repository secret **`PEPEWORK_KEY`** (name as created by the owner). Workflows map it to
   the environment variable the code reads: `env: PIPEWORX_TOKEN: ${{ secrets.PEPEWORK_KEY }}`.
   GitHub masks it in logs. Locally: set `PIPEWORX_TOKEN` in the shell, never in a file.
   Without it the channel runs anonymously.
2. Header form: sent as `Authorization: Bearer` first; if the gateway does not accept it
   (401/403, or tier `anonymous` in the reply), the next call uses `X-API-Key`; if neither
   is accepted, the run continues anonymously. The probe annotation "Pipeworx budget" shows
   `token_configured`, `auth_mode`, `auth_accepted`, `tier` and the daily `limit`.
3. In code (`src/live/pipeworx.py`): the token is sent only to `gateway.pipeworx.io`,
   redacted from any error text, never stored or reported. The run stops calling when the
   remaining allowance reaches 5, when a reply carries no rate-limit headers (paid tiers get
   none) or when the tier is not a known free tier. The gateway labels the owner's account
   tier `oauth` (limit 200, observed 2026-12-06): accepted only with rate-limit headers and
   a limit of at most 200.
4. Do not add credits or a payment method to the Pipeworx account: then nothing can be
   charged even if a limit were misread.
5. Rotation: create a new key, replace the secret value, revoke the old key.

Shared egress IPs on GitHub-hosted runners can make the anonymous quota unpredictable; the
token removes that dependency.

## GitHub Actions

- `source-probe.yml`: manual and on pushes to this branch touching `src/live/`. Annotations,
  job summary and a 7-day metadata artifact (`probe.json`, `status.json`; no values). Its
  `crosscheck` job (manual, or a head commit message containing `[crosscheck]`) collects two
  days of slots and 30 days of forecasts and compares 40 slots and 10 forecasts on both
  channels with the authenticated quota (at most 58 calls).
- `ingest.yml`: batch ingestion with gap recovery, every 3 hours at :07 UTC, plus manual runs.
  **Inert until the owner sets the repository variable `LIVE_DB`**: the scheduled job is
  skipped, and a manual run without it is a capped 3-hour dry run that archives nothing.
  Schedules run only from the default branch. No artifact or cache is used as an archive.

Minutes (GitHub Free, private repository: 2,000 per month; each job rounded up to a whole
minute; measured on 2026-12-06: probe 56-111 s, test job 27 s):

| Load | Runs per month | Minutes per month |
|---|---|---|
| `ingest.yml` every 3 hours (≈ 1 min each) | 240 | ≈ 240 |
| same, hourly | 720 | ≈ 720 |
| CI on push and pull_request (≈ 1 min each, about 2 per push) | e.g. 100 pushes | ≈ 200 |
| `source-probe.yml` on pushes touching `src/live/` | e.g. 30 | ≈ 45 |
| **Total, 3-hour schedule** | | **≈ 500 (25 %)** |

Georgia-WindCast is a public repository: standard GitHub-hosted runners are free there and
do not draw on this allowance (GitHub billing documentation). If WindCast becomes private,
its minutes add to the same 2,000. A self-hosted runner (see docs/Storage-Options.md) uses
no hosted minutes at all. A first backfill of 30 days takes about 25 minutes and should
run once on the storage host, not on a hosted runner.

## Acceptance criteria

- [ ] Probe workflow green on the hosted runner, with GSE reachable and the latest slot lag
      under 15 minutes.
- [ ] Pipeworx reachable from the runner, or its unavailability shown as `down` without
      failing the job while GSE works.
- [ ] Cross-check sample: zero differences, or each difference stored as an anomaly.
- [ ] Re-running adds no duplicate records; a forecast re-upload with equal values adds a
      republication, not a version; a changed forecast adds a version with both times.
- [ ] Gap recovery: a second run fills slots deferred by the cap; edge expiry is not a gap.
- [ ] Token never appears in logs, reports or the store; the channel stops on a non-free tier.
- [ ] Sidebar shows both channels, last successful update and lag.
- [ ] Unit, definition and hour convention still marked UNCONFIRMED everywhere.
- [ ] CENTRAL decision on data-use rights and storage before `LIVE_DB` is set.
- [ ] Independent QA verdict on the exact HEAD before any merge.
