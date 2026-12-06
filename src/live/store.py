"""Append-only SQLite store with provenance, revisions, anomalies and channel status.

Nothing is overwritten: the same payload (channel, kind, key, sha256 of the
normalised content) is stored once; a different payload for the same key is kept
as a new revision and logged as an anomaly. The selected view prefers GSE and
falls back to Pipeworx, labelling the channel. Location: data/live/ (ignored by Git).

Two times are kept apart for every version: `last_modified_utc` is the source's own
HTTP Last-Modified (GSE file time, the closest available proxy for publication; not an
official publication stamp) and `first_seen_utc` is when this system first received it.
A re-upload with identical content is not a new version; its new Last-Modified is
logged in `republications`. Content never includes fetch metadata, so hashes compare data.
Originals: every payload body is kept once, gzip-compressed, in `raw_payloads`, keyed by
its SHA-256, so any record can be re-parsed from the bytes the source served.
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
CREATE TABLE IF NOT EXISTS raw_payloads (
  payload_sha256 TEXT PRIMARY KEY, first_seen_utc TEXT NOT NULL, source_url TEXT,
  encoding TEXT NOT NULL, size INTEGER NOT NULL, body BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS anomalies (
  id INTEGER PRIMARY KEY, at_utc TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  detail TEXT NOT NULL, UNIQUE(kind, key, detail)
);
"""


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(content):
    return json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Store:
    def __init__(self, path=DEFAULT):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)
        self.pending = 0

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
        """Store a record. Returns 'new', 'duplicate' or 'revision'."""
        self.keep_raw(meta)
        text = canonical(content)
        digest = sha256(text.encode()).hexdigest()
        now = utcnow()
        row = self.db.execute("SELECT id, last_modified_utc FROM records WHERE channel=? AND kind=? AND key=? "
                              "AND content_sha256=?", (channel, kind, key, digest)).fetchone()
        if row:
            self.db.execute("UPDATE records SET last_seen_utc=?, seen_count=seen_count+1 WHERE id=?", (now, row[0]))
            stamp = meta.get("last_modified_utc", "")
            known = {row[1]} | {lm for (lm,) in self.db.execute(
                "SELECT last_modified_utc FROM republications WHERE record_id=?", (row[0],))}
            if stamp and stamp not in known:
                self.db.execute("INSERT INTO republications(record_id, seen_utc, last_modified_utc, etag, payload_sha256) "
                                "VALUES (?,?,?,?,?)", (row[0], now, stamp, meta.get("etag", ""), meta.get("payload_sha256", "")))
            self._wrote()
            return "duplicate"
        previous = self.db.execute("SELECT MAX(revision), content_sha256 FROM records WHERE channel=? AND kind=? AND key=?",
                                   (channel, kind, key)).fetchone()
        revision = (previous[0] or 0) + 1
        self.db.execute("INSERT INTO records(channel, kind, key, content_sha256, content, source_url, payload_sha256, "
                        "etag, last_modified_utc, first_seen_utc, last_seen_utc, revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (channel, kind, key, digest, text, meta.get("source_url"), meta.get("payload_sha256", ""),
                         meta.get("etag", ""), meta.get("last_modified_utc", ""), now, now, revision))
        self._wrote()
        if revision > 1:
            self.anomaly(f"{kind}_revision" if kind in EXPECTED_REVISIONS else "revision", f"{channel}:{kind}:{key}", {"revision": revision, "content_sha256": digest,
                                                                 "last_modified_utc": meta.get("last_modified_utc", "")})
            return "revision"
        return "new"

    def latest(self, channel, kind, key):
        row = self.db.execute("SELECT content FROM records WHERE channel=? AND kind=? AND key=? ORDER BY revision DESC LIMIT 1",
                              (channel, kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def selected(self, kind):
        """Latest revision per key from the highest-priority channel that has it."""
        rows = self.db.execute("SELECT channel, key, content, revision, last_modified_utc, first_seen_utc "
                               "FROM records WHERE kind=?", (kind,)).fetchall()
        best = {}
        for channel, key, content, revision, modified, received in rows:
            rank = (PRIORITY.get(channel, 9), -revision)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, {"channel": channel, "content": json.loads(content), "revision": revision,
                                    "last_modified_utc": modified or "", "first_seen_utc": received})
        return {key: item for key, (_, item) in sorted(best.items())}

    def versions(self, kind, key=None):
        """Every stored version with its source time and our receipt time, oldest first."""
        sql = ("SELECT r.channel, r.key, r.revision, r.last_modified_utc, r.first_seen_utc, r.last_seen_utc, r.seen_count, "
               "r.content_sha256, r.payload_sha256, r.source_url, (SELECT COUNT(*) FROM republications p WHERE p.record_id=r.id) "
               "FROM records r WHERE r.kind=?" + (" AND r.key=?" if key else "") + " ORDER BY r.key, r.channel, r.revision")
        names = ("channel", "key", "revision", "source_last_modified_utc", "received_utc", "last_seen_utc", "seen_count",
                 "content_sha256", "payload_sha256", "source_url", "republications")
        return [dict(zip(names, row)) for row in self.db.execute(sql, (kind, key) if key else (kind,))]

    def counts(self):
        return {"records": dict(self.db.execute("SELECT channel || ':' || kind, COUNT(*) FROM records GROUP BY 1").fetchall()),
                "anomalies": dict(self.db.execute("SELECT kind, COUNT(*) FROM anomalies GROUP BY 1").fetchall())}
