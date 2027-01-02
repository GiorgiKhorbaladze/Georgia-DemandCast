"""Research forecast issuance with immutable provenance (db/009; Issue #63 item 6).

A caller cannot state provenance, only point to it: the database recomputes the load-snapshot hash
from live_records received by the stated cutoff, checks every cited ECMWF vintage was received by
the weather cutoff, takes issued_at from its own clock, hashes the stored config and output, and
refuses the whole batch on any mismatch. This module builds that request from the same snapshot
the model reads, so the model and the record see identical inputs.

Research only: nothing here is called by the production workflows, and it selects no model.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SNAPSHOT = """SELECT kind, key, content, content_sha256, received_utc FROM demandcast.live_records
WHERE channel = 'gse' AND kind = 'actual' AND key >= %s AND key < %s AND received_utc <= %s
ORDER BY key, received_utc, content_sha256"""


def _utc_text(moment):
    if not isinstance(moment, dt.datetime) or moment.tzinfo is None:
        raise ValueError("cutoffs must be timezone-aware datetimes")
    return moment.astimezone(dt.timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def snapshot_sha256(rows):
    """Same text as db/009 load_snapshot(): kind|key|content_sha256|received (UTC, microseconds)."""
    lines = [f"{kind}|{key}|{sha}|{_utc_text(received)}" for kind, key, _content, sha, received in rows]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def read_snapshot(conn, from_key, to_key, cutoff):
    """GSE actual records with key in [from_key, to_key) received by `cutoff` (aware), read in one
    statement; returns (rows, sha256) after checking the hash against the database's own."""
    _utc_text(cutoff)
    rows = conn.execute(SNAPSHOT, (from_key, to_key, cutoff)).fetchall()
    server = conn.execute("SELECT sha256 FROM demandcast.load_snapshot(%s, %s, %s)", (from_key, to_key, cutoff)).fetchone()[0]
    local = snapshot_sha256(rows)
    if local != server:
        raise RuntimeError("load snapshot changed between read and hash; retry")
    return rows, local


RESEARCH_BATCHES = """SELECT run_id, issued_at, model, model_version, horizon, input_cutoff, weather_vintage,
       load_cutoff_utc, load_sha256, load_rows, weather_cutoff_utc, weather_digests, config_sha256,
       code_sha256, code_ref, output_sha256, output_verified, code_attestation, execution_attested
FROM demandcast.issued_with_provenance ORDER BY issued_at, run_id"""


def research_batches(conn):
    """The interface scoring must use: provenance-bound research batches as dicts. Every row keeps
    code_attestation ('caller_declared') and execution_attested (False): output_verified only means
    the stored values still match their hash, never that the declared code produced them."""
    cur = conn.execute(RESEARCH_BATCHES)
    names = [c.name for c in cur.description]
    out = [dict(zip(names, row)) for row in cur.fetchall()]
    conn.rollback()
    for row in out:
        if row["code_attestation"] != "caller_declared" or row["execution_attested"] is not False:
            raise RuntimeError("unexpected code attestation state; update the scorer before using it")
    return out


def code_sha256(paths):
    """sha256 over the named source files (repo-relative, sorted): path NUL content NUL. Stored as
    caller-declared (code_attestation = 'caller_declared'): it identifies what the caller says ran."""
    h = hashlib.sha256()
    for rel in sorted(str(p) for p in paths):
        h.update(rel.encode() + b"\0" + (ROOT / rel).read_bytes() + b"\0")
    return h.hexdigest()


def issue(conn, *, model, model_version, horizon, input_cutoff, values, load, config, code_paths,
          weather_digests=(), weather_cutoff=None, code_ref=None):
    """Issue one research batch through issue_forecast_provenanced(). `load` is
    {from_key, to_key, cutoff (aware), sha256} from read_snapshot(). Returns the run id."""
    if not isinstance(config, dict):
        raise ValueError("config must be a dict")
    digests = list(weather_digests)
    if bool(digests) != (weather_cutoff is not None):
        raise ValueError("weather digests and weather_cutoff go together")
    payload = {"model": model, "model_version": model_version, "horizon": horizon, "input_cutoff": input_cutoff,
               "weather_vintage": "derived-by-database", "values": values}
    payload["payload_sha256"] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    payload["provenance"] = {
        "load": {"channel": "gse", "kind": "actual", "from_key": load["from_key"], "to_key": load["to_key"],
                 "received_cutoff_utc": _utc_text(load["cutoff"]), "sha256": load["sha256"]},
        "weather": {"digests": digests, "cutoff_utc": _utc_text(weather_cutoff) if digests else None},
        "config": config, "code_sha256": code_sha256(code_paths), "code_ref": code_ref}
    # Commit explicitly: read_snapshot() leaves a read transaction open, and conn.transaction()
    # inside it would only be a savepoint that a later rollback undoes (the #63 pitfall).
    try:
        rid = conn.execute("SELECT demandcast.issue_forecast_provenanced(%s::jsonb)",
                           (json.dumps(payload, allow_nan=False),)).fetchone()[0]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return rid
