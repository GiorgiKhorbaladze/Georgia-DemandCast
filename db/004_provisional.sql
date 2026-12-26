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
 slot_digest text NOT NULL CHECK(slot_digest ~ '^[0-9a-f]{64}$'),  -- sha256 of the 20 slot values used
 as_of timestamptz NOT NULL,                                      -- latest receipt among those slots
 computed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(source_date,hour_label,convention,slot_digest));      -- the same derivation twice is a no-op
ALTER TABLE demandcast.provisional_hourly ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON demandcast.provisional_hourly FROM public;
GRANT INSERT(source_date,hour_label,convention,value,slots,slot_digest,as_of) ON demandcast.provisional_hourly TO demandcast_ingest;
GRANT SELECT ON demandcast.provisional_hourly TO demandcast_ingest,demandcast_app;
DROP POLICY IF EXISTS provisional_read ON demandcast.provisional_hourly;
DROP POLICY IF EXISTS provisional_write ON demandcast.provisional_hourly;
CREATE POLICY provisional_read ON demandcast.provisional_hourly FOR SELECT TO demandcast_ingest,demandcast_app USING(true);
CREATE POLICY provisional_write ON demandcast.provisional_hourly FOR INSERT TO demandcast_ingest WITH CHECK(true);

-- Latest provisional derivation per hour and convention (a later revision of GSE slots wins).
CREATE OR REPLACE VIEW demandcast.provisional_current AS
 SELECT DISTINCT ON(source_date,hour_label,convention) source_date,hour_label,convention,value,slot_digest,as_of,computed_at
 FROM demandcast.provisional_hourly ORDER BY source_date,hour_label,convention,as_of DESC,computed_at DESC;

-- Canonical per convention: the owner's final value (observations_current, dataset 'historical')
-- wherever one exists, otherwise the provisional one. A later provisional row can never displace
-- a final value. That final labels align with either convention is UNCONFIRMED: see the report
-- of src/reconcile.py, which measures both.
CREATE OR REPLACE VIEW demandcast.canonical_hourly AS
 SELECT c.convention, x.* FROM (VALUES('end'),('start')) c(convention) CROSS JOIN LATERAL (
  SELECT coalesce(f.source_date,p.source_date) AS source_date, coalesce(f.hour_label,p.hour_label) AS hour_label,
         coalesce(f.value,p.value) AS value, CASE WHEN f.value IS NOT NULL THEN 'final' ELSE 'provisional' END AS status,
         f.version AS final_version, f.workbook_sha256, p.slot_digest, p.as_of AS provisional_as_of
  FROM (SELECT * FROM demandcast.provisional_current WHERE convention=c.convention) p
  FULL JOIN (SELECT * FROM demandcast.observations_current WHERE dataset='historical') f
    ON f.source_date=p.source_date AND f.hour_label=p.hour_label) x;
REVOKE ALL ON demandcast.provisional_current,demandcast.canonical_hourly FROM public;
GRANT SELECT ON demandcast.provisional_current TO demandcast_ingest,demandcast_app;
-- canonical_hourly holds the owner's final (private) values: no grant to the public app or the
-- Actions writer; only the owner's own database role reads it. Publication needs an owner decision.
