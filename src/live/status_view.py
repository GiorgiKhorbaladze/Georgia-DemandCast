"""Channel status for the dashboard: pure functions (testable) plus a Streamlit renderer."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from src.live import TBILISI

LABELS = {
    "title": ("მონაცემთა არხები", "Data channels"),
    "gse": ("A · სსე (ოფიციალური, პრიორიტეტული)", "A · GSE (official, primary)"),
    "pipeworx": ("B · Pipeworx (სარეზერვო, მესამე მხარე)", "B · Pipeworx (reserve, third party)"),
    "ok": ("მუშაობს", "OK"), "degraded": ("ნაწილობრივ", "Degraded"), "down": ("მიუწვდომელია", "Down"),
    "not used": ("არ გამოყენებულა", "Not used"),
    "stale": ("მოძველებული", "Stale"),
    "stale_note": ("სტატუსი მოძველებულია: ბოლო განახლება {age} წთ-ის წინ.", "Status is stale: last updated {age} min ago."),
    "last_success": ("ბოლო წარმატებული განახლება", "Last successful update"),
    "latest": ("ბოლო ფაქტობრივი სლოტი", "Latest actual slot"),
    "lag": ("ფაქტობრივი მონაცემების დაგვიანება", "Actual data lag"),
    "budget": ("დარჩენილი უფასო მოთხოვნები დღეს", "Free calls left today"),
    "missing": ("არხების სტატუსი ჯერ არ არის. გაუშვი python -m src.live.collect probe",
                "No channel status yet. Run python -m src.live.collect probe"),
    "never": ("არასდროს", "never"),
    "minutes": ("წთ", "min"),
    "note": ("დრო: თბილისი (UTC+4). ერთეული და ინტერვალის კონვენცია დაუდასტურებელია.",
             "Times: Tbilisi (UTC+4). Unit and interval convention UNCONFIRMED."),
}


def text(key, ka):
    return LABELS[key][0 if ka else 1]


def load_status(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def to_tbilisi(utc_text):
    if not utc_text:
        return ""
    moment = datetime.strptime(utc_text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return moment.astimezone(TBILISI).strftime("%Y-%m-%d %H:%M")


def lag_minutes(slot, now_utc=None):
    """Minutes between now and a Tbilisi slot label; None without a slot."""
    if not slot:
        return None
    now_utc = now_utc or datetime.now(timezone.utc)
    label = datetime.strptime(slot, "%Y-%m-%dT%H:%M").replace(tzinfo=TBILISI)
    return (now_utc - label) / timedelta(minutes=1)


STALE_STATUS_MINUTES = 30  # a status file older than this is not shown as OK
STALE_LAG_MINUTES = 15     # actual data older than this is not shown as OK


def status_age_minutes(status, now_utc=None):
    stamp = status.get("updated_utc", "")
    if not stamp:
        return None
    now_utc = now_utc or datetime.now(timezone.utc)
    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (now_utc - moment) / timedelta(minutes=1)


def effective_state(info, lag, age):
    """A cached OK is not kept green: an old status file, an unknown age or old data is 'stale'."""
    state = info.get("status", "down")
    if state not in ("ok", "degraded", "down", "not used", "stale"):
        state = "down"
    if state in ("ok", "degraded") and (age is None or age > STALE_STATUS_MINUTES
                                         or (lag is not None and lag > STALE_LAG_MINUTES)):
        return "stale"
    return state


def rows(status, ka, now_utc=None):
    """One dict per channel with display strings, in priority order."""
    out = []
    age = status_age_minutes(status, now_utc)
    for name in status.get("priority", ["gse", "pipeworx"]):
        info = status.get("channels", {}).get(name, {})
        lag = lag_minutes(info.get("latest_actual_slot", ""), now_utc)
        budget = info.get("budget") or {}
        state = effective_state(info, lag, age)
        out.append({
            "name": name,
            "channel": text(name, ka),
            "status": text(state, ka),
            "state": state,
            "last_success": to_tbilisi(info.get("last_success_utc", "")) or text("never", ka),
            "latest": info.get("latest_actual_slot", "").replace("T", " ") or "-",
            "lag": f"{lag:,.0f} {text('minutes', ka)}" if lag is not None else "-",
            "budget": f"{budget['remaining']}/{budget['limit']}" if budget.get("remaining") is not None else "-",
        })
    return out


def render(st, path, ka, public=False):
    """public=True: GSE channel only; the Pipeworx relay (rights not cleared) is owner-view only."""
    status = load_status(path)
    with st.sidebar.expander(text("title", ka), expanded=False):
        if status is None:
            st.info(text("missing", ka))
            return
        age = status_age_minutes(status)
        if age is None or age > STALE_STATUS_MINUTES:
            st.warning(text("stale_note", ka).format(age="?" if age is None else f"{age:,.0f}"))
        for row in rows(status, ka):
            if public and row["name"] != "gse":
                continue
            icon = {"ok": "🟢", "degraded": "🟡", "stale": "🟠"}.get(row["state"], "⚪" if row["state"] == "not used" else "🔴")
            st.markdown(f"**{icon} {row['channel']}** · {row['status']}")
            st.caption(f"{text('last_success', ka)}: {row['last_success']}  \n"
                       f"{text('latest', ka)}: {row['latest']}  \n{text('lag', ka)}: {row['lag']}"
                       + (f"  \n{text('budget', ka)}: {row['budget']}" if row["budget"] != "-" else ""))
        st.caption(text("note", ka))
