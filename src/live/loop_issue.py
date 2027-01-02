"""Hourly baseline issuance that does not depend on GitHub's sparse cron (gse-loop.yml, job `issue`).

    python -m src.live.loop_issue --loop-minutes 295 --interval 300

Runs beside the GSE collector in its own job and process (the collector stays free of model code).
Every `interval` seconds it checks the UTC clock hour; at most once per hour it calls
live_model.run, which issues rolling24 and, only inside D-1 08:00:00-17:00:00 Tbilisi, day_ahead.
live_model.run is idempotent (skips a horizon already issued for that cutoff or day) and serialised
by an advisory lock, so pg-sync running at the same time cannot double-issue. A failure is reported
by type only (never the DSN) and the next hour tries again; it never stops the collector.
"""
import argparse
import json
import sys
import time


class BaselineIssuer:
    def __init__(self, connect, run=None, now=None):
        self.connect, self.run, self.last_hour = connect, run, None
        self.now = now or time.gmtime

    def __call__(self):
        t = self.now()
        hour = (t.tm_year, t.tm_yday, t.tm_hour)
        if hour == self.last_hour:
            return None
        self.last_hour = hour                                   # one attempt per hour, success or not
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
