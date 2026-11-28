"""
Public meetings page: when local governing bodies meet.

Routes:
  GET /meetings/   upcoming dates for each tracked body

The schedule lives in data/meetings.json and is edited by hand. Each body has
recurring rules (for example "2nd Monday"); this module turns them into the
next few calendar dates. Nothing here is guessed: a body whose pattern could
not be confirmed carries a status of "partial" or "unverified" and says so on
the page. Dates after a body's `confirmed_through` are labelled "expected".
"""
import calendar
import json
import os
from datetime import date, datetime, timedelta, timezone
from html import escape

from flask import Blueprint, Response

from stats import _to_eastern
from towns import _page, SITE

meetings_bp = Blueprint("meetings", __name__)

_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "meetings.json")
_loaded = None
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ORDINALS = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
STATUS = {
    "confirmed": ("Confirmed", "ok"),
    "partial": ("Partly confirmed", "part"),
    "unverified": ("Not verified", "no"),
}


def load():
    global _loaded
    if _loaded is None:
        with open(_DATA, encoding="utf-8") as f:
            _loaded = json.load(f)
    return _loaded


def nth_weekday(year, month, nth, weekday):
    """Date of the nth given weekday in a month, or None if there isn't one."""
    first = date(year, month, 1)
    day = 1 + (weekday - first.weekday()) % 7 + 7 * (nth - 1)
    if day > calendar.monthrange(year, month)[1]:
        return None
    return date(year, month, day)


def upcoming(rule, today, skip_months=(), count=2, months_ahead=14):
    out = []
    y, m = today.year, today.month
    for _ in range(months_ahead):
        if m not in skip_months:
            d = nth_weekday(y, m, rule["nth"], rule["weekday"])
            if d is not None:
                d += timedelta(days=rule.get("offset_days", 0))
                if d >= today:
                    out.append(d)
        m += 1
        if m > 12:
            y, m = y + 1, 1
        if len(out) >= count:
            break
    return sorted(out)[:count]


def rule_pattern(rule):
    s = f"{ORDINALS[rule['nth']]} {WEEKDAYS[rule['weekday']]} of the month"
    if rule.get("offset_days") == -6:
        s = f"The Thursday before the {s.replace(' of the month', '')}"
    return s


def _fmt(d):
    return f"{d.strftime('%a')} {d.strftime('%b')} {d.day}, {d.year}"


def today_et():
    return _to_eastern(datetime.now(timezone.utc)).date()


def _card(b, today):
    label, cls = STATUS.get(b["status"], STATUS["unverified"])
    through = date.fromisoformat(b["confirmed_through"]) if b.get("confirmed_through") else None
    rows = []
    for r in b.get("rules", []):
        dates = upcoming(r, today, b.get("skip_months", ()))
        cells = []
        for d in dates:
            tag = "" if (through and d <= through) else ' <span class="exp">expected</span>'
            cells.append(f"{escape(_fmt(d))}{tag}")
        when = "<br>".join(cells) if cells else "Check the source for dates"
        time = r.get("time") or "Time not confirmed"
        rows.append(f"<tr><td><strong>{escape(r['label'])}</strong><br><span class='sm'>"
                    f"{escape(rule_pattern(r))} &middot; {escape(time)}</span></td><td>{when}</td></tr>")
    for t in b.get("text_rules", []):
        rows.append(f"<tr><td colspan='2'>{escape(t)}</td></tr>")
    table = f"<table><tbody>{''.join(rows)}</tbody></table>" if rows else ""
    where = f"<p class='sm'>Where: {escape(b['location'])}</p>" if b.get("location") else ""
    if b.get("source_url"):
        src = f'<a href="{escape(b["source_url"])}" rel="noopener">{escape(b["source_label"])}</a>'
    else:
        src = escape(b["source_label"])
    return (f'<section class="mt"><h2>{escape(b["town"])} <span class="badge {cls}">{label}</span></h2>'
            f'<p class="sm">{escape(b["body"])}</p>{table}{where}'
            f'<p class="note2">{escape(b["notes"])}</p>'
            f'<p class="sm">Source: {src}</p></section>')


EXTRA_CSS = """<style>
.mt{margin:0 0 26px}.mt h2{margin-bottom:2px}.sm{font-size:14px;color:var(--soft);margin:2px 0 8px}
.note2{font-size:14px;margin:10px 0 4px}.badge{font-family:'Public Sans','Public Sans Fallback',system-ui,sans-serif;font-size:12px;font-weight:600;padding:2px 8px;border-radius:99px;vertical-align:middle;margin-left:6px}
.badge.ok{background:#E3F1E6;color:#17552A}.badge.part{background:#FBF0D6;color:#7A5200}.badge.no{background:#ECECEC;color:#555}
.exp{font-size:12px;color:var(--soft);border:1px solid var(--border);border-radius:99px;padding:0 6px;margin-left:4px}
.mt table td:first-child{width:55%}
</style>"""


def render_page(today=None):
    today = today or today_et()
    data = load()
    cards = "".join(_card(b, today) for b in data["bodies"])
    body = (f"<h1>Local government meetings</h1>"
            f'<p class="lede">When the governing boards of some of Delaware County\'s busiest towns meet. '
            f"Dates are worked out from each body's published schedule. Meetings are sometimes moved or "
            f"cancelled, so confirm with the municipality before you go.</p>{cards}"
            f'<p class="note">Last checked {escape(date.fromisoformat(data["checked"]).strftime("%B %d, %Y").replace(" 0", " "))}. '
            f"Not every town is listed yet. This is an unofficial summary and not a legal notice.</p>")
    return _page("Delaware County township meeting schedule · DelcoSpot",
                 "When township councils and boards of commissioners meet in Upper Darby, Haverford, Chester, "
                 "Ridley, Concord, Marple and Prospect Park, with the next dates and sources.",
                 "/meetings/", body, current="/meetings/", extra_head=EXTRA_CSS)


@meetings_bp.get("/meetings/")
def meetings_page():
    resp = Response(render_page(), mimetype="text/html")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp
