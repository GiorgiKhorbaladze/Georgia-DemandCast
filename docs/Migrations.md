# Database migrations: owner runbook

Migrations are applied **only by the owner**, in the Supabase SQL editor (or `psql` as the project
owner role). No workflow applies them. This page gives the order, the checks before and after, and
the rollback for each file that is on `main`.

## Check first (read-only)
- **Actions, Schema check (read-only), Run workflow**, or locally:
  `python -m src.migrate_check --dsn "$DEMANDCAST_PG_DSN"`.
- It reads only the catalog and `max()` times in a `READ ONLY` transaction and never prints the DSN.
- Exit codes: 0 all required migrations present; 2 some missing; 1 connection error.
- Output: one line per migration, plus the latest `live_records` receipt and the latest Day-Ahead and
  rolling issue times.

## Order and state as of 2027-01-02
The live sync log of 2027-01-02 11:27 UTC (run 53290922605) shows every Day-Ahead batch refused with
"refused by the database decision-time guard; apply db/008". So **008 is not applied**; rolling
batches are still issued. The state of the other files has not been read from the production
database; run the check.

| File | Needed by | Idempotent | What it changes | Rollback |
|---|---|---|---|---|
| 001-004 | everything | yes (`IF NOT EXISTS`, `CREATE OR REPLACE`) | schema, roles, views | not applicable (base) |
| 005 `collector_status` | #64 heartbeat (merged) | yes | adds `collector_runs` | `DROP TABLE demandcast.collector_runs;` (the collector then skips the heartbeat) |
| 007 `ecmwf_vintages` | collector #77, candidate #75 | yes | adds an append-only table, RLS, grants | only while empty: `DROP TABLE demandcast.ecmwf_vintages CASCADE;` |
| **008 `da_decision_1700`** | **Day-Ahead issuance now** | yes | replaces one function, `issue_forecast`, guard D-1 12:00 to D-1 17:00 (inclusive) | re-run the `issue_forecast` definition from `db/001_schema.sql` only (not the whole file) |
| 009 (in #76, not on main) | provenance | yes | adds a table, functions, a view | not yet on main |

There is no `006` on `main` (it belongs to #67).

## Applying 008 (priority: Day-Ahead is blocked)
1. Run the check; confirm 001-005 are applied and 008 is missing.
2. Open `db/008_da_decision_1700.sql` from `main` at a known commit and paste the whole file into the SQL
   editor. Wrap it as `BEGIN; ... COMMIT;` so an error leaves nothing changed.
3. Run the check again: 008 must read `applied`, exit 0.
4. Wait for the next PostgreSQL live sync: the log must no longer show "apply db/008", and
   `latest_day_ahead_issued_utc` must advance to a time at or before D-1 17:00 Tbilisi (13:00 UTC).
5. Timing after 008: the live sync is scheduled hourly (`17 * * * *`), but GitHub ran it only
   5 times between 2027-01-01 08:15 and 2027-01-02 11:27 UTC (observed gaps of 4-8 hours).
   A Day-Ahead batch is issued only by a run between 08:00 and 17:00 Tbilisi; a delayed or skipped
   schedule can miss the window for a day. This is a known limitation, not a guarantee of daily
   issuance.

## What this page does not cover
- Secrets, variables and `ECMWF_COLLECT_APPROVED` (see docs/Weather.md and #77).
- `006` (#67) and `009` (#76): apply only after their PRs pass QA and are merged.
