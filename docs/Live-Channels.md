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
   In that window 500 of 14,575 slots (3.4 %) were not served at retrieval time: GSE answered
   404, its own `file-exists` said false, and Pipeworx answered "GSE published no 3-minute
   export". 447 of them fall on 2026-11-08 and 2026-11-09. This shows what the server held when
   we asked, not that GSE never produced or published those slots. They stay gaps
   (`source_gap` anomalies, meaning "not served at retrieval time"), never filled.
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
   at D-1. `forecast_timing` counts them in every run. A benchmark may only use the version
   current at the cutoff by OUR receipt time (`Store.selected("forecast", cutoff=...)`);
   Last-Modified stays an unconfirmed source stamp and is never used to decide availability.
   **Identity:** cell A1 of each file holds a date (Excel serial). In 6 of the 195 archived
   originals it differs from the date in the file name: the files for 2026-05-08, 05-09 and
   05-10 are byte-identical to the file for 05-07 and state 05-07; 05-11 also states 05-07;
   04-28 states 04-15; 10-09 is byte-identical to the 10-08 file and states 10-08. So some
   files are copies or carry a stale date. The collector now rejects such a file for the
   requested date (`identity_mismatch` anomaly, original kept, reported in `forecast_failed`).
   The six were stored by the earlier code and remain in the private store; they must be
   excluded from any benchmark until the owner decides how to treat them.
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
   only if each of its 20 expected grid slots is present (a count of 20 is not enough);
   off-grid slots are counted and left out; missing slots are listed, never filled; each hour
   carries its QUALITY counts and the number of QUALITY changes; `hourly.coverage` lists hours
   with no slot at all. Means are not rounded. The method stays for owner approval.
7. **Terms.** See the table. "All rights reserved" means no permission to republish GSE
   data; the project stays private and the probe artifact carries no values.

## Ingestion design

- **Two independent modules**: `src/live/gse.py` and `src/live/pipeworx.py`, normalised to
  one record shape. Network calls go through `src/live/http.py` (stdlib, never raises).
- **Source identity**: a reply is stored only under the key it states itself. GSE: the
  `Export Time` in the XML must equal the requested slot, and cell A1 of a forecast file the
  requested date. Pipeworx: the stated export time or date must equal the request. Otherwise
  the reply is not stored as data: `identity_mismatch` anomaly with the observed key, and the
  original bytes are kept for review.
- **Failure classes** (`collect.classify`): `not_found` (404/410: not served at retrieval
  time; `source_gap` inside the window, `expired_at_edge` near the edge), `unreachable` (no
  reply, 5xx, 429, other refusals), `malformed` (2xx that cannot be parsed:
  `malformed_payload` anomaly, original kept) and `identity_mismatch`. A parse error is never
  counted as a gap. Forecast failures other than 404 are listed in `forecast_failed`, not as
  missing.
- **Priority and fallback**: GSE first. Pipeworx is asked, labelled as fallback, for
  `unreachable`, `malformed` and `identity_mismatch`, and when GSE serves no recent slot at
  all; not for a 404, because Pipeworx relays the same files. Pipeworx is a relay of the
  same GSE source, so agreement between the two channels is a transport check, not an
  independent validation of the data. The selected view (`Store.selected`) labels every
  value with its channel.
- **Comparison**: each run compares one recent slot and tomorrow's forecast; the
  `crosscheck` mode compares a deterministic, evenly spread sample of stored slots and
  forecasts not compared before, within the call budget. Fields: slot, export time, every
  series value (tolerance 1e-3), QUALITY, element, interval, forecast hours and daily
  totals. Unit claims are recorded.
- **No silent overwrite, with chronology**: content dedupe and publication history are kept
  apart. `records` holds each distinct content once per (channel, kind, key); content holds
  data only (no fetch times), so a hash compares values. `events` holds one row each time the
  observed content differs from the content observed last: `first`, `changed` (a content not
  seen before: `revision` / `forecast_revision` anomaly) or `reverted` (a return to an earlier
  content, e.g. A -> B -> A: `reverted` / `forecast_reverted` anomaly). The current version is
  the last event, so after A -> B -> A it is A. Cross-channel differences are
  `channel_mismatch` anomalies; both versions stay stored and GSE stays selected.
