"""Append-only SQLite store with provenance, revisions, anomalies and channel status.

Nothing is overwritten: the same payload (channel, kind, key, sha256 of the
normalised content) is stored once; a different payload for the same key is kept
as a new revision and logged as an anomaly. The selected view prefers GSE and
falls back to Pipeworx, labelling the channel. Location: data/live/ (ignored by Git).
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "data/live/live.sqlite"
PRIORITY = {"gse": 0, "pipeworx": 1}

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

    def put(self, channel, kind, key, content, meta):
        """Store a record. Returns 'new', 'duplicate' or 'revision'."""
        text = canonical(content)
        digest = sha256(text.encode()).hexdigest()
        now = utcnow()
        row = self.db.execute("SELECT id FROM records WHERE channel=? AND kind=? AND key=? AND content_sha256=?",
                              (channel, kind, key, digest)).fetchone()
        if row:
            self.db.execute("UPDATE records SET last_seen_utc=?, seen_count=seen_count+1 WHERE id=?", (now, row[0]))
            return "duplicate"
        previous = self.db.execute("SELECT MAX(revision), content_sha256 FROM records WHERE channel=? AND kind=? AND key=?",
                                   (channel, kind, key)).fetchone()
        revision = (previous[0] or 0) + 1
        self.db.execute("INSERT INTO records(channel, kind, key, content_sha256, content, source_url, payload_sha256, "
                        "etag, last_modified_utc, first_seen_utc, last_seen_utc, revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (channel, kind, key, digest, text, meta.get("source_url"), meta.get("payload_sha256", ""),
                         meta.get("etag", ""), meta.get("last_modified_utc", ""), now, now, revision))
        if revision > 1:
            self.anomaly("revision", f"{channel}:{kind}:{key}", {"revision": revision, "content_sha256": digest,
                                                                 "last_modified_utc": meta.get("last_modified_utc", "")})
            return "revision"
        return "new"

    def latest(self, channel, kind, key):
        row = self.db.execute("SELECT content FROM records WHERE channel=? AND kind=? AND key=? ORDER BY revision DESC LIMIT 1",
                              (channel, kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def selected(self, kind):
        """Latest revision per key from the highest-priority channel that has it."""
        rows = self.db.execute("SELECT channel, key, content, revision FROM records WHERE kind=?", (kind,)).fetchall()
        best = {}
        for channel, key, content, revision in rows:
            rank = (PRIORITY.get(channel, 9), -revision)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, channel, json.loads(content))
        return {key: {"channel": channel, "content": content} for key, (_, channel, content) in sorted(best.items())}

    def counts(self):
        return {"records": dict(self.db.execute("SELECT channel || ':' || kind, COUNT(*) FROM records GROUP BY 1").fetchall()),
                "anomalies": dict(self.db.execute("SELECT kind, COUNT(*) FROM anomalies GROUP BY 1").fetchall())}
