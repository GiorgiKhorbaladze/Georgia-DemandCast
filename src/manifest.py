"""Register raw source files by size and SHA-256, and detect silent changes.

The manifest is private: it lives in data/manifest/ (ignored by Git) next to
the raw files it describes, and is never committed. CI uses synthetic files. A changed hash means the
source was revised or replaced and must be reviewed before ingest is rerun.
A file absent from the manifest (for example a 2026 workbook) must be
registered explicitly, once its use is authorized.

Usage:
    python -m src.manifest --check    # compare data/raw/gse with the manifest
    python -m src.manifest --write    # rewrite the manifest from data/raw/gse
"""
import argparse
import csv
from hashlib import sha256
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/gse"
MANIFEST = ROOT / "data/manifest/raw_gse_manifest.csv"
FIELDS = ["file", "bytes", "sha256"]
PATTERN = "[0-9][0-9][0-9][0-9].xlsx"


def scan(raw):
    """Return {file name: {"file", "bytes", "sha256"}} for workbooks in raw."""
    entries = {}
    for path in sorted(Path(raw).glob(PATTERN)):
        data = path.read_bytes()
        entries[path.name] = {"file": path.name, "bytes": str(len(data)), "sha256": sha256(data).hexdigest()}
    return entries


def read(manifest):
    with open(manifest, newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != FIELDS:
            raise ValueError(f"Unexpected manifest columns: {reader.fieldnames}")
        return {row["file"]: row for row in reader}


def write(entries, manifest):
    manifest = Path(manifest)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest, "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(entries[name] for name in sorted(entries))


def compare(current, registered):
    """Return a dict of sorted lists: changed, missing, unregistered."""
    return {
        "changed": sorted(n for n in current.keys() & registered.keys()
                          if current[n]["sha256"] != registered[n]["sha256"]
                          or current[n]["bytes"] != registered[n]["bytes"]),
        "missing": sorted(registered.keys() - current.keys()),
        "unregistered": sorted(current.keys() - registered.keys()),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args(argv)
    current = scan(args.raw)
    if not current:
        print(f"No workbooks in {args.raw}", file=sys.stderr)
        return 2
    if args.write:
        write(current, args.manifest)
        print(f"Registered {len(current)} workbook(s) in {args.manifest}")
        return 0
    if not args.manifest.exists():
        print(f"No manifest at {args.manifest}; register files with --write", file=sys.stderr)
        return 2
    result = compare(current, read(args.manifest))
    for kind, names in result.items():
        for name in names:
            print(f"{kind}: {name}")
    if any(result.values()):
        return 1
    print(f"OK: {len(current)} workbook(s) match the manifest")
    return 0


if __name__ == "__main__":
    sys.exit(main())
