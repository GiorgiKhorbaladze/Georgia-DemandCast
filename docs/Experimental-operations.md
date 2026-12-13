# Experimental issues
Apply db/003_ops.sql once after the original Supabase migrations. Grant the site only demandcast_app. Keep the writer DSN in GitHub Actions only. The public site reads latest issued batches, stored city forecasts and matched day-ahead errors from Postgres. Historical hourly observations remain pinned to the owner-approved archive on GitHub. Live GSE snapshots remain independent of the database.

The hourly job attempts a rolling batch, daily 7-day and 30-day batches, and a monthly 12-month batch. Day-ahead runs only from 08:00 until noon in Tbilisi, once for tomorrow. Missed windows are never backdated. The current hour/month is a nowcast. The archive date and digest in model_version describe the actual training vintage. input_cutoff is the grid boundary. The same-weekday profiles and calendar regression are experimental and distinct from the historical tournament. The inputs are fixed until a new hourly archive is approved. Open-Meteo temperature and humidity are displayed separately, with no effect on these models.

The comparison uses the last distinct GSE version stored by first issuance and 20 end-labelled three-minute records. Geographic equivalence and hour boundaries are provisional. No retrospective pairing where timestamps are missing. The deduplicated archive cannot identify an exact A-B-A republication. Late actual revisions may change scores.

Rollback by reverting the release and retaining recorded batches. Remove the site read-only configuration to disconnect. No destructive migrations.
