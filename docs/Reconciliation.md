# Provisional GSE hours and the owner's final workbooks (Issue #35)

Status: experimental. Nothing here is scheduled or applied to the production database by a
workflow. Unit and demand perimeter stay unresolved (docs/Source-Discovery.md). Hour convention:
GSE index 0 = 00:00-01:00, a label marks the interval start, Asia/Tbilisi (owner-confirmed).
The 2021-2025 workbook mapping rests on source structure plus that owner rule, with no direct
public-data cross-check. No `final_mappings` row is written while db/004 awaits authorization.

## Sources kept apart
- **Provisional**: means of the 20 grid slots of a complete hour from GSE's 3-minute files
  (channel `gse`), latest received version of each slot. GSE publishes no hourly file
  (docs/Source-Discovery.md, section 4), so hours are derived, for both groupings: `end`
  ((h-1):03..h:00) and `start` ((h-1):00..(h-1):57, the GSE website's own table). No gap is
  filled, no value rounded. `src/reconcile.py: provisional()`.
- **Final**: the owner's workbook, validated by `src/ingest.py`, imported by
  `python -m src.pgstore import --archive data/processed/demand.csv --dataset historical`
  (same file twice = no-op; a changed value = new version, old ones kept).

## Storage (db/004_provisional.sql, owner applies)
- `provisional_hourly`: insert-only; key includes the sha256 of the 20 slot values, so a
  revised GSE slot adds a row and an identical derivation is a no-op. `as_of` = latest receipt.
- `provisional_current`: latest derivation per hour and convention (readable by the app,
  as it is derived from GSE data the app already shows).
- Quality: every slot's GSE QUALITY code is kept (`quality` = counts per code, part of the
  digest, so a code-only revision is a new row). `qualified` = all 20 slots ACT: a provisional
  rule, because GSE does not document its codes; other hours are stored and flagged.
- Workbook hour labels (`src/hour_mapping.py`): label h = GSE index h-1, interval start,
  Asia/Tbilisi (1 = 00:00-01:00, 24 = 23:00-24:00); owner-confirmed rule. 2026 (J:AG) is also
  cross-checked against GSE public 3-minute data for December 2026; 2021-2025 (D:AA) rests on
  source structure and the owner rule only. Column C ("0") in 2021-2025 is a daily aggregate
  formula and is never mapped.
- `final_mappings`: empty by default. One row per grouping the owner approved, with the match
  rule, approver and date.
- `reconcile_candidates`: final and provisional side by side for both groupings, no decision.
- `canonical_hourly`: a final value only for a grouping with an approved mapping, otherwise the
  provisional value (`provisional` or `provisional_unqualified`). A later provisional row cannot
  displace an applied final. **No grant** of either view to the public app or the Actions
  writer: they contain the owner's private values.
- As-of evaluation keeps using receipt times on raw records (src/compare_live.py,
  src/research_da.py); stored forecasts and their inputs are never rewritten.

## Every 3-4 months (owner)
1. Put the new workbook in `data/raw/gse/` (never in Git); `python -m src.manifest --check`.
2. `python src/ingest.py`, then the `pgstore import` command above.
3. `python -m src.reconcile report 120` on the owner console: per convention, overlap hours,
   days, mean difference, MAE, RMSE, maximum and "exactly equal" counts, first on QUALIFIED
   provisional hours only (the primary alignment evidence), then separately on unqualified
   ones. "Qualified" (all 20 slots ACT) is a provisional rule. Near-exact equality on qualified
   hours is evidence for Q3; a systematic difference is evidence of a different perimeter
   (Q1); small samples are evidence of neither. Aggregates only: never paste into a public log.
4. Quarantine or threshold rules are not applied automatically: they need the owner's decision.

## Not done (owner decisions)
- Applying db/004 to Supabase and scheduling `reconcile.store` after each sync.
- Choosing the 3-minute grouping and perimeter rule (a `final_mappings` row) and the quality rule.
- Scheduled incremental collection into `provisional_hourly`, missing-hour monitoring and the
  remaining Issue #35 criteria: this PR does not complete the issue.
