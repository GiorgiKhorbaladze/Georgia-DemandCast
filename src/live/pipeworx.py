"""Channel B: Pipeworx gateway (reserve). Third-party relay of the same GSE files.

Tiers (pipeworx.io/docs/concepts/byo-keys, read 2026-12-06): anonymous 50 calls per
UTC day per IP; free account 200 per day with `Authorization: Bearer <token>` (GitHub
signup); paid is metered. A free account can also buy credits to continue past the cap.

Safety rules, in code:
- the token is read only from the PIPEWORX_TOKEN environment variable (in Actions it is
  filled from the repository secret PEPEWORK_KEY), sent only to the gateway, and never
  logged or stored. It is sent as `Authorization: Bearer`; if the gateway does not accept
  it (401/403 or tier "anonymous"), the next call uses `X-API-Key`, then anonymous;
- every call is budget-checked: the channel stops when the remaining allowance falls
  to RESERVE, so a run never reaches the daily cap and never spends credits;
- if a response carries no rate-limit headers (paid accounts get none) or names a tier
  outside FREE_TIERS, the channel stops for the rest of the run and says why.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os

from src.live.http import request

GATEWAY = "https://gateway.pipeworx.io/v1/tools"
CHANNEL = "pipeworx"
RESERVE = 5
TOKEN_ENV = "PIPEWORX_TOKEN"
FREE_TIERS = {"anonymous", "free", "byo", "byo_key", "byo-key"}  # all free per the docs; anything else stops
# Observed 2026-12-06: the gateway labels the owner's free account (GitHub sign-up, Bearer)
# as tier "oauth" with limit 200. Accepted only with rate-limit headers present (paid tiers
# get none) and a daily limit no higher than the documented free allowance.
FREE_IF_LIMITED = {"oauth"}
FREE_LIMIT_MAX = 200
AUTH_MODES = ("bearer", "x-api-key")  # free account token, or BYO key; both 200 calls per day


def token():
    value = os.environ.get(TOKEN_ENV, "").strip()
    return value or None


def redact(text):
    secret = token()
    text = str(text or "")
    return text.replace(secret, "***") if secret else text


class Budget:
    """Tracks the gateway's own rate-limit headers."""

    def __init__(self, max_calls):
        self.max_calls, self.used, self.remaining, self.limit, self.tier, self.reset = max_calls, 0, None, None, "", ""
        self.stopped = ""
        self.has_token = token() is not None
        self.auth_mode = AUTH_MODES[0] if self.has_token else "none"
        self.auth_ok = None  # True once the gateway answers with a non-anonymous tier
        self.auth_tried = []

    def allows(self):
        return (not self.stopped and self.used < self.max_calls
                and (self.remaining is None or self.remaining > RESERVE))

    def headers(self):
        secret = token()
        if not secret or self.auth_mode == "none":
            return {}
        return {"Authorization": f"Bearer {secret}"} if self.auth_mode == "bearer" else {"X-API-Key": secret}

    def check_auth(self, status):
        """With a token, an anonymous tier or 401/403 means this header form was not accepted:
        try the other documented form on the next call, then give up and run anonymously."""
        if not self.has_token or self.auth_mode == "none":
            return
        if self.auth_mode not in self.auth_tried:
            self.auth_tried.append(self.auth_mode)
        rejected = status in (401, 403) or self.tier == "anonymous"
        if not rejected and status and status < 400:
            self.auth_ok = True
            return
        if rejected:
            untried = [m for m in AUTH_MODES if m not in self.auth_tried]
            self.auth_ok = False
            self.auth_mode = untried[0] if untried else "none"

    def update(self, headers, status=200):
        self.used += 1
        if "x-ratelimit-remaining" in headers:
            self.remaining = int(headers["x-ratelimit-remaining"])
            self.limit = int(headers.get("x-ratelimit-limit", 0) or 0)
            self.tier = headers.get("x-ratelimit-tier", "")
            self.reset = headers.get("x-ratelimit-reset", "")
            free = self.tier in FREE_TIERS or (self.tier in FREE_IF_LIMITED and 0 < self.limit <= FREE_LIMIT_MAX)
            if self.tier and not free:
                self.stopped = f"tier '{self.tier}' (limit {self.limit}) is not a known free tier; channel stopped"
        elif status:  # a reply without rate-limit headers: possibly a metered account
            self.stopped = "no rate-limit headers in the reply (paid tiers get none); channel stopped"

    def as_dict(self):
        return {"calls_this_run": self.used, "remaining": self.remaining, "limit": self.limit, "tier": self.tier,
                "reset": self.reset, "token_configured": self.has_token, "auth_mode": self.auth_mode,
                "auth_accepted": self.auth_ok, "auth_tried": list(self.auth_tried), "stopped": self.stopped}


def call(tool, args, budget, http=request):
    if not budget.allows():
        return None, {"source_url": f"{GATEWAY}/{tool}", "http_status": 0,
                      "error": f"budget: call not made{' (' + budget.stopped + ')' if budget.stopped else ''}"}
    headers = {"Content-Type": "application/json", **budget.headers()}
    resp = http(f"{GATEWAY}/{tool}", data=json.dumps(args).encode(), headers=headers)
    budget.update(resp.headers, resp.status)
    budget.check_auth(resp.status)
    meta = {"source_url": f"{GATEWAY}/{tool}", "http_status": resp.status, "error": redact(resp.error),
            "elapsed_s": round(resp.elapsed, 3), "fetched_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if not resp.ok:
        meta["error"] = meta["error"] or redact(resp.body[:200].decode("utf-8", "replace"))
        return None, meta
    meta["payload"], meta["payload_sha256"] = resp.body, sha256(resp.body).hexdigest()
    try:
        return resp.json(), meta
    except ValueError as exc:
        meta["error"], meta["failure"] = f"parse: {exc}", "malformed"
        return None, meta


def _checked(normalised, meta, requested, field):
    """Return the record only if the key it states equals the requested key."""
    if requested is not None and normalised[field] != requested:
        meta["error"], meta["failure"], meta["observed_key"] = (
            f"identity: reply states {normalised[field]}, requested {requested}", "identity_mismatch", normalised[field])
        return None, meta
    return normalised, meta


def _normalise(payload, meta, fn, requested, field):
    if payload is None:
        return None, meta
    try:
        record = fn(payload)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        meta["error"], meta["failure"] = f"normalise: {exc}", "malformed"
        return None, meta
    return _checked(record, meta, requested, field)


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
    """slot_key: 'YYYY-MM-DDTHH:MM' Tbilisi. The reply's export time must equal it."""
    payload, meta = call("gse_grid_at", {"timestamp": slot_key.replace("T", " ")}, budget, http)
    return _normalise(payload, meta, normalise_grid, slot_key, "slot")


def grid_now(budget, http=request):
    payload, meta = call("gse_grid_now", {"max_lookback_slots": 20}, budget, http)
    return _normalise(payload, meta, normalise_grid, None, "slot")


def forecast(day, budget, http=request):
    """The reply's date must equal the requested day. Pipeworx may echo the request, so
    this guards against a wrong reply, not against a mislabelled GSE file."""
    payload, meta = call("gse_demand_forecast", {"date": day.isoformat()}, budget, http)
    return _normalise(payload, meta, normalise_forecast, day.isoformat(), "date")
