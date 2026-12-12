"""Minimal HTTP client (stdlib only) returning status, headers and body; never raises
for HTTP errors, so callers can record failures as data."""
from dataclasses import dataclass, field
import json
import time
import urllib.error
import urllib.request

from src.live import USER_AGENT


@dataclass
class Response:
    url: str
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    error: str = ""
    elapsed: float = 0.0

    @property
    def ok(self):
        return self.status == 200 and not self.error

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def request(url, data=None, headers=None, timeout=20):
    start = time.monotonic()
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Response(url, resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(),
                            elapsed=time.monotonic() - start)
    except urllib.error.HTTPError as exc:
        return Response(url, exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read() or b"",
                        elapsed=time.monotonic() - start)
    except Exception as exc:  # network errors are data, not crashes
        return Response(url, 0, error=f"{type(exc).__name__}: {exc}", elapsed=time.monotonic() - start)
