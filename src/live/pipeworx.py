"""Channel B: Pipeworx gateway (reserve). Third-party relay of the same GSE files.

Anonymous use: 50 calls per UTC day per IP (free account: 200, needs a key; not used).
Every call is budget-checked: the channel stops when the remaining allowance falls to
RESERVE, so a probe never exhausts the daily cap. No key, no credits, no paid tier.
"""
from datetime import datetime, timezone
import json

from src.live.http import request

GATEWAY = "https://gateway.pipeworx.io/v1/tools"
CHANNEL = "pipeworx"
RESERVE = 5


class Budget:
    """Tracks the gateway's own rate-limit headers."""

    def __init__(self, max_calls):
        self.max_calls, self.used, self.remaining, self.limit, self.tier, self.reset = max_calls, 0, None, None, "", ""

    def allows(self):
        return self.used < self.max_calls and (self.remaining is None or self.remaining > RESERVE)

    def update(self, headers):
        self.used += 1
        if "x-ratelimit-remaining" in headers:
            self.remaining = int(headers["x-ratelimit-remaining"])
            self.limit = int(headers.get("x-ratelimit-limit", 0) or 0)
            self.tier = headers.get("x-ratelimit-tier", "")
            self.reset = headers.get("x-ratelimit-reset", "")

    def as_dict(self):
        return {"calls_this_run": self.used, "remaining": self.remaining, "limit": self.limit,
                "tier": self.tier, "reset": self.reset}


def call(tool, args, budget, http=request):
    if not budget.allows():
        return None, {"source_url": f"{GATEWAY}/{tool}", "http_status": 0, "error": "budget: call not made"}
    resp = http(f"{GATEWAY}/{tool}", data=json.dumps(args).encode(), headers={"Content-Type": "application/json"})
    budget.update(resp.headers)
    meta = {"source_url": f"{GATEWAY}/{tool}", "http_status": resp.status, "error": resp.error,
            "elapsed_s": round(resp.elapsed, 3), "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if not resp.ok:
        meta["error"] = meta["error"] or resp.body[:200].decode("utf-8", "replace")
        return None, meta
    try:
        return resp.json(), meta
    except ValueError as exc:
        meta["error"] = f"parse: {exc}"
        return None, meta


def normalise_grid(payload):
    """Pipeworx gse_grid_at / gse_grid_now -> normalised actual record."""
    stamp = datetime.strptime(payload["export_time_tbilisi"], "%d.%m.%Y %H:%M:%S")
    values = []
    for block in payload.get("blocks", []):
        for v in block.get("values", []):
            values.append({"block": (v.get("block") or block.get("block") or "").strip(),
                           "b1": (v.get("b1") or "").strip(), "b2": (v.get("b2") or "").strip(),
                           "b3": (v.get("b3") or "").strip(), "el": v.get("element", ""),
                           "interval": v.get("interval", ""), "value": float(v["value"]),
                           "quality": (v.get("quality") or "").strip()})
    return {"slot": stamp.strftime("%Y-%m-%dT%H:%M"), "export_time": payload["export_time_tbilisi"],
            "values": values, "claimed_unit": payload.get("unit", ""), "upstream_url": payload.get("source_url", "")}


def normalise_forecast(payload):
    rows, daily = {}, {}
    for row in payload.get("rows", []):
        label = row["label"].strip()
        hourly = sorted(row["hourly"], key=lambda h: h["hour"])
        if [h["hour"] for h in hourly] != list(range(1, 25)):
            raise ValueError(f"Forecast row {label} does not have hours 1-24")
        rows[label] = [float(h.get("mwh")) for h in hourly]
        daily[label] = float(row.get("daily_total_mwh"))
    return {"date": payload["date"], "rows": rows, "daily": daily, "claimed_unit": payload.get("unit", "")}


def grid_at(slot_key, budget, http=request):
    """slot_key: 'YYYY-MM-DDTHH:MM' Tbilisi."""
    payload, meta = call("gse_grid_at", {"timestamp": slot_key.replace("T", " ")}, budget, http)
    if payload is None:
        return None, meta
    try:
        return normalise_grid(payload), meta
    except (KeyError, ValueError, TypeError) as exc:
        meta["error"] = f"normalise: {exc}"
        return None, meta


def grid_now(budget, http=request):
    payload, meta = call("gse_grid_now", {"max_lookback_slots": 20}, budget, http)
    if payload is None:
        return None, meta
    try:
        return normalise_grid(payload), meta
    except (KeyError, ValueError, TypeError) as exc:
        meta["error"] = f"normalise: {exc}"
        return None, meta


def forecast(day, budget, http=request):
    payload, meta = call("gse_demand_forecast", {"date": day.isoformat()}, budget, http)
    if payload is None:
        return None, meta
    try:
        return normalise_forecast(payload), meta
    except (KeyError, ValueError, TypeError) as exc:
        meta["error"] = f"normalise: {exc}"
        return None, meta
