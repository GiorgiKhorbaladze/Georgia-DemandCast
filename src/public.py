"""Anonymous read-only public projection.

Public mode (secrets [public] enabled = true, or DEMANDCAST_PUBLIC=1) lets anyone read the site
without a passphrase, but only datasets approved in config/public_datasets.json. Until the owner
approves a real dataset, the public site shows a clearly labelled SYNTHETIC archive generated here.
Owner paths (upload, private-store details, unapproved data, configuration) still need the viewer
gate. Nothing in this module writes anywhere.
"""
import io
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "config/public_datasets.json"
SYNTHETIC_FIRST, SYNTHETIC_LAST = "2021-01-01", "2026-10-21"


def enabled(secrets=None, env=None):
    env = os.environ if env is None else env
    if env.get("DEMANDCAST_PUBLIC") == "1":
        return True
    try:
        return bool((secrets or {}).get("public", {}).get("enabled", False))
    except Exception:
        return False


def manifest(path=None):
    return json.loads(Path(path or MANIFEST).read_text(encoding="utf-8"))


def approved(name, sha256=None, path=None):
    """True only for an approved entry with an approver and a date; a file entry also needs its
    exact sha256 to equal `sha256`."""
    entry = manifest(path)["datasets"].get(name)
    if not entry or entry.get("status") != "approved" or not entry.get("approved_by") or not entry.get("approved_on"):
        return False
    if entry.get("kind") == "file":
        return bool(entry.get("sha256")) and sha256 == entry["sha256"]
    return True


def synthetic_text(first=SYNTHETIC_FIRST, last=SYNTHETIC_LAST, seed=2026):
    """A deterministic synthetic hourly archive in the archive CSV format. Not a measurement:
    seasonal and daily shapes with noise, values marked by workbook_sha256 = 'SYNTHETIC'."""
    days = pd.date_range(first, last, freq="D")
    rng = np.random.default_rng(seed)
    doy = days.dayofyear.to_numpy()[:, None]
    hour = np.arange(1, 25)[None, :]
    season = 1500 + 300 * np.cos(2 * np.pi * (doy - 15) / 365.25) + 120 * np.cos(4 * np.pi * (doy - 200) / 365.25)
    daily = 1 + 0.18 * np.sin(2 * np.pi * (hour - 8) / 24) + 0.08 * np.sin(4 * np.pi * (hour - 3) / 24)
    weekend = np.where(days.dayofweek.to_numpy()[:, None] >= 5, 0.93, 1.0)
    trend = 1 + 0.01 * (np.arange(len(days))[:, None] / 365.25)
    values = season * daily * weekend * trend + rng.normal(0, 15, (len(days), 24))
    out = io.StringIO()
    out.write("source_date,source_hour,source_value,workbook_sha256\n")
    for d, row in zip(days.strftime("%Y-%m-%d"), np.round(values, 3)):
        for h, v in enumerate(row, 1):
            out.write(f"{d},{h},{v},SYNTHETIC\n")
    return out.getvalue()
