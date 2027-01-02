"""Hourly baseline issuance that does not depend on GitHub's sparse cron (gse-loop.yml, job `issue`).

    python -m src.live.loop_issue --loop-minutes 295 --interval 300

Runs beside the GSE collector in its own job and process (the collector stays free of model code).
Every `interval` seconds it checks the clock; it calls live_model.run once per hour at the first
poll from :08 (the previous hour is then complete) and once more in a reserved final slot
16:50-16:59 Tbilisi. live_model.run which issues rolling24 and, only inside D-1 08:00:00-17:00:00 Tbilisi, day_ahead.
live_model.run is idempotent (skips a horizon already issued for that cutoff or day) and serialised
by an advisory lock, so pg-sync running at the same time cannot double-issue. A failure is reported
by type only (never the DSN) and the next hour tries again; it never stops the collector.
"""
import argparse
import json
import sys
import time


READY_MINUTE = 8           # the previous hour is complete ~3-5 min after it ends (docs/Live-Channels.md)
FINAL = (16 * 60 + 50, 17 * 60)   # reserved last Day-Ahead attempt, 16:50:00-16:59:59 Tbilisi


def slot(t):
    """Attempt key for a UTC struct_time, or None (wait). Tbilisi = UTC+4, no DST. One attempt per
    hour once its first poll is at or after :08, plus one reserved final attempt per day in
    16:50-16:59 Tbilisi, so the 15:00-16:00 hour that completes ~16:05 is still used before 17:00.
    Nothing is ever attempted for a past decision time: live_model checks the window itself."""
    minutes = ((t.tm_hour + 4) % 24) * 60 + t.tm_min
    day = (t.tm_year, t.tm_yday + (1 if t.tm_hour + 4 >= 24 else 0))
    if FINAL[0] <= minutes < FINAL[1]:
        return day + ("final",)
    if t.tm_min < READY_MINUTE:
        return None
    return (t.tm_year, t.tm_yday, t.tm_hour)


class BaselineIssuer:
    def __init__(self, connect, run=None, now=None):
        self.connect, self.run, self.seen = connect, run, set()
        self.now = now or time.gmtime

    def __call__(self):
        key = slot(self.now())
        if key is None or key in self.seen:
            return None
        self.seen.add(key)                                      # one attempt per slot, success or not
        run = self.run
        if run is None:
            from src import live_model
            run = live_model.run
        try:
            conn = self.connect()
            try:
                ids = run(conn)
                conn.commit()
            finally:
                conn.close()
            return {"issued": len(ids)}
        except Exception as exc:
            return {"issue_error": type(exc).__name__}


def loop(minutes, interval, issuer, sleep=time.sleep, clock=time.monotonic):
    end, out = clock() + minutes * 60, []
    while True:
        started = clock()
        r = issuer()
        if r is not None:
            out.append(r)
            print(json.dumps(r), flush=True)
        if clock() + interval > end:
            return out
        sleep(max(0, interval - (clock() - started)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--loop-minutes", type=float, required=True)
    p.add_argument("--interval", type=int, default=300)
    a = p.parse_args(argv)
    from src.pgstore import connect
    out = loop(a.loop_minutes, a.interval, BaselineIssuer(connect))
    errors = sum(1 for r in out if "issue_error" in r)
    print(f"::notice title=Baseline issue loop::{len(out)} hourly attempts, {errors} failed")
    return 1 if out and errors == len(out) else 0


if __name__ == "__main__":
    sys.exit(main())