- **Three time rules, kept independent**: first receipt of a content is
  `records.first_seen_utc`; the time we saw the content change is `events.received_utc`;
  the source's change time is `events.last_modified_utc` (HTTP Last-Modified, an UNCONFIRMED
  proxy). The version available at a cutoff is the last event with
  `received_utc <= cutoff`: `Store.selected(kind, cutoff="YYYY-MM-DDTHH:MM:SSZ")` returns it
  with its `available_utc`. Stores written before `events` existed are migrated with one
  event per stored revision; returns to earlier content before this change were not
  recorded and cannot be recovered.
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
- **Backup and recovery** (`python -m src.live.storage`): `backup` makes a new timestamped
  copy with the SQLite backup API and a JSON manifest (file SHA-256, size, verification) and
  never overwrites; `verify` runs `PRAGMA integrity_check`, re-hashes every original and
  every record content and checks that no event is orphaned; `restore` checks the manifest
  hash and the backup, copies to a NEW path only and verifies the copy. Drill on the private
  store, 2026-12-06: 83 MB copied in 0.5 s, 14,304 originals and 14,308 records verified,
  restore verified with identical counts, a second restore onto the same path refused.
  Where backups are kept is part of the storage decision.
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
  **Inert until the owner sets both repository variables `LIVE_DB` and `LIVE_RUNNER`**.
  With `LIVE_DB`, the step "Storage guard" runs before anything is written and fails the job
  unless `src.live.storage.guard` allows the path: a self-hosted runner (a GitHub-hosted one
  is discarded after the job and is always blocked), a path outside the job workspace,
  `RUNNER_TEMP`, the tool cache and system temp folders, and a folder holding the marker file
  `.demandcast-persistent-storage` that the owner creates by hand on storage they have
  confirmed as persistent. The guard cannot prove persistence; the marker records the owner's
  confirmation. The summary prints the guard's verdict, never "configured". An optional
  `LIVE_BACKUP_DIR` (same guard) gets a versioned, verified backup after each run. A manual
  run without `LIVE_DB` is a capped 3-hour dry run on a throw-away file, labelled as such.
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
      republication, not a version; a changed forecast adds a version with both times;
      A -> B -> A records a `reverted` event and A is current again.
- [ ] `Store.selected(kind, cutoff)` returns only versions received by the cutoff.
- [ ] A reply stating another slot or date is never stored under the requested key; 429 and
      parse errors are not gaps.
- [ ] `ingest.yml` blocks before any write without owner-confirmed persistent storage.
- [ ] Backup, verify and restore pass on the store before any activation.
- [ ] Gap recovery: a second run fills slots deferred by the cap; edge expiry is not a gap.
- [ ] Token never appears in logs, reports or the store; the channel stops on a non-free tier.
- [ ] Sidebar shows both channels, last successful update and lag.
- [ ] Unit, definition and hour convention still marked UNCONFIRMED everywhere.
- [ ] CENTRAL decision on data-use rights and storage before `LIVE_DB` is set.
- [ ] Independent QA verdict on the exact HEAD before any merge.

## Re-audit fixes (2026-12-11)
- **Acceptance gates** (`src/live/collect.py`): a probe or collect run passes only if GSE names a newest slot
  (or a labelled Pipeworx fallback is stored), that slot is actually stored (not only seen by the existence
  probe), it is at most 15 minutes behind the clock, and not every attempted slot download failed. A missing
  GSE vs Pipeworx comparison is reported as a warning only: Pipeworx downtime alone never fails a run whose
  GSE data validated. The GSE channel status is `ok` only when every fatal gate passed (`stale`, `degraded`
  or `down` otherwise, with the failed gates listed); `last_success_utc` moves only on a passing run; the
  exit code is 1 when a fatal gate fails.
- **Identity quarantine** (`src/live/store.py`): on first open, every stored record is re-checked against the
  key it states (`slot` / export Time; `date` / cell A1 serial). Mismatching records, and records that state
  no identity, are listed in `quarantine` and are never selected, compared or given a migration event.
  Nothing is deleted. New records stating another key are refused. The six forecast files reported earlier
  as mislabelled are therefore excluded from any benchmark once the private store is opened with this code
  (not verified here: the private store was not accessed).
- **Pipeworx budget** (`src/live/pipeworx.py`): every reply must carry remaining, limit and a known free tier,
  with 1 <= limit <= 200 and 0 <= remaining <= limit; anything missing, malformed or unknown stops the channel
  for the run. The token is sent only when the owner sets the repository variable
  `PIPEWORX_FREE_ACCOUNT_CONFIRMED=yes` after confirming the account is not metered; otherwise calls are
  anonymous (50/day per IP), which cannot be billed. The first call necessarily precedes header checks, so
  only that confirmation rules out a paid call on a metered account.
- **Parsers**: GSE exports and Pipeworx grids need at least one value, finite values and each series once;
  forecast rows (both channels) need a unique label, 24 finite hourly values and a finite daily total.
  Checked against real GSE files on 2026-12-11 (6 recent slots, 5 forecast files): all accepted.
- **Backup and restore** (`src/live/storage.py`): restore refuses a backup without its manifest or whose
  manifest names another file, size or SHA-256. `verify` also requires the supported tables and checks that
  every event agrees with its record on channel, kind and key, that no republication is orphaned, and that
  every payload hash a record, event or republication names is held in `raw_payloads`.
- **Status view** (`src/live/status_view.py`): a status file older than 30 minutes, without a time stamp, or
  whose newest slot is older than 15 minutes is shown as `stale`, never green. In the workflows `status.json`
  is written under `RUNNER_TEMP` and is discarded with the runner: it is not a dashboard input. A persistent,
  authorised status handoff needs the owner's storage decision before any deployment.

