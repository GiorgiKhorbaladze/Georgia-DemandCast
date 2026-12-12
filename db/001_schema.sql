-- Georgia DemandCast: persistent store schema (PostgreSQL 15+; Supabase Free candidate).
-- Idempotent: safe to run again. Tested on synthetic data only (tests/test_pgstore.py).
-- Values are NUMERIC so source decimals are kept exactly (no float rounding).
-- Units, demand definition and hour convention stay UNCONFIRMED (docs/Source-Discovery.md).

CREATE SCHEMA IF NOT EXISTS demandcast;
SET search_path = demandcast, public;

-- ---------- roles (generic; db/002_supabase.sql maps them to Supabase's own roles) ----------
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_reader') THEN CREATE ROLE demandcast_reader NOLOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_ingest') THEN CREATE ROLE demandcast_ingest NOLOGIN; END IF;
END $$;

-- ---------- datasets and publication ----------
CREATE TABLE IF NOT EXISTS datasets (
  name         text PRIMARY KEY,
  description  text NOT NULL,
  published    boolean NOT NULL DEFAULT false,      -- owner decision; readers see published only
  approved_by  text,
  approved_on  date,
  CHECK (NOT published OR (approved_by IS NOT NULL AND approved_on IS NOT NULL))
);

-- ---------- historical hourly observations (versioned, never overwritten) ----------
CREATE TABLE IF NOT EXISTS ingest_batches (
  batch_id       uuid PRIMARY KEY,
  dataset        text NOT NULL REFERENCES datasets(name),
  source_sha256  text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
  received_at    timestamptz NOT NULL DEFAULT now(),   -- set by the database: receipt provenance
  row_count      integer NOT NULL CHECK (row_count >= 0),
  UNIQUE (dataset, source_sha256)                      -- the same file twice is a no-op
);

CREATE TABLE IF NOT EXISTS observations (
  dataset          text NOT NULL REFERENCES datasets(name),
  source_date      date NOT NULL,
  hour_label       smallint NOT NULL CHECK (hour_label BETWEEN 1 AND 24),
  value            numeric NOT NULL CHECK (value > 0),
  workbook_sha256  text NOT NULL,
  batch_id         uuid NOT NULL REFERENCES ingest_batches(batch_id),
  version          integer NOT NULL CHECK (version >= 1),
  PRIMARY KEY (dataset, source_date, hour_label, version)
);

-- current value per hour = highest version; earlier versions stay for audit
CREATE OR REPLACE VIEW observations_current AS
  SELECT DISTINCT ON (dataset, source_date, hour_label) dataset, source_date, hour_label, value, workbook_sha256, version, batch_id
  FROM observations ORDER BY dataset, source_date, hour_label, version DESC;

-- ---------- live channels (GSE primary, Pipeworx failover), with receipt provenance ----------
CREATE TABLE IF NOT EXISTS live_records (
  id                        bigserial PRIMARY KEY,
  channel                   text NOT NULL CHECK (channel IN ('gse', 'pipeworx')),
  kind                      text NOT NULL CHECK (kind IN ('actual', 'forecast')),  -- forecast = GSE's own day-ahead
  key                       text NOT NULL,                  -- actual: slot 'YYYY-MM-DDTHH:MM' (Tbilisi); forecast: target day
  content                   jsonb NOT NULL,
  content_sha256            text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  source_url                text,
  source_last_modified_utc  timestamptz,
  received_utc              timestamptz NOT NULL DEFAULT now(),   -- set by the database
  UNIQUE (channel, kind, key, content_sha256)                     -- duplicates are no-ops; revisions are new rows
);
CREATE INDEX IF NOT EXISTS live_records_key ON live_records (kind, key, received_utc DESC);

-- per key, the version received last, GSE preferred over the failover channel
CREATE OR REPLACE VIEW live_current AS
  SELECT DISTINCT ON (kind, key) kind, key, channel, content, received_utc, source_last_modified_utc
  FROM live_records ORDER BY kind, key, (channel = 'gse') DESC, received_utc DESC, id DESC;

-- ---------- forecast registry: append-only, transactional batches ----------
CREATE TABLE IF NOT EXISTS forecast_batches (
  run_id           uuid PRIMARY KEY,
  issued_at        timestamptz NOT NULL DEFAULT now(),   -- set by the database, never by the caller
  model            text NOT NULL,
  model_version    text NOT NULL,
  horizon          text NOT NULL CHECK (horizon IN ('rolling24', 'day_ahead', 'd7', 'd30', 'm12')),
  input_cutoff     text NOT NULL,                        -- 'YYYY-MM-DD/label' (hourly) or 'YYYY-MM' (m12)
  weather_vintage  text NOT NULL,
  payload_sha256   text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
  research_only    boolean NOT NULL DEFAULT true         -- operational issuance needs CENTRAL approval
);

CREATE TABLE IF NOT EXISTS forecast_values (
  run_id       uuid NOT NULL REFERENCES forecast_batches(run_id),
  position     integer NOT NULL CHECK (position >= 0),
  target       text NOT NULL,                            -- 'YYYY-MM-DD/label' or 'YYYY-MM'
  timing       text NOT NULL CHECK (timing IN ('nowcast', 'forecast')),
  value        numeric NOT NULL,
  lower_80     numeric, upper_80 numeric,
  PRIMARY KEY (run_id, position)
);

