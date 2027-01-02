-- Pipeworx relay out of the public projection (Issue #1: relay rights are NOT covered by the
-- owner's confirmation, docs/Source-Discovery.md section 4a). Owner step in the SQL editor as the
-- project owner; no workflow applies it. Additive and idempotent.
-- Prerequisites: 001 (live_current, datasets, demandcast_reader) and 002 (demandcast_app, the
-- Supabase anon/authenticated mapping). It does not depend on 003, 004 or 005, which may stay
-- unapplied; applying them later does not touch these views.
-- Rollout: the owner reviews and applies THIS FILE FIRST, before any merge or deployment of the
-- app change. Until it is applied the database's public_live still includes relay rows, so the
-- exposure is not closed by code alone. Between this migration and the new app code the old owner
-- view loses its relay fallback rows (diagnostics only); the new code restores them via owner_live.
-- Rollback: re-run the previous public_live definition and DROP VIEW demandcast.owner_live.
SET search_path = demandcast, public;

-- public: GSE's own records only, even for a slot that only the relay delivered
CREATE OR REPLACE VIEW public_live AS
  SELECT l.kind, l.key, l.channel, l.content, l.received_utc, l.source_last_modified_utc FROM live_current l
  JOIN datasets d ON d.name = CASE l.kind WHEN 'actual' THEN 'live_gse' ELSE 'gse_day_ahead' END
  WHERE d.published AND l.channel = 'gse';

-- owner diagnostics: the previous projection (GSE preferred, relay as failover), app login only
CREATE OR REPLACE VIEW owner_live AS
  SELECT l.kind, l.key, l.channel, l.content, l.received_utc, l.source_last_modified_utc FROM live_current l
  JOIN datasets d ON d.name = CASE l.kind WHEN 'actual' THEN 'live_gse' ELSE 'gse_day_ahead' END WHERE d.published;

REVOKE ALL ON owner_live FROM PUBLIC, demandcast_reader;
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON demandcast.owner_live FROM anon; END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON demandcast.owner_live FROM authenticated; END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'demandcast_app') THEN GRANT SELECT ON demandcast.owner_live TO demandcast_app; END IF;
END $$;
GRANT SELECT ON public_live TO demandcast_reader;
