"""Storage guard, versioned backup, integrity check and restore for the live store.

    python -m src.live.storage guard   --db PATH             exit 2 if PATH is not confirmed persistent storage
    python -m src.live.storage backup  --db PATH --dest DIR  new timestamped copy + manifest; never overwrites
    python -m src.live.storage verify  --db PATH             SQLite integrity, payload and content hashes
    python -m src.live.storage restore --backup FILE --target PATH   refuses an existing target

Guard rules (all must hold before the collector writes anything):
- the path is absolute;
- in GitHub Actions, the runner is self-hosted (RUNNER_KIND, filled from `runner.environment`);
  a GitHub-hosted runner is discarded after the job;
- the path is not under the job workspace, RUNNER_TEMP, the tool cache or a system temp folder;
- its folder exists, is writable and holds the marker file MARKER, which the owner creates by
  hand on the storage they have confirmed as persistent. The guard cannot prove persistence;
  the marker records the owner's confirmation.
Nothing here uploads data anywhere or enables any service.
"""
import argparse
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys

MARKER = ".demandcast-persistent-storage"
TEMP_ROOTS = ("/tmp", "/var/tmp", "/dev/shm")
TEMP_ENV = ("GITHUB_WORKSPACE", "RUNNER_TEMP", "RUNNER_TOOL_CACHE")


def _under(path, root):
    try:
        path.relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def guard(db, env=None, temp_roots=TEMP_ROOTS):
    """Returns (ok, reason). Never touches the database file itself."""
    env = os.environ if env is None else env
    if not db:
        return False, "no path given"
    path = Path(db)
    if not path.is_absolute():
        return False, "path is not absolute"
    if env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_KIND") != "self-hosted":
        return False, f"runner is '{env.get('RUNNER_KIND') or 'unknown'}', not self-hosted: its disk is discarded after the job"
    resolved = path.resolve()
    for name in TEMP_ENV:
        if env.get(name) and _under(resolved, env[name]):
            return False, f"path is under {name}, which is temporary"
    for root in temp_roots:
        if _under(resolved, root):
            return False, f"path is under {root}, which is temporary"
    folder = resolved.parent
    if not folder.is_dir():
        return False, "folder does not exist"
    if not (folder / MARKER).is_file():
        return False, f"marker file {MARKER} is missing: the owner has not confirmed this folder as persistent storage"
    if not os.access(folder, os.W_OK):
        return False, "folder is not writable"
    return True, "owner-confirmed persistent folder (marker present)"


def file_sha256(path):
    digest = sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path):
    """SQLite integrity check, every original re-hashed, every content re-hashed, no orphan events."""
    db = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True)
    try:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        raw_bad = [d for d, body in db.execute("SELECT payload_sha256, body FROM raw_payloads")
                   if sha256(gzip.decompress(body)).hexdigest() != d]
        raw_n = db.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0]
        rec_bad = [i for i, text, d in db.execute("SELECT id, content, content_sha256 FROM records")
                   if sha256(text.encode()).hexdigest() != d]
        rec_n = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        orphans = db.execute("SELECT COUNT(*) FROM events e LEFT JOIN records r ON r.id=e.record_id "
                             "WHERE r.id IS NULL").fetchone()[0]
    finally:
        db.close()
    ok = integrity == "ok" and not raw_bad and not rec_bad and not orphans
    return {"ok": ok, "integrity": integrity, "raw_checked": raw_n, "raw_bad": len(raw_bad),
            "records_checked": rec_n, "records_bad": len(rec_bad), "orphan_events": orphans}


def _copy(source, target):
    src, dst = sqlite3.connect(f"file:{Path(source)}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def backup(db, dest, now=None):
    """Consistent copy (SQLite backup API) to dest/live-<UTC stamp>.sqlite plus a JSON manifest
    with its SHA-256 and the verification result. Existing backups are never replaced."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    target = dest / f"live-{stamp}.sqlite"
    if target.exists():
        raise FileExistsError(f"{target.name} exists; backups are never overwritten")
    _copy(db, target)
    result = verify(target)
    manifest = {"file": target.name, "sha256": file_sha256(target), "size": target.stat().st_size,
                "created_utc": stamp, "verify": result}
    Path(str(target) + ".json").write_text(json.dumps(manifest, indent=2))
    if not result["ok"]:
        raise RuntimeError(f"backup failed verification: {result}")
    return target, manifest


def restore(backup_file, target):
    """Check the manifest hash and the backup itself, copy to a NEW target, verify the copy."""
    backup_file, target = Path(backup_file), Path(target)
    if target.exists():
        raise FileExistsError("target exists; restore never overwrites a store")
    manifest_path = Path(str(backup_file) + ".json")
    if manifest_path.exists():
        expected = json.loads(manifest_path.read_text())["sha256"]
        if file_sha256(backup_file) != expected:
            raise ValueError("backup file does not match its manifest SHA-256")
    before = verify(backup_file)
    if not before["ok"]:
        raise ValueError(f"backup failed verification: {before}")
    target.parent.mkdir(parents=True, exist_ok=True)
    _copy(backup_file, target)
    after = verify(target)
    if not after["ok"]:
        raise RuntimeError(f"restored copy failed verification: {after}")
    return after


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["guard", "backup", "verify", "restore"])
    parser.add_argument("--db", type=Path)
    parser.add_argument("--dest", type=Path)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--target", type=Path)
    args = parser.parse_args(argv)
    if args.action == "guard":
        ok, reason = guard(str(args.db) if args.db else "")
        print(("ALLOWED: " if ok else "BLOCKED: ") + reason)
        return 0 if ok else 2
    if args.action == "backup":
        target, manifest = backup(args.db, args.dest)
        print(json.dumps(manifest))
        return 0
    if args.action == "verify":
        result = verify(args.db)
        print(json.dumps(result))
        return 0 if result["ok"] else 1
    print(json.dumps(restore(args.backup, args.target)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
