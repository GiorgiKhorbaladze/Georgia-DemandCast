"""Program version and build identity shown on the site."""
import os
import subprocess
from pathlib import Path

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]


def build_sha():
    """Commit of the running code: DEMANDCAST_BUILD_SHA if set, else the checkout's git HEAD
    (Streamlit Community Cloud deploys a git clone), else 'unknown'."""
    sha = os.environ.get("DEMANDCAST_BUILD_SHA")
    if sha:
        return sha[:12]
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        return out.stdout.strip()[:12] or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"