## Re-audit fix (2026-12-12)

- P2 freshness gate: `latest_slot_stored` and `lag_within_limit` are now judged on **one** candidate
  record: the GSE slot if its record is stored, else the newest stored Pipeworx fallback, whose lag is
  computed from its own slot key against the run clock. The lag must be finite and 0 <= lag <= 15 min.
  The accepted candidate (channel, key, lag) is written to `checks.accepted_candidate`.
  Tests: `AuditDecember12` (QA reproduction: unstored fresh GSE label + day-old fallback now fails).

## Re-audit fix (2026-12-12, final integration QA)

- P2 channel health: `gse_state` is judged on GSE's own record, separately from overall acceptance.
  When the accepted record is Pipeworx (failover), GSE is `degraded` if it named a latest slot whose
  payload is not stored, and `down` if none of its downloads succeeded; it is never `ok`. The reason
  `gse_latest_payload_not_stored` is listed with the failed gates. Tests: `AuditDecember12Health`.
- Overall acceptance and GSE health are separate (CENTRAL 2026-12-12): `acceptance.passed` depends on
  the fatal gates only (a validated fresh record from either channel; `accepted_channel` names it);
  GSE's own state and reasons are in the status file (`failed_gates`). A 404 on the **latest** slot
  GSE named now also gets a labelled Pipeworx fallback (older 404 slots stay `source_gap` evidence).
  End-to-end tests `FailoverEndToEnd`: missing, malformed and wrong-time latest payloads pass on
  Pipeworx with GSE `degraded`; a later healthy run returns GSE to `ok` with a new last success.

## Dashboard delivery (QA 2026-12-12, P2)
`src/live/dashboard_feed.py` is the only path from the live store to the dashboard. It opens
`DEMANDCAST_LIVE_DB` (default `data/live/live.sqlite`, git-ignored) with SQLite's read-only URI mode,
so the dashboard never creates, migrates or writes a store: no storage is activated by viewing.
Records come from `Store.selected("actual")` (GSE first, Pipeworx failover, quarantine excluded) and
are aggregated by `hourly.aggregate` (convention "end", UNCONFIRMED); missing slots are never filled.
`app.py` calls it after the viewer gate; the Actual Demand page shows the last 48 hours with
latest slot (Tbilisi), receipt time (UTC), lag, channel and per-hour slot counts.
States: missing, unreadable, empty, stale (lag > 15 min), degraded (closed hour incomplete or
failover channel), ok. Runner-to-app delivery of the file (e.g. a private store) is not built and
needs CENTRAL approval; until then the dashboard shows "missing". Tests: `tests/test_live_dashboard.py`
(store written by the ingestion code, read-only check, every state, gate on direct links).

## Delivery to the hosted dashboard
The Actions runner and Streamlit Cloud are separate machines. The runner's SQLite store reaches the
hosted app only through PostgreSQL: `pg-sync.yml` (PR #16) appends the records, and the app reads
`demandcast.public_live` with the read-only `[postgres] dsn_readonly` login (`dashboard_feed.load_postgres`).
The view shows only datasets the owner published with a recorded approval; until then the Actual page
shows the inactive state. Without `[postgres]` the app falls back to a local SQLite file (trusted machine only).

## Fast GSE actual sync (Issue #54)

`.github/workflows/gse-fast.yml` runs `src/live/fastsync.py` at :04, :19, :34 and :49 UTC, staggered off pg-sync's :17.
- **What it does:** it fetches only GSE 3-minute actual slots, from the newest stored slot minus 4 slots (12 min) to GSE's newest slot.
- **Window cap:** at most 40 slots (2 h). A larger gap is reported as `recovery_needed`. Run pg-sync manually with `days >= 1` to fill it; the full path is unchanged.
- **Append:** writes go through the existing idempotent `src.pgstore sync-live`. Repeats are no-ops on (channel, kind, key, content_sha256), and lineage (URL, payload hash, Last-Modified) is kept.
- **Excluded:** no forecast files, Pipeworx, weather, or model training or issuance.
- **Normal run:** about 2 existence probes plus 8-10 slot files, a few seconds of fetching. This is measured on the fake GSE in `tests/test_fastsync.py`; runner setup dominates the job time.
- **Freshness** (`fastsync.freshness`, shown on the overview):
  - `ok`: the newest stored slot is at most 15 min behind the clock;
  - `stale`: it is further behind;
  - `overdue`: in addition, there has been no receipt for 35 min, i.e. scheduled runs were missed.

**Limitation:** GitHub cron is best-effort. Scheduled starts can be delayed or dropped, so zero delay cannot be guaranteed without a separate scheduler or service. The routine lag is bounded by the 15-minute schedule only while GitHub honours it. Otherwise the app shows `stale` or `overdue` instead of presenting old facts as current.
