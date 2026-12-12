"""Read only the owner-approved three-column public release, never a local private path."""
import gzip
from pathlib import Path

import streamlit as st

from src import datasource, public

FILE = Path(__file__).resolve().parents[1] / "published" / "hourly.csv.gz"


@st.cache_data(show_spinner=False, max_entries=2)
def _read(expected):
    raw = gzip.decompress(FILE.read_bytes())
    if datasource.digest(raw) != expected:
        raise ValueError("Archive integrity")
    rows = raw.decode("ascii").splitlines()
    if rows[0] != "source_date,source_hour,source_value":
        raise ValueError("Archive header")
    # Match the legacy internal schema. No private workbook digests are distributed.
    text = rows[0] + ",workbook_sha256\n" + "".join(line + ",\n" for line in rows[1:])
    return datasource.from_text(text, "published", "Georgia DemandCast · hourly.csv.gz")


def archive():
    digest = public.manifest()["datasets"].get("hourly_release", {}).get("sha256")
    if not digest or not public.approved("hourly_release", digest):
        return None
    return _read(digest)


@st.cache_data(ttl=180, show_spinner=False, max_entries=1)
def direct_feeds():
    from src.live.direct import load_direct
    return load_direct()