CREATE OR REPLACE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'append-only: % on % is not allowed', TG_OP, TG_TABLE_NAME;
END $$;

DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['forecast_batches', 'forecast_values', 'observations', 'ingest_batches', 'live_records'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I_append_only ON %I', t, t);
    EXECUTE format('CREATE TRIGGER %I_append_only BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_change()', t, t);
    EXECUTE format('DROP TRIGGER IF EXISTS %I_no_truncate ON %I', t, t);
    EXECUTE format('CREATE TRIGGER %I_no_truncate BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()', t, t);
  END LOOP;
END $$;

-- five horizon output contracts: exact batch sizes
CREATE OR REPLACE FUNCTION horizon_size(h text) RETURNS integer LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE h WHEN 'rolling24' THEN 24 WHEN 'day_ahead' THEN 24 WHEN 'd7' THEN 168 WHEN 'd30' THEN 720 WHEN 'm12' THEN 12 END
$$;

-- one whole batch in one transaction, or nothing
CREATE OR REPLACE FUNCTION issue_forecast(batch jsonb) RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE
  rid uuid := gen_random_uuid();
  n integer := jsonb_array_length(batch->'values');
BEGIN
  IF horizon_size(batch->>'horizon') IS NULL THEN RAISE EXCEPTION 'unknown horizon %', batch->>'horizon'; END IF;
  IF n <> horizon_size(batch->>'horizon') THEN
    RAISE EXCEPTION '% needs % targets, got %', batch->>'horizon', horizon_size(batch->>'horizon'), n;
  END IF;
  IF batch->>'horizon' = 'day_ahead' AND EXISTS (SELECT 1 FROM jsonb_array_elements(batch->'values') v WHERE v->>'timing' = 'nowcast') THEN
    RAISE EXCEPTION 'day_ahead is forecast-only: no target may have started';
  END IF;
  INSERT INTO forecast_batches (run_id, model, model_version, horizon, input_cutoff, weather_vintage, payload_sha256)
  VALUES (rid, batch->>'model', batch->>'model_version', batch->>'horizon', batch->>'input_cutoff',
          coalesce(batch->>'weather_vintage', 'none'), batch->>'payload_sha256');
  INSERT INTO forecast_values (run_id, position, target, timing, value, lower_80, upper_80)
  SELECT rid, (e.ord - 1)::int, e.v->>'target', e.v->>'timing', (e.v->>'value')::numeric,
         (e.v->>'lower_80')::numeric, (e.v->>'upper_80')::numeric
  FROM jsonb_array_elements(batch->'values') WITH ORDINALITY AS e(v, ord);
  IF (SELECT count(DISTINCT target) FROM forecast_values WHERE run_id = rid) <> n THEN
    RAISE EXCEPTION 'duplicate targets in the batch';
  END IF;
  RETURN rid;
END $$;

-- ---------- free-tier monitoring ----------
CREATE OR REPLACE FUNCTION storage_report(limit_mb numeric DEFAULT 500)
RETURNS TABLE (object text, bytes bigint, share_of_limit numeric) LANGUAGE sql STABLE AS $$
  SELECT 'database', pg_database_size(current_database()), round(pg_database_size(current_database()) / (limit_mb * 1048576) * 100, 3)
  UNION ALL
  SELECT c.relname::text, pg_total_relation_size(c.oid), round(pg_total_relation_size(c.oid) / (limit_mb * 1048576) * 100, 3)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'demandcast' AND c.relkind = 'r'
$$;

-- ---------- public read-only projection ----------
CREATE OR REPLACE VIEW public_observations AS
  SELECT o.dataset, o.source_date, o.hour_label, o.value, o.workbook_sha256 FROM observations_current o
  JOIN datasets d ON d.name = o.dataset WHERE d.published;

-- live channels are published as datasets too: 'live_gse' (actuals) and 'gse_day_ahead' (forecasts)
CREATE OR REPLACE VIEW public_live AS
  SELECT l.kind, l.key, l.channel, l.content, l.received_utc, l.source_last_modified_utc FROM live_current l
  JOIN datasets d ON d.name = CASE l.kind WHEN 'actual' THEN 'live_gse' ELSE 'gse_day_ahead' END WHERE d.published;

-- ---------- grants ----------
REVOKE ALL ON ALL TABLES IN SCHEMA demandcast FROM PUBLIC;
GRANT USAGE ON SCHEMA demandcast TO demandcast_reader, demandcast_ingest;
GRANT SELECT ON public_observations, public_live TO demandcast_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA demandcast TO demandcast_ingest;
GRANT INSERT ON ingest_batches, observations, live_records TO demandcast_ingest;
GRANT USAGE ON SEQUENCE live_records_id_seq TO demandcast_ingest;
REVOKE ALL ON FUNCTION issue_forecast(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION issue_forecast(jsonb) TO demandcast_ingest;
GRANT INSERT ON forecast_batches, forecast_values TO demandcast_ingest;
