-- ECMWF IFS forecast vintages (Issue #55; owner decision 2026-12-31). Dedicated, append-only:
-- demandcast.weather_snapshots and its readers are not touched. Owner step: apply in the SQL
-- editor after 001-003 (roles from 001/002); no workflow applies it. Additive and idempotent.
-- One row per distinct snapshot payload. Three times stay separate and are never substituted:
--   issued_utc    model run initialisation, from Open-Meteo model metadata (issued_uncertain if
--                 the run changed during the request);
--   received_utc  when the collector received the payload (NOT the database insert time);
--   valid times   the hourly grid in the payload (valid_tz local), first/last also in UTC.
-- digest = sha256 of the canonical payload WITHOUT per-response fields (generationtime_ms): the
-- stable vintage key. The same forecast received again is a no-op (the first receipt is kept); a
-- revised forecast for the same run is a new row. payload_sha256 = hash of the payload as received.
SET search_path = demandcast, public;

CREATE TABLE IF NOT EXISTS ecmwf_vintages (
  digest            text PRIMARY KEY CHECK (digest ~ '^[0-9a-f]{64}$'),
  model             text NOT NULL,
  issued_utc        timestamptz NOT NULL,
  issued_uncertain  boolean NOT NULL,
  received_utc      timestamptz NOT NULL,
  valid_tz          text NOT NULL,
  valid_first_utc   timestamptz NOT NULL,
  valid_last_utc    timestamptz NOT NULL,
  cities            text[] NOT NULL,
  variables         text[] NOT NULL,
  units             jsonb NOT NULL,
  null_values       integer NOT NULL CHECK (null_values >= 0),
  source_url        text NOT NULL,
  attribution       text NOT NULL,
  payload_sha256    text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
  payload           jsonb NOT NULL,
  stored_utc        timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK (issued_utc <= received_utc),
  CHECK (valid_first_utc <= valid_last_utc)
);
CREATE INDEX IF NOT EXISTS ecmwf_vintages_receipt ON ecmwf_vintages (model, received_utc);
CREATE INDEX IF NOT EXISTS ecmwf_vintages_run ON ecmwf_vintages (model, issued_utc);

-- append-only, also for the table owner
CREATE OR REPLACE FUNCTION ecmwf_vintages_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'ecmwf_vintages is append-only'; END $$;
DROP TRIGGER IF EXISTS ecmwf_vintages_no_change ON ecmwf_vintages;
CREATE TRIGGER ecmwf_vintages_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON ecmwf_vintages
  FOR EACH STATEMENT EXECUTE FUNCTION ecmwf_vintages_append_only();

ALTER TABLE ecmwf_vintages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ecmwf_vintages FROM PUBLIC, demandcast_reader;
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON demandcast.ecmwf_vintages FROM anon; END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON demandcast.ecmwf_vintages FROM authenticated; END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_app') THEN
    GRANT SELECT ON demandcast.ecmwf_vintages TO demandcast_app;
    DROP POLICY IF EXISTS ecmwf_read_app ON demandcast.ecmwf_vintages;
    CREATE POLICY ecmwf_read_app ON demandcast.ecmwf_vintages FOR SELECT TO demandcast_app USING (true);
  END IF;
END $$;
GRANT INSERT (digest, model, issued_utc, issued_uncertain, received_utc, valid_tz, valid_first_utc, valid_last_utc,
              cities, variables, units, null_values, source_url, attribution, payload_sha256, payload)
  ON ecmwf_vintages TO demandcast_ingest;
GRANT SELECT ON ecmwf_vintages TO demandcast_ingest;
DROP POLICY IF EXISTS ecmwf_read ON ecmwf_vintages;
CREATE POLICY ecmwf_read ON ecmwf_vintages FOR SELECT TO demandcast_ingest USING (true);
DROP POLICY IF EXISTS ecmwf_write ON ecmwf_vintages;
CREATE POLICY ecmwf_write ON ecmwf_vintages FOR INSERT TO demandcast_ingest WITH CHECK (true);
