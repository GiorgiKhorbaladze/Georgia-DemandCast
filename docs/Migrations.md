# Database migrations: owner runbook

Migrations are applied **only by the owner**, in the Supabase SQL editor (or `psql` as the project
owner role). No workflow applies them. This page gives the order, the checks before and after, and
the rollback for each file that is on `main`.

## Check first (read-only)
- **Actions, Schema check (read-only), Run workflow**, or locally:
  `python -m src.migrate_check --dsn "$DEMANDCAST_PG_DSN"`.
- It reads only the catalog and `max()` times in a `READ ONLY` transaction and never prints the DSN.
- **Exit codes:**
  - 0: schema complete and operations data readable;
  - 2: a required migration missing, or `issue_forecast` altered;
  - 3: schema complete but an operations query unavailable (not a pass for operational validation);
  - 1: connection error.
- **Detection:**
  - 001-007 are detected by an object each file creates. This is indicative only: it does not prove every statement ran.
  - 008 is verified functionally: the stored body of `demandcast.issue_forecast(jsonb)` (exact signature) must equal the body in `db/008` of the checked-out commit. The db/001 body is reported as the old guard; any other body as ALTERED.
  - Run the check from the commit whose db/008 you apply.
- Each query runs in its own savepoint inside one `READ ONLY` transaction, so a failed query (missing table, no privilege) does not end the read-only mode.
- Output: one line per migration, plus the latest `live_records` receipt and the latest Day-Ahead and
  rolling issue times.

## Order and state as of 2027-01-02
The live sync log of 2027-01-02 11:27 UTC (15:27 Tbilisi, run 53290922605) shows each Day-Ahead
batch refused with "refused by the database decision-time guard; apply db/008". That run was after
12:00 Tbilisi. The old db/001 guard accepts a Day-Ahead batch issued by D-1 12:00, so this is
consistent with **008 not being applied**. It does not show that every Day-Ahead issue fails: a run
between 08:00 and 12:00 would still pass the old guard. Rolling batches are still issued. The state of the other files has not been read from the production
database; run the check.

| File | Needed by | Idempotent | What it changes | Rollback |
|---|---|---|---|---|
| 001-004 | everything | yes (`IF NOT EXISTS`, `CREATE OR REPLACE`) | schema, roles, views | not applicable (base) |
| 005 `collector_status` | #64 heartbeat (merged) | yes | adds `collector_runs` | `DROP TABLE demandcast.collector_runs;` (the collector then skips the heartbeat) |
| 007 `ecmwf_vintages` | collector #77, candidate #75 | yes | adds an append-only table, RLS, grants | only while empty: `DROP TABLE demandcast.ecmwf_vintages CASCADE;` |
| **008 `da_decision_1700`** | **Day-Ahead issuance now** | yes | replaces `issue_forecast(jsonb)`: guard D-1 12:00 becomes D-1 17:00 (inclusive); also recreates `storage_report` (definition identical to db/001) and re-asserts the grants on `issue_forecast` (REVOKE from PUBLIC, EXECUTE to `demandcast_ingest`) | re-run only the `issue_forecast` definition and its grants from `db/001_schema.sql` (not the whole file) |
| 009 (in #76, not on main) | provenance | yes | adds a table, functions, a view | not yet on main |

There is no `006` on `main` (it belongs to #67).

## Applying 008 (priority: Day-Ahead is blocked)
1. Run the check; confirm 001-005 are applied and 008 is missing.
2. Open `db/008_da_decision_1700.sql` from `main` at a known commit and paste the whole file into the SQL
   editor. Wrap it as `BEGIN; ... COMMIT;` so an error leaves nothing changed.
3. Run the check again: 008 must read `applied (issue_forecast body = db/008)`, exit 0.
4. **Restoration is not shown by green CI or by the check.** It is shown only by an actual issue:
   - a complete, immutable Day-Ahead batch (24 values) for tomorrow;
   - issued after 12:00 and at or before 17:00:00 Tbilisi (13:00 UTC);
   - visible as `latest_day_ahead_issued_utc` in the check and in `demandcast.issued`;
   - with no "apply db/008" warning in that run's log.
5. Timing after 008: the live sync is scheduled hourly (`17 * * * *`), but GitHub ran it only
   5 times between 2027-01-01 08:15 and 2027-01-02 11:27 UTC (observed gaps of 4-8 hours).
   A Day-Ahead batch is issued only by a run between 08:00 and 17:00 Tbilisi; a delayed or skipped
   schedule can miss the window for a day. This is a known limitation, not a guarantee of daily
   issuance.

## What this page does not cover
- Secrets, variables and `ECMWF_COLLECT_APPROVED` (see docs/Weather.md and #77).
- `006` (#67) and `009` (#76): apply only after their PRs pass QA and are merged.
