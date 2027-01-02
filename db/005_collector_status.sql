-- Issue #63 / PR #64: collector heartbeat, separate from the receipt time of stored slots.
-- Apply after 001-003 (owner step; not applied by any workflow). Insert-only status rows; no
-- source data. Until applied, the collector skips the heartbeat and the dashboard says so.
CREATE TABLE IF NOT EXISTS demandcast.collector_runs(
 id bigserial PRIMARY KEY,
 collector text NOT NULL,
 finished_utc timestamptz NOT NULL,
 ok boolean NOT NULL,
 latest_slot text,
 checkpoint_after text,
 appended integer,
 error text
);
CREATE INDEX IF NOT EXISTS collector_runs_recent ON demandcast.collector_runs(collector, finished_utc DESC);
REVOKE ALL ON demandcast.collector_runs FROM public;
GRANT INSERT ON demandcast.collector_runs TO demandcast_ingest;
GRANT USAGE ON SEQUENCE demandcast.collector_runs_id_seq TO demandcast_ingest;
GRANT SELECT ON demandcast.collector_runs TO demandcast_ingest,demandcast_app;
