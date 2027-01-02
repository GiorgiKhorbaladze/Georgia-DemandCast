-- 008: Day-Ahead decision time D-1 17:00 Asia/Tbilisi (owner-confirmed 2026-12-26,
-- docs/Source-Discovery.md 4b), replacing the experimental D-1 12:00 guard of 001.
-- Exact meaning: a day_ahead batch for target day D is accepted iff the server issue time
-- issued_at <= D-1 17:00:00 Asia/Tbilisi (= D-1 13:00:00 UTC), inclusive; any later instant is refused.
-- Owner-applied in the SQL editor. Order-safe: the issuer reports a refusal by the old guard and
-- skips only that Day-Ahead batch. Idempotent: CREATE OR REPLACE of one function; nothing else changes.
SET search_path = demandcast, public;
CREATE OR REPLACE FUNCTION issue_forecast(batch jsonb) RETURNS uuid LANGUAGE plpgsql
SECURITY DEFINER SET search_path = pg_catalog, demandcast, pg_temp AS $$
DECLARE
  rid uuid := gen_random_uuid();
  issued timestamptz := clock_timestamp();  -- wall clock at the call (not transaction start); stored as issued_at
  h text := batch->>'horizon';
  n integer;
  cut_date date; cut_label int; cut_end timestamptz; first_end timestamptz;
  v record; i int := 0; t_date date; t_label int; t_start timestamptz; want text;
  base bigint; pos bigint; target_day date;
BEGIN
  IF batch IS NULL OR jsonb_typeof(batch) <> 'object' THEN RAISE EXCEPTION 'invalid: batch must be a JSON object'; END IF;
  IF jsonb_typeof(batch->'values') IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'invalid: values must be a JSON array'; END IF;
  n := jsonb_array_length(batch->'values');
  IF horizon_size(h) IS NULL THEN RAISE EXCEPTION 'unknown horizon %', h; END IF;
  IF n IS DISTINCT FROM horizon_size(h) THEN RAISE EXCEPTION '% needs % targets, got %', h, horizon_size(h), n; END IF;
  IF h = 'm12' THEN
    IF batch->>'input_cutoff' !~ '^\d{4}-\d{2}$' THEN RAISE EXCEPTION 'invalid: m12 cutoff must be YYYY-MM'; END IF;
    cut_date := to_date(batch->>'input_cutoff', 'YYYY-MM');
    cut_end := month_start_utc((cut_date + interval '1 month')::date);
  ELSE
    IF batch->>'input_cutoff' !~ '^\d{4}-\d{2}-\d{2}/\d{1,2}$' THEN RAISE EXCEPTION 'invalid: cutoff must be YYYY-MM-DD/label'; END IF;
    cut_date := split_part(batch->>'input_cutoff', '/', 1)::date;
    cut_label := split_part(batch->>'input_cutoff', '/', 2)::int;
    IF cut_label NOT BETWEEN 1 AND 24 THEN RAISE EXCEPTION 'invalid: cutoff label'; END IF;
    cut_end := label_start_utc(cut_date, cut_label) + interval '1 hour';
    base := (cut_date - date '2000-01-01')::bigint * 24 + cut_label - 1;
  END IF;
  IF cut_end > issued THEN RAISE EXCEPTION 'cutoff_after_issue'; END IF;

  FOR v IN SELECT e.value AS item, e.ordinality AS ord FROM jsonb_array_elements(batch->'values') WITH ORDINALITY e LOOP
    i := v.ord - 1;
    IF jsonb_typeof(v.item->'value') <> 'number' THEN RAISE EXCEPTION 'values: target % is not a finite number', i; END IF;
    IF h = 'm12' THEN
      IF v.item->>'target' IS DISTINCT FROM to_char((cut_date + (i + 1) * interval '1 month')::date, 'YYYY-MM') THEN
        RAISE EXCEPTION 'm12 targets are not the exact grid at position %', i;
      END IF;
      t_start := month_start_utc((cut_date + (i + 1) * interval '1 month')::date);
      IF i = 0 THEN first_end := month_start_utc((cut_date + interval '2 months')::date); END IF;
    ELSE
      IF v.item->>'target' !~ '^\d{4}-\d{2}-\d{2}/\d{1,2}$' THEN RAISE EXCEPTION 'invalid target at position %', i; END IF;
      t_date := split_part(v.item->>'target', '/', 1)::date;
      t_label := split_part(v.item->>'target', '/', 2)::int;
      IF h = 'day_ahead' THEN
        IF i = 0 THEN target_day := t_date; END IF;
        IF t_date <> target_day OR t_label <> i + 1 OR target_day <= cut_date THEN
          RAISE EXCEPTION 'day_ahead targets labels 1-24 of one day after the cutoff day';
        END IF;
      ELSE
        pos := (t_date - date '2000-01-01')::bigint * 24 + t_label - 1;
        IF t_label NOT BETWEEN 1 AND 24 OR pos <> base + 1 + i THEN
          RAISE EXCEPTION '% targets are not the exact grid at position %', h, i;
        END IF;
      END IF;
      t_start := label_start_utc(t_date, t_label);
      IF i = 0 THEN first_end := t_start + interval '1 hour'; END IF;
    END IF;
    want := CASE WHEN issued >= t_start THEN 'nowcast' ELSE 'forecast' END;
    IF v.item->>'timing' IS DISTINCT FROM want THEN
      RAISE EXCEPTION 'timing_mismatch at position % (server: %)', i, want;
    END IF;
  END LOOP;

  IF i <> n - 1 OR first_end IS NULL THEN RAISE EXCEPTION 'incomplete batch'; END IF;
  IF issued >= first_end THEN RAISE EXCEPTION 'issued_after_target_ended'; END IF;
  IF h = 'day_ahead' THEN
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(batch->'values') e WHERE e->>'timing' = 'nowcast') THEN
      RAISE EXCEPTION 'target_already_started: day_ahead is forecast-only';
    END IF;
    IF issued > ((target_day - 1)::timestamp + interval '17 hours' - interval '4 hours') AT TIME ZONE 'UTC' THEN
      RAISE EXCEPTION 'issued_after_decision_time (D-1 17:00 Tbilisi)';
    END IF;
  END IF;

  INSERT INTO forecast_batches (run_id, issued_at, model, model_version, horizon, input_cutoff, weather_vintage, payload_sha256)
  VALUES (rid, issued, batch->>'model', batch->>'model_version', h, batch->>'input_cutoff',
          coalesce(batch->>'weather_vintage', 'none'), batch->>'payload_sha256');
  INSERT INTO forecast_values (run_id, position, target, timing, value, lower_80, upper_80)
  SELECT rid, (e.ord - 1)::int, e.v->>'target', e.v->>'timing', (e.v->>'value')::numeric,
         (e.v->>'lower_80')::numeric, (e.v->>'upper_80')::numeric
  FROM jsonb_array_elements(batch->'values') WITH ORDINALITY AS e(v, ord);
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
REVOKE ALL ON FUNCTION issue_forecast(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION issue_forecast(jsonb) TO demandcast_ingest;
