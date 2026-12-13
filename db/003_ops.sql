CREATE TABLE IF NOT EXISTS demandcast.weather_snapshots(
 received_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
 digest text PRIMARY KEY CHECK(digest ~ '^[0-9a-f]{64}$'),
 payload jsonb NOT NULL);
ALTER TABLE demandcast.weather_snapshots ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON demandcast.weather_snapshots FROM public;
GRANT INSERT(digest,payload) ON demandcast.weather_snapshots TO demandcast_ingest;
GRANT SELECT ON demandcast.weather_snapshots TO demandcast_ingest,demandcast_app;
CREATE POLICY weather_read ON demandcast.weather_snapshots FOR SELECT TO demandcast_ingest,demandcast_app USING(true);
CREATE POLICY weather_write ON demandcast.weather_snapshots FOR INSERT TO demandcast_ingest WITH CHECK(true);
CREATE OR REPLACE VIEW demandcast.issued AS
 SELECT b.run_id,b.model,b.horizon,b.issued_at,b.model_version,b.input_cutoff,v.target,v.timing,v.value,b.weather_vintage,v.position
 FROM demandcast.forecast_batches b JOIN demandcast.forecast_values v USING(run_id);
CREATE OR REPLACE VIEW demandcast.scoring_live AS
 SELECT kind,key,content,channel,received_utc,source_last_modified_utc
 FROM demandcast.live_records WHERE channel='gse';
REVOKE ALL ON demandcast.issued,demandcast.scoring_live FROM public;
GRANT SELECT ON demandcast.issued,demandcast.scoring_live TO demandcast_app,demandcast_ingest;
