-- 009: immutable provenance for research forecast issuance (Issue #63 item 6). Owner-applied in the
-- SQL editor after independent QA; additive and idempotent. Prerequisites: 001 and 002 (roles).
-- 008 (D-1 17:00 decision time) is recommended first but not required. 007 (ecmwf_vintages) is
-- needed only for batches that cite weather: without it such a batch is refused, never accepted.
--
-- issue_forecast_provenanced(batch) is the only writer of forecast_provenance. It binds to ONE run:
--   * issued_at: the server clock, via issue_forecast() (never the caller's);
--   * the load snapshot: the server recomputes the hash of every GSE actual record with key in
--     [from_key, to_key) RECEIVED at or before the stated cutoff; the caller's hash must match, the
--     cutoff must not be after the server clock, and the snapshot must not be empty;
--   * weather: each cited ECMWF vintage digest must exist, be certain (issued_uncertain = false) and
--     have been RECEIVED at or before the stated weather cutoff, itself not after the server clock;
--     forecast_batches.weather_vintage is derived from the digests (the caller's value is ignored);
--   * model / version / config: the config is stored whole and its sha256 is computed here;
--     code_sha256 (and optional git code_ref) are DECLARED by the caller and stored as declared,
--     marked code_attestation = 'caller_declared'; nothing here attests which code executed;
--   * output: the sha256 of the values AS STORED is computed here from forecast_values.
-- forecast_provenance is append-only (UPDATE / DELETE / TRUNCATE refused) and research-only.
SET search_path = demandcast, public;

CREATE TABLE IF NOT EXISTS forecast_provenance (
  run_id              uuid PRIMARY KEY REFERENCES forecast_batches(run_id),
  track               text NOT NULL CHECK (track = 'research'),
  issued_at           timestamptz NOT NULL,
  load_channel        text NOT NULL CHECK (load_channel = 'gse'),
  load_kind           text NOT NULL CHECK (load_kind = 'actual'),
  load_from_key       text NOT NULL,
  load_to_key         text NOT NULL,
  load_cutoff_utc     timestamptz NOT NULL,
  load_rows           bigint NOT NULL CHECK (load_rows > 0),
  load_sha256         text NOT NULL CHECK (load_sha256 ~ '^[0-9a-f]{64}$'),
  weather_cutoff_utc  timestamptz,
  weather_digests     text[] NOT NULL,
  model               text NOT NULL,
  model_version       text NOT NULL,
  config              jsonb NOT NULL,
  config_sha256       text NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
  code_sha256         text NOT NULL CHECK (code_sha256 ~ '^[0-9a-f]{64}$'),
  code_ref            text CHECK (code_ref ~ '^[0-9a-f]{40}$'),
  -- code_sha256 / code_ref are stated by the caller; the database cannot see what code ran.
  -- The only value allowed until a trusted execution attestation exists:
  code_attestation    text NOT NULL DEFAULT 'caller_declared' CHECK (code_attestation = 'caller_declared'),
  output_sha256       text NOT NULL CHECK (output_sha256 ~ '^[0-9a-f]{64}$'),
  recorded_utc        timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK (load_cutoff_utc <= issued_at),
  CHECK (load_from_key < load_to_key),
  CHECK ((cardinality(weather_digests) = 0) = (weather_cutoff_utc IS NULL)),
  CHECK (weather_cutoff_utc IS NULL OR weather_cutoff_utc <= issued_at)
);

DROP TRIGGER IF EXISTS forecast_provenance_append_only ON forecast_provenance;
CREATE TRIGGER forecast_provenance_append_only BEFORE UPDATE OR DELETE ON forecast_provenance
  FOR EACH ROW EXECUTE FUNCTION forbid_change();
DROP TRIGGER IF EXISTS forecast_provenance_no_truncate ON forecast_provenance;
CREATE TRIGGER forecast_provenance_no_truncate BEFORE TRUNCATE ON forecast_provenance
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- The one canonical load-snapshot hash (Python: src/forecast/provenance.py snapshot_sha256).
-- Line per record: kind|key|content_sha256|received (UTC, microseconds), ordered by key, received,
-- content hash; lines joined by '\n'; sha256 of the UTF-8 text.
CREATE OR REPLACE FUNCTION load_snapshot(p_from text, p_to text, p_cutoff timestamptz)
RETURNS TABLE (rows bigint, sha256 text) LANGUAGE sql STABLE
SECURITY DEFINER SET search_path = pg_catalog, demandcast, pg_temp AS $$
  SELECT count(*),
         encode(sha256(convert_to(coalesce(string_agg(
           kind || '|' || key || '|' || content_sha256 || '|' ||
           to_char(received_utc AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
           E'\n' ORDER BY key, received_utc, content_sha256), ''), 'UTF8')), 'hex')
  FROM live_records
  WHERE channel = 'gse' AND kind = 'actual' AND key >= p_from AND key < p_to AND received_utc <= p_cutoff
$$;

CREATE OR REPLACE FUNCTION output_sha256(p_run uuid) RETURNS text LANGUAGE sql STABLE
SECURITY DEFINER SET search_path = pg_catalog, demandcast, pg_temp AS $$
  SELECT encode(sha256(convert_to(coalesce(string_agg(
           position || '|' || target || '|' || timing || '|' || value::text || '|' ||
           coalesce(lower_80::text, '') || '|' || coalesce(upper_80::text, ''),
           E'\n' ORDER BY position), ''), 'UTF8')), 'hex')
  FROM forecast_values WHERE run_id = p_run
$$;

CREATE OR REPLACE FUNCTION issue_forecast_provenanced(batch jsonb) RETURNS uuid LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, demandcast, pg_temp AS $$
DECLARE
  now_  timestamptz := clock_timestamp();
  p     jsonb := batch->'provenance';
  l     jsonb; w jsonb;
  ts_re text := '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$';
  hex   text := '^[0-9a-f]{64}$';
  lc timestamptz; wc timestamptz; snap record;
  digests text[] := ARRAY[]::text[]; d text; vr record;
  wv text := 'none'; rid uuid; iss timestamptz;
BEGIN
  IF batch IS NULL OR jsonb_typeof(batch) <> 'object' THEN RAISE EXCEPTION 'invalid: batch must be a JSON object'; END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' THEN RAISE EXCEPTION 'provenance_missing'; END IF;
  IF (SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(p) k)
     IS DISTINCT FROM ARRAY['code_ref', 'code_sha256', 'config', 'load', 'weather'] THEN
    RAISE EXCEPTION 'provenance_keys: need exactly code_ref, code_sha256, config, load, weather';
  END IF;

  -- load snapshot: recomputed here, never trusted
  l := p->'load';
  IF jsonb_typeof(l) IS DISTINCT FROM 'object' OR l->>'channel' IS DISTINCT FROM 'gse' OR l->>'kind' IS DISTINCT FROM 'actual' THEN
    RAISE EXCEPTION 'load: channel gse, kind actual required';
  END IF;
  IF coalesce(l->>'received_cutoff_utc', '') !~ ts_re THEN RAISE EXCEPTION 'load: received_cutoff_utc must be ISO 8601 with a UTC offset'; END IF;
  IF coalesce(l->>'sha256', '') !~ hex THEN RAISE EXCEPTION 'load: sha256 must be 64 lowercase hex'; END IF;
  IF jsonb_typeof(l->'from_key') IS DISTINCT FROM 'string' OR jsonb_typeof(l->'to_key') IS DISTINCT FROM 'string'
     OR l->>'from_key' >= l->>'to_key' THEN
    RAISE EXCEPTION 'load: from_key < to_key required';
  END IF;
  lc := (l->>'received_cutoff_utc')::timestamptz;
  IF lc > now_ THEN RAISE EXCEPTION 'load_cutoff_after_issue'; END IF;
  SELECT * INTO snap FROM load_snapshot(l->>'from_key', l->>'to_key', lc);
  IF snap.rows = 0 THEN RAISE EXCEPTION 'load_snapshot_empty'; END IF;
  IF snap.sha256 <> l->>'sha256' THEN RAISE EXCEPTION 'load_snapshot_mismatch'; END IF;

  -- weather: only vintages received by the stated cutoff, itself not after the server clock
  w := p->'weather';
  IF jsonb_typeof(w) IS DISTINCT FROM 'object' OR jsonb_typeof(w->'digests') IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'weather: {digests: [...], cutoff_utc} required (digests may be empty)';
  END IF;
  IF jsonb_array_length(w->'digests') > 0 THEN
    IF coalesce(w->>'cutoff_utc', '') !~ ts_re THEN RAISE EXCEPTION 'weather: cutoff_utc must be ISO 8601 with a UTC offset'; END IF;
    wc := (w->>'cutoff_utc')::timestamptz;
    IF wc > now_ THEN RAISE EXCEPTION 'weather_cutoff_after_issue'; END IF;
    IF to_regclass('demandcast.ecmwf_vintages') IS NULL THEN RAISE EXCEPTION 'weather_store_missing: apply db/007'; END IF;
    FOR d IN SELECT jsonb_array_elements_text(w->'digests') LOOP
      IF d !~ hex THEN RAISE EXCEPTION 'weather: digest must be 64 lowercase hex'; END IF;
      IF d = ANY (digests) THEN RAISE EXCEPTION 'weather: duplicate digest'; END IF;
      EXECUTE 'SELECT received_utc, issued_uncertain FROM demandcast.ecmwf_vintages WHERE digest = $1'
        INTO vr USING d;
      IF vr IS NULL OR vr.received_utc IS NULL THEN RAISE EXCEPTION 'weather_vintage_unknown'; END IF;
      IF vr.received_utc > wc THEN RAISE EXCEPTION 'weather_received_after_cutoff'; END IF;
      IF vr.issued_uncertain THEN RAISE EXCEPTION 'weather_vintage_uncertain'; END IF;
      digests := digests || d;
    END LOOP;
    SELECT array_agg(x ORDER BY x) INTO digests FROM unnest(digests) x;
    wv := 'ecmwf:' || encode(sha256(convert_to(array_to_string(digests, ','), 'UTF8')), 'hex');
  ELSIF w ? 'cutoff_utc' AND jsonb_typeof(w->'cutoff_utc') <> 'null' THEN
    RAISE EXCEPTION 'weather: cutoff_utc given without digests';
  END IF;

  IF jsonb_typeof(p->'config') IS DISTINCT FROM 'object' THEN RAISE EXCEPTION 'config must be a JSON object'; END IF;
  IF coalesce(p->>'code_sha256', '') !~ hex THEN RAISE EXCEPTION 'code_sha256 must be 64 lowercase hex'; END IF;
  IF jsonb_typeof(p->'code_ref') <> 'null' AND coalesce(p->>'code_ref', '') !~ '^[0-9a-f]{40}$' THEN
    RAISE EXCEPTION 'code_ref must be a 40-hex git commit or null';
  END IF;

  rid := issue_forecast((batch - 'provenance') || jsonb_build_object('weather_vintage', wv));
  SELECT issued_at INTO iss FROM forecast_batches WHERE run_id = rid;
  INSERT INTO forecast_provenance (run_id, track, issued_at, load_channel, load_kind, load_from_key, load_to_key,
    load_cutoff_utc, load_rows, load_sha256, weather_cutoff_utc, weather_digests, model, model_version, config,
    config_sha256, code_sha256, code_ref, code_attestation, output_sha256)
  VALUES (rid, 'research', iss, 'gse', 'actual', l->>'from_key', l->>'to_key', lc, snap.rows, snap.sha256, wc,
    digests, batch->>'model', batch->>'model_version', p->'config',
    encode(sha256(convert_to((p->'config')::text, 'UTF8')), 'hex'), p->>'code_sha256', p->>'code_ref',
    'caller_declared', output_sha256(rid));
  RETURN rid;
END $$;

-- research batches that carry provenance; a batch issued through plain issue_forecast() has none
CREATE OR REPLACE VIEW issued_with_provenance AS
  SELECT b.run_id, b.issued_at, b.model, b.model_version, b.horizon, b.input_cutoff, b.weather_vintage,
         p.load_cutoff_utc, p.load_sha256, p.load_rows, p.weather_cutoff_utc, p.weather_digests,
         p.config_sha256, p.code_sha256, p.code_ref, p.output_sha256,
         p.output_sha256 = output_sha256(b.run_id) AS output_verified,   -- stored values unchanged; NOT code identity
         p.code_attestation,                                             -- 'caller_declared'
         false AS execution_attested                                     -- no trusted execution attestation exists
  FROM forecast_batches b JOIN forecast_provenance p USING (run_id);

ALTER TABLE forecast_provenance ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON forecast_provenance, issued_with_provenance FROM PUBLIC;
REVOKE ALL ON forecast_provenance, issued_with_provenance FROM demandcast_reader;
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN
    REVOKE ALL ON demandcast.forecast_provenance, demandcast.issued_with_provenance FROM anon; END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN
    REVOKE ALL ON demandcast.forecast_provenance, demandcast.issued_with_provenance FROM authenticated; END IF;
END $$;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON forecast_provenance FROM demandcast_ingest;
GRANT SELECT ON forecast_provenance, issued_with_provenance TO demandcast_ingest;
DROP POLICY IF EXISTS provenance_read ON forecast_provenance;
CREATE POLICY provenance_read ON forecast_provenance FOR SELECT TO demandcast_ingest USING (true);
REVOKE ALL ON FUNCTION issue_forecast_provenanced(jsonb), load_snapshot(text, text, timestamptz), output_sha256(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION issue_forecast_provenanced(jsonb), load_snapshot(text, text, timestamptz), output_sha256(uuid)
  TO demandcast_ingest;
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_app') THEN
    GRANT SELECT ON demandcast.forecast_provenance, demandcast.issued_with_provenance TO demandcast_app;
    GRANT EXECUTE ON FUNCTION demandcast.output_sha256(uuid) TO demandcast_app;  -- read-only, used by the view
    DROP POLICY IF EXISTS provenance_read_app ON demandcast.forecast_provenance;
    CREATE POLICY provenance_read_app ON demandcast.forecast_provenance FOR SELECT TO demandcast_app USING (true);
  END IF;
END $$;
