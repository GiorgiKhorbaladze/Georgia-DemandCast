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
| Day-ahead forecast | `https://admin.gse.com.ge/storage/consumption_files/excel/FORECAST-YYYYMMDD.xls` | `POST .../gse_demand_forecast` (`{"date":"YYYY-MM-DD"}`) |
| Upstream | itself | relays the GSE files above (its responses name the GSE URL) |
| Unit | not stated in the XML or XLS files | asserts "MW (3-minute moving average)" and "MWh per hour": a claim, recorded, not adopted |
| Terms | site footer: "© GSE. All rights reserved." No reuse licence found | Terms of service: no reselling or redistributing access; provided as is. Repository `pipeworx-io/mcp-georgia-energy` is MIT but holds only a gateway relay |
| Free use | public files, no key | anonymous: 50 calls per UTC day per IP (headers `x-ratelimit-*`); a free account with key: 200 per day (not used); paid credits beyond (never enabled) |

## Observations for the seven checks

1. **3-minute actuals.** File names are Tbilisi local time (UTC+4). `TOTAL CONSUMPTION`
   is one block among generation and tie-line blocks; it looks like a derived balance
   (generation plus net flows), an inference, not a definition.
2. **History.** Rolling retention of about 30 days: on 2026-12-06 the earliest 12:00 slot
   was 2026-11-06. Older 3-minute data is not served by either channel; it must be
   archived as it arrives.
3. **Day-ahead forecast.** One Excel 97 sheet per target date: rows Total Consumption,
   Total Supply, Thermal, Hydro, Regulated, Seasonal, Wind, Export, Import; columns Daily
   and hours 1-24 (Daily equals the sum of hours). Published on D-1 around midday GMT;
   files for Saturday to Monday appear on Friday. Revisions overwrite the file in place,
   so the store keeps every distinct version. First file found: 2026-04-23 (2026-04-22
   absent); later dates have gaps (e.g. 2026-06-23). The probe finds the start by a weekly
   scan refined day by day, because a binary search stops inside a gap.
4. **QUALITY.** Codes seen: ACT, SUB, NRE, BLS, INV and `?-...` codes. On 2026-12-05 no
   TOTAL CONSUMPTION slot was ACT. Meanings are not published; codes are carried through
   unchanged and counted per hour (`act_share`).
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
- **Priority and fallback**: GSE first. Slots GSE cannot serve, or the latest slot when GSE
  is down, are fetched from Pipeworx within a call budget that keeps a reserve of 5
  anonymous calls. The selected view (`Store.selected`) labels every value with its channel.
- **Comparison**: one recent slot and tomorrow's forecast are fetched from both channels and
  compared on slot, export time, every series value (tolerance 1e-3), QUALITY, element,
  interval, forecast hours and daily totals. Unit claims are recorded.
- **No silent overwrite**: records are append-only, unique on
  (channel, kind, key, content hash). A repeat is a `duplicate` (seen count and time
  updated); a changed payload is a new `revision` and an anomaly. Cross-channel differences
  are `channel_mismatch` anomalies; both versions stay stored and GSE stays selected.
- **Provenance**: source URL, HTTP status, ETag, Last-Modified (UTC), payload SHA-256,
  first and last seen, and a fetch log of every attempt.
- **Status for the UI**: `data/live/status.json` (status, last successful update, latest
  slot, lag, Pipeworx budget), shown in the dashboard sidebar.

Run locally: `python -m src.live.collect probe` (two hours) or
`python -m src.live.collect collect --days 31 --forecast-days 240` (maximum available).
The store lives in `data/live/` and is ignored by Git.

## GitHub Actions

`.github/workflows/source-probe.yml` runs the probe on the hosted runner (manual trigger,
and pushes to this branch touching `src/live/`). Results appear as annotations and a job
summary; the artifact (7 days) holds `probe.json` and `status.json` only.

Limits to note:
- Hosted runners share egress IPs, so the anonymous Pipeworx quota may already be partly
  used by others: the remaining count is read from response headers before each call.
- A scheduled workflow runs only from the default branch, and a runner's disk is discarded
  after each job. Keeping a 3-minute archive needs a decision by the owner: (a) artifacts or
  cache (free within GitHub Free quotas: 2,000 minutes per month for private repositories;
  every 3-minute history run adds up), (b) a private storage location, or (c) running
  `collect` on an owner-controlled machine. No option is enabled here.

## Acceptance criteria

- [ ] Probe workflow green on the hosted runner, with GSE reachable and the latest slot lag
      under 15 minutes.
- [ ] Pipeworx reachable from the runner, or its unavailability shown as `down` without
      failing the job while GSE works.
- [ ] Cross-check of one slot and one forecast: zero differences, or each difference stored
      as an anomaly.
- [ ] Re-running the probe adds no duplicate records.
- [ ] Sidebar shows both channels, last successful update and lag; "missing" message
      without a status file.
- [ ] Unit, definition and hour convention still marked UNCONFIRMED everywhere.
- [ ] Owner decision recorded on persistence (a/b/c) and on any schedule.
- [ ] Independent QA verdict on the exact HEAD before any merge.
