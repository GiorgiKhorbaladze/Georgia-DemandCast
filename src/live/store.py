"""Append-only SQLite store with provenance, revisions, anomalies and channel status.

Nothing is overwritten. Two things are kept apart:
- `records` holds each distinct content once per (channel, kind, key): content dedupe.
  A content not seen before for the key gets the next `revision` number;
- `events` holds the publication chronology: one row each time the content we observe
  for a key differs from the content we observed last. A -> B -> A therefore gives three
  events (first, changed, reverted), and the current version is A again.
Rules, each independent of the others:
- first receipt of a content: `records.first_seen_utc` (our clock);
- when the observed content changed: `events.received_utc` (our clock);
- source change time: `events.last_modified_utc`, the source's HTTP Last-Modified. It is
  an UNCONFIRMED proxy, never used to decide availability;
- version available at a cutoff: the last event with `received_utc <= cutoff`
  (`selected(kind, cutoff=...)`). Without a cutoff, the last event.
The selected view prefers GSE and falls back to Pipeworx, labelling the channel.
Location: data/live/ (ignored by Git).

Two times are kept apart for every version: `last_modified_utc` is the source's own
HTTP Last-Modified (GSE file time, the closest available proxy for publication; not an
official publication stamp) and `first_seen_utc` is when this system first received it.
A re-upload with identical content is not a new version; its new Last-Modified is
logged in `republications`. Content never includes fetch metadata, so hashes compare data.
Originals: every payload body is kept once, gzip-compressed, in `raw_payloads`, keyed by
its SHA-256, so any record can be re-parsed from the bytes the source served.

Identity quarantine (nondestructive): a record whose content states another slot or date
than its key, or (in stores written before identity checks) states none, is listed in
`quarantine` and is never selected, compared or given a migration event. Nothing is
deleted; `quarantined()` lists them with the reason. New records are refused at `put`
when their content states another key.
"""
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "data/live/live.sqlite"
PRIORITY = {"gse": 0, "pipeworx": 1}
COMMIT_EVERY = 200  # long backfills keep their progress if interrupted
EXPECTED_REVISIONS = {"forecast"}  # GSE overwrites forecast files: a new version is normal

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
  id INTEGER PRIMARY KEY,
  channel TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  content_sha256 TEXT NOT NULL, content TEXT NOT NULL,
  source_url TEXT, payload_sha256 TEXT, etag TEXT, last_modified_utc TEXT,
  first_seen_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL, seen_count INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL,
  UNIQUE(channel, kind, key, content_sha256)
);
CREATE TABLE IF NOT EXISTS fetch_log (
  id INTEGER PRIMARY KEY, at_utc TEXT NOT NULL, channel TEXT NOT NULL, kind TEXT NOT NULL,
  key TEXT, url TEXT, http_status INTEGER, ok INTEGER NOT NULL, error TEXT, elapsed_s REAL
);
CREATE TABLE IF NOT EXISTS republications (
  id INTEGER PRIMARY KEY, record_id INTEGER NOT NULL REFERENCES records(id), seen_utc TEXT NOT NULL,
  last_modified_utc TEXT, etag TEXT, payload_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, record_id INTEGER NOT NULL REFERENCES records(id),
  channel TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, event TEXT NOT NULL,
  received_utc TEXT NOT NULL, last_modified_utc TEXT, etag TEXT, payload_sha256 TEXT
);
CREATE INDEX IF NOT EXISTS events_key ON events(channel, kind, key, id);
CREATE TABLE IF NOT EXISTS raw_payloads (
  payload_sha256 TEXT PRIMARY KEY, first_seen_utc TEXT NOT NULL, source_url TEXT,
  encoding TEXT NOT NULL, size INTEGER NOT NULL, body BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS quarantine (
  record_id INTEGER PRIMARY KEY REFERENCES records(id), reason TEXT NOT NULL, stated_key TEXT, at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS store_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS anomalies (
  id INTEGER PRIMARY KEY, at_utc TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  detail TEXT NOT NULL, UNIQUE(kind, key, detail)
);
"""


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


EXCEL_EPOCH = datetime(1899, 12, 30)
IDENTITY_CHECK = "identity_check_v1"


def stated_key(kind, content):
    """The key a stored content states about itself, or None if it states none.
    actual: 'slot', else the export 'Time'; forecast: 'date', else the Excel serial of cell A1."""
    if not isinstance(content, dict):
        return None
    try:
        if kind == "actual":
            if content.get("slot"):
                return str(content["slot"])
            if content.get("export_time"):
                return datetime.strptime(content["export_time"], "%d.%m.%Y %H:%M:%S").strftime("%Y-%m-%dT%H:%M")
        if kind == "forecast":
            if content.get("date"):
                return str(content["date"])
            if content.get("target_serial") not in (None, ""):
                from datetime import timedelta
                return (EXCEL_EPOCH + timedelta(days=int(float(content["target_serial"])))).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return "unparsable"
    return None


def canonical(content):
    return json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Store:
    def __init__(self, path=DEFAULT):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)
        self._revalidate()
        self._migrate()
        self.pending = 0

    def _revalidate(self):
        """Once per store: quarantine records whose content states another key, or none
        (records written before identity checks). Records are kept; only eligibility changes."""
        if self.db.execute("SELECT 1 FROM store_meta WHERE name=?", (IDENTITY_CHECK,)).fetchone():
            return
        now = utcnow()
        for rid, kind, key, text in self.db.execute("SELECT id, kind, key, content FROM records").fetchall():
            stated = stated_key(kind, json.loads(text))
            if stated == key:
                continue
            reason = "identity_unverifiable" if stated is None else "identity_mismatch"
            self.db.execute("INSERT OR IGNORE INTO quarantine(record_id, reason, stated_key, at_utc) VALUES (?,?,?,?)",
                            (rid, reason, stated or "", now))
            self.anomaly(f"quarantined_{reason}", f"record:{rid}", {"key": key, "stated_key": stated or ""})
        self.db.execute("INSERT INTO store_meta(name, value) VALUES (?,?)", (IDENTITY_CHECK, now))
        self.db.commit()

    def quarantined(self):
        sql = ("SELECT r.id, r.channel, r.kind, r.key, q.stated_key, q.reason, q.at_utc FROM quarantine q "
               "JOIN records r ON r.id=q.record_id ORDER BY r.kind, r.key, r.id")
        names = ("record_id", "channel", "kind", "key", "stated_key", "reason", "at_utc")
        return [dict(zip(names, row)) for row in self.db.execute(sql)]

    def _migrate(self):
        """Stores written before `events` existed: one event per stored revision, in order,
        at its first receipt. Returns to an earlier content were not recorded then and
        cannot be recovered. Quarantined records get no event, so they can never be selected."""
        if self.db.execute("SELECT 1 FROM events LIMIT 1").fetchone():
            return
        rows = self.db.execute("SELECT id, channel, kind, key, revision, first_seen_utc, last_modified_utc, etag, "
                               "payload_sha256 FROM records WHERE id NOT IN (SELECT record_id FROM quarantine) "
                               "ORDER BY channel, kind, key, revision").fetchall()
        for rid, channel, kind, key, revision, seen, modified, etag, payload in rows:
            self.db.execute("INSERT INTO events(record_id, channel, kind, key, event, received_utc, last_modified_utc, "
                            "etag, payload_sha256) VALUES (?,?,?,?,?,?,?,?,?)",
                            (rid, channel, kind, key, "first" if revision == 1 else "changed", seen, modified, etag, payload))
        self.db.commit()

    def _event(self, record_id, channel, kind, key, event, now, meta):
        self.db.execute("INSERT INTO events(record_id, channel, kind, key, event, received_utc, last_modified_utc, etag, "
                        "payload_sha256) VALUES (?,?,?,?,?,?,?,?,?)",
                        (record_id, channel, kind, key, event, now, meta.get("last_modified_utc", ""),
                         meta.get("etag", ""), meta.get("payload_sha256", "")))

    def _current(self, channel, kind, key):
        row = self.db.execute("SELECT record_id FROM events WHERE channel=? AND kind=? AND key=? ORDER BY id DESC LIMIT 1",
                              (channel, kind, key)).fetchone()
        return row[0] if row else None

    def _wrote(self):
        self.pending += 1
        if self.pending >= COMMIT_EVERY:
            self.db.commit()
            self.pending = 0

    def close(self):
        self.db.commit()
        self.db.close()

    def log(self, channel, kind, key, meta, ok):
        self.db.execute("INSERT INTO fetch_log(at_utc, channel, kind, key, url, http_status, ok, error, elapsed_s) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (utcnow(), channel, kind, key, meta.get("source_url"),
                                                       meta.get("http_status"), int(ok), meta.get("error", ""),
                                                       meta.get("elapsed_s")))

    def anomaly(self, kind, key, detail):
        cur = self.db.execute("INSERT OR IGNORE INTO anomalies(at_utc, kind, key, detail) VALUES (?,?,?,?)",
                              (utcnow(), kind, key, canonical(detail)))
        return cur.rowcount == 1

    def keep_raw(self, meta):
        body, digest = meta.get("payload"), meta.get("payload_sha256")
        if body is None or not digest:
            return
        self.db.execute("INSERT OR IGNORE INTO raw_payloads(payload_sha256, first_seen_utc, source_url, encoding, size, body) "
                        "VALUES (?,?,?,?,?,?)", (digest, utcnow(), meta.get("source_url"), "gzip", len(body),
                                                 gzip.compress(body, 9, mtime=0)))

    def raw(self, digest):
        row = self.db.execute("SELECT body FROM raw_payloads WHERE payload_sha256=?", (digest,)).fetchone()
        return gzip.decompress(row[0]) if row else None

    def put(self, channel, kind, key, content, meta):
        """Store an observation. Returns
        'new'       first content for the key;
        'revision'  a content not seen before for the key;
        'reverted'  a content seen before, but not the one observed last (e.g. A -> B -> A);
        'duplicate' the same content as observed last (a new Last-Modified is a republication).
        Raises ValueError if the content states another key than `key`."""
        stated = stated_key(kind, content)
        if stated is not None and stated != key:
            raise ValueError(f"content states {stated}, not {key}: not stored")
        self.keep_raw(meta)
        text = canonical(content)
        digest = sha256(text.encode()).hexdigest()
        now = utcnow()
        current = self._current(channel, kind, key)
        row = self.db.execute("SELECT id, last_modified_utc FROM records WHERE channel=? AND kind=? AND key=? "
                              "AND content_sha256=?", (channel, kind, key, digest)).fetchone()
        if row:
            self.db.execute("UPDATE records SET last_seen_utc=?, seen_count=seen_count+1 WHERE id=?", (now, row[0]))
            if row[0] != current:
                self._event(row[0], channel, kind, key, "reverted", now, meta)
                self.anomaly(f"{kind}_reverted" if kind in EXPECTED_REVISIONS else "reverted", f"{channel}:{kind}:{key}",
                             {"content_sha256": digest, "received_utc": now,
                              "last_modified_utc": meta.get("last_modified_utc", "")})
                self._wrote()
                return "reverted"
            stamp = meta.get("last_modified_utc", "")
            known = {row[1]} | {lm for (lm,) in self.db.execute(
                "SELECT last_modified_utc FROM republications WHERE record_id=?", (row[0],))}
            if stamp and stamp not in known:
                self.db.execute("INSERT INTO republications(record_id, seen_utc, last_modified_utc, etag, payload_sha256) "
                                "VALUES (?,?,?,?,?)", (row[0], now, stamp, meta.get("etag", ""), meta.get("payload_sha256", "")))
            self._wrote()
            return "duplicate"
        previous = self.db.execute("SELECT MAX(revision) FROM records WHERE channel=? AND kind=? AND key=?",
                                   (channel, kind, key)).fetchone()
        revision = (previous[0] or 0) + 1
        cur = self.db.execute("INSERT INTO records(channel, kind, key, content_sha256, content, source_url, payload_sha256, "
                              "etag, last_modified_utc, first_seen_utc, last_seen_utc, revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                              (channel, kind, key, digest, text, meta.get("source_url"), meta.get("payload_sha256", ""),
                               meta.get("etag", ""), meta.get("last_modified_utc", ""), now, now, revision))
        self._event(cur.lastrowid, channel, kind, key, "first" if revision == 1 else "changed", now, meta)
        self._wrote()
        if revision > 1:
            self.anomaly(f"{kind}_revision" if kind in EXPECTED_REVISIONS else "revision", f"{channel}:{kind}:{key}",
                         {"revision": revision, "content_sha256": digest,
                          "last_modified_utc": meta.get("last_modified_utc", "")})
            return "revision"
        return "new"

    def latest(self, channel, kind, key):
        """The content observed last for the key (not the highest revision)."""
        row = self.db.execute("SELECT r.content FROM events e JOIN records r ON r.id=e.record_id WHERE e.channel=? "
                              "AND e.kind=? AND e.key=? AND r.id NOT IN (SELECT record_id FROM quarantine) "
                              "ORDER BY e.id DESC LIMIT 1", (channel, kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def selected(self, kind, cutoff=None):
        """Per key, the version current at `cutoff` (our receipt time, 'YYYY-MM-DDTHH:MM:SSZ'; None means
        now) from the highest-priority channel that had one by then. Source Last-Modified is not used."""
        sql = ("SELECT e.channel, e.key, e.id, e.received_utc, r.content, r.revision, r.first_seen_utc, "
               "e.last_modified_utc FROM events e JOIN records r ON r.id=e.record_id WHERE e.kind=? "
               "AND r.id NOT IN (SELECT record_id FROM quarantine)")
        args = (kind,)
        if cutoff:
            sql += " AND e.received_utc<=?"
            args = (kind, cutoff)
        current = {}
        for channel, key, eid, received, content, revision, first_seen, modified in self.db.execute(sql, args):
            if (channel, key) not in current or eid > current[(channel, key)][0]:
                current[(channel, key)] = (eid, {"channel": channel, "content": json.loads(content), "revision": revision,
                                                 "last_modified_utc": modified or "", "first_seen_utc": first_seen,
                                                 "available_utc": received})
        best = {}
        for (channel, key), (_, item) in current.items():
            rank = PRIORITY.get(channel, 9)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, item)
        return {key: item for key, (_, item) in sorted(best.items())}

    def events(self, kind, key=None):
        """The publication chronology, oldest first."""
        sql = ("SELECT e.channel, e.key, e.event, e.received_utc, e.last_modified_utc, r.revision, r.content_sha256 "
               "FROM events e JOIN records r ON r.id=e.record_id WHERE e.kind=?" + (" AND e.key=?" if key else "")
               + " ORDER BY e.key, e.channel, e.id")
        names = ("channel", "key", "event", "received_utc", "source_last_modified_utc", "revision", "content_sha256")
        return [dict(zip(names, row)) for row in self.db.execute(sql, (kind, key) if key else (kind,))]

    def versions(self, kind, key=None):
        """Every stored version with its source time and our receipt time, oldest first."""
        sql = ("SELECT r.channel, r.key, r.revision, r.last_modified_utc, r.first_seen_utc, r.last_seen_utc, r.seen_count, "
               "r.content_sha256, r.payload_sha256, r.source_url, (SELECT COUNT(*) FROM republications p WHERE p.record_id=r.id), "
               "EXISTS(SELECT 1 FROM quarantine q WHERE q.record_id=r.id) "
               "FROM records r WHERE r.kind=?" + (" AND r.key=?" if key else "") + " ORDER BY r.key, r.channel, r.revision")
        names = ("channel", "key", "revision", "source_last_modified_utc", "received_utc", "last_seen_utc", "seen_count",
                 "content_sha256", "payload_sha256", "source_url", "republications", "quarantined")
        return [dict(zip(names, row)) for row in self.db.execute(sql, (kind, key) if key else (kind,))]

    def counts(self):
        return {"records": dict(self.db.execute("SELECT channel || ':' || kind, COUNT(*) FROM records GROUP BY 1").fetchall()),
                "events": dict(self.db.execute("SELECT event, COUNT(*) FROM events GROUP BY 1").fetchall()),
                "anomalies": dict(self.db.execute("SELECT kind, COUNT(*) FROM anomalies GROUP BY 1").fetchall()),
                "quarantined": self.db.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]}
