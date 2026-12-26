-- Issue #35: provisional hourly values derived from GSE 3-minute slots, and a canonical view in
-- which the owner's final workbook values supersede them. Insert-only; nothing is overwritten.
-- Apply after 001-003 (owner step; not applied by any workflow). Units, demand definition and
-- the hour convention stay UNCONFIRMED (docs/Source-Discovery.md): both groupings are kept apart.
CREATE TABLE IF NOT EXISTS demandcast.provisional_hourly(
 source_date date NOT NULL,
 hour_label smallint NOT NULL CHECK(hour_label BETWEEN 1 AND 24),
 convention text NOT NULL CHECK(convention IN('end','start')),
 value numeric NOT NULL CHECK(value > 0),
 slots smallint NOT NULL CHECK(slots = 20),                       -- complete hours only
 slot_digest text NOT NULL CHECK(slot_digest ~ '^[0-9a-f]{64}$'),  -- sha256 of the 20 (value, quality) pairs used
 quality jsonb NOT NULL,                                          -- {code: slot count}, as GSE sent them
 qualified boolean NOT NULL,                                      -- all 20 slots ACT (provisional rule, see docs)
 as_of timestamptz NOT NULL,                                      -- latest receipt among those slots
 computed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(source_date,hour_label,convention,slot_digest));      -- the same derivation twice is a no-op
ALTER TABLE demandcast.provisional_hourly ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON demandcast.provisional_hourly FROM public;
GRANT INSERT(source_date,hour_label,convention,value,slots,slot_digest,quality,qualified,as_of) ON demandcast.provisional_hourly TO demandcast_ingest;
GRANT SELECT ON demandcast.provisional_hourly TO demandcast_ingest,demandcast_app;
DROP POLICY IF EXISTS provisional_read ON demandcast.provisional_hourly;
DROP POLICY IF EXISTS provisional_write ON demandcast.provisional_hourly;
CREATE POLICY provisional_read ON demandcast.provisional_hourly FOR SELECT TO demandcast_ingest,demandcast_app USING(true);
CREATE POLICY provisional_write ON demandcast.provisional_hourly FOR INSERT TO demandcast_ingest WITH CHECK(true);

-- Latest provisional derivation per hour and convention (a later revision of GSE slots wins).
CREATE OR REPLACE VIEW demandcast.provisional_current AS
 SELECT DISTINCT ON(source_date,hour_label,convention) source_date,hour_label,convention,value,slot_digest,quality,qualified,as_of,computed_at
 FROM demandcast.provisional_hourly ORDER BY source_date,hour_label,convention,as_of DESC,computed_at DESC;

-- Owner-approved mapping of the final workbook series onto one grouping (QA #40 P2): empty by
-- default. Until a row exists, finals are only CANDIDATES (reconcile_candidates) and the canonical
-- series is provisional only. A row records who approved which convention and the match rule.
CREATE TABLE IF NOT EXISTS demandcast.final_mappings(
 convention text PRIMARY KEY CHECK(convention IN('end','start')),
 dataset text NOT NULL DEFAULT 'historical',
 match_rule text NOT NULL CHECK(length(match_rule) > 0),
 approved_by text NOT NULL, approved_on date NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp());
REVOKE ALL ON demandcast.final_mappings FROM public;

-- Every final and provisional value side by side, per grouping, with no decision taken.
CREATE OR REPLACE VIEW demandcast.reconcile_candidates AS
 SELECT c.convention, x.* FROM (VALUES('end'),('start')) c(convention) CROSS JOIN LATERAL (
  SELECT coalesce(f.source_date,p.source_date) AS source_date, coalesce(f.hour_label,p.hour_label) AS hour_label,
         f.value AS final_value, f.version AS final_version, f.workbook_sha256,
         p.value AS provisional_value, p.qualified, p.quality, p.slot_digest, p.as_of AS provisional_as_of
  FROM (SELECT * FROM demandcast.provisional_current WHERE convention=c.convention) p
  FULL JOIN (SELECT * FROM demandcast.observations_current WHERE dataset='historical') f
    ON f.source_date=p.source_date AND f.hour_label=p.hour_label) x;

-- Canonical: a final value only where the owner approved the mapping for that grouping;
-- otherwise the provisional value (with its qualified flag). Provisional never displaces final.
CREATE OR REPLACE VIEW demandcast.canonical_hourly AS
 SELECT r.convention, r.source_date, r.hour_label,
        CASE WHEN m.convention IS NOT NULL AND r.final_value IS NOT NULL THEN r.final_value ELSE r.provisional_value END AS value,
        CASE WHEN m.convention IS NOT NULL AND r.final_value IS NOT NULL THEN 'final'
             WHEN r.qualified THEN 'provisional' ELSE 'provisional_unqualified' END AS status,
        r.final_version, r.workbook_sha256, r.slot_digest, r.provisional_as_of
 FROM demandcast.reconcile_candidates r LEFT JOIN demandcast.final_mappings m ON m.convention=r.convention
 WHERE (m.convention IS NOT NULL AND r.final_value IS NOT NULL) OR r.provisional_value IS NOT NULL;
REVOKE ALL ON demandcast.provisional_current,demandcast.canonical_hourly,demandcast.reconcile_candidates FROM public;
GRANT SELECT ON demandcast.provisional_current TO demandcast_ingest,demandcast_app;
-- canonical_hourly and reconcile_candidates hold the owner's final (private) values: no grant to the public app or the
-- Actions writer; only the owner's own database role reads it. Publication needs an owner decision.
