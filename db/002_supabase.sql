-- Supabase mapping (run after 001_schema.sql, in the SQL editor, as the project owner).
-- Effect: the public API key (role anon) may read only public_observations, i.e. datasets the owner
-- published with a recorded approval; it can write nothing. Writes use a dedicated login role whose
-- password the owner sets and stores only in GitHub/Streamlit secrets, never in Git.
SET search_path = demandcast, public;

DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN GRANT demandcast_reader TO anon; END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN GRANT demandcast_reader TO authenticated; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_writer') THEN
    CREATE ROLE demandcast_writer LOGIN IN ROLE demandcast_ingest;   -- GitHub Actions; password set by the owner
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_app') THEN
    CREATE ROLE demandcast_app LOGIN IN ROLE demandcast_reader;      -- the public Streamlit app: read-only
  END IF;
END $$;

-- defence in depth: row-level security on every table; only the ingest role has policies
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['datasets','ingest_batches','observations','live_records','forecast_batches','forecast_values'] LOOP
    EXECUTE format('ALTER TABLE demandcast.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS ingest_all ON demandcast.%I', t);
    EXECUTE format('CREATE POLICY ingest_all ON demandcast.%I TO demandcast_ingest USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- the published projection is evaluated with its owner's rights and filters on datasets.published
ALTER VIEW public_observations SET (security_invoker = false);
