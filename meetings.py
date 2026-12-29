"""
Public meetings page: when each Delaware County municipality's governing
body meets.

Routes:
  GET /meetings/   upcoming dates for all 49 municipalities

The schedule lives in data/meetings.json and is edited by hand (re-check it
each January against the county's Municipal Officials Directory and the
towns' own notices). Each body has recurring rules such as "2nd Monday";
this module turns them into calendar dates. Nothing is guessed: dates from a
general pattern are labelled "expected", and only a body whose own published
schedule was checked (status "confirmed", up to `confirmed_through`) shows
dates without that label.
"""
import calendar
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from html import escape

from flask import Blueprint, Response, jsonify, request
from flask_login import current_user

from stats import _to_eastern
from towns import _page

meetings_bp = Blueprint("meetings", __name__)

_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "meetings.json")
_loaded = None
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ORDINALS = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
STATUS = {
    "confirmed": ("Checked against the town's 2026 schedule", "ok"),
    "listed": ("County directory", "part"),
    "unverified": ("Not verified", "no"),
}
SOON_DAYS = 7


def load():
    global _loaded
    if _loaded is None:
        with open(_DATA, encoding="utf-8") as f:
            _loaded = json.load(f)
    return _loaded


_ov = {"rows": {}, "at": 0.0}


def _overrides():
    """{town: MeetingSchedule row as a dict} from the sync job, cached for 10 minutes.
    Any database trouble means no overrides: the page then uses the JSON file as-is."""
    if time.time() - _ov["at"] > 600:
        rows = {}
        try:
            from models import MeetingSchedule, db
            for r in MeetingSchedule.query.all():
                rows[r.town] = {"status": r.status, "rules": json.loads(r.rules_json) if r.rules_json else None,
                                "at": r.refreshed_at}
        except Exception:
            try:
                from models import db
                db.session.rollback()
            except Exception:
                pass
        _ov["rows"], _ov["at"] = rows, time.time()
    return _ov["rows"]


def effective_bodies():
    """The JSON schedule with the sync job's findings laid over it."""
    ov = _overrides()
    out = []
    for b in load()["bodies"]:
        o = ov.get(b["town"])
        if o:
            b = dict(b)
            when = o["at"].strftime("%B ") + str(o["at"].day) + o["at"].strftime(", %Y") if o.get("at") else "recently"
            if o["status"] == "updated" and o["rules"]:
                b.update(rules=o["rules"], status="listed", text_rules=[], skip_months=[])
                b.pop("confirmed_through", None)
                b["notes"] = (f"Updated automatically from the county directory on {when}. Special cases such as "
                              f"holiday changes are not reflected.")
            elif o["status"] == "changed":
                b["changed"] = True
                b["notes"] = ((b.get("notes") or "") + f" The county directory's wording for this town changed "
                              f"(noticed {when}) and we couldn't read it automatically. The dates below follow the "
                              f"previous schedule.").strip()
        out.append(b)
    return out


def anchor(town):
    return re.sub(r"[^a-z0-9]+", "-", town.lower()).strip("-")


def town_names():
    return {b["town"] for b in load()["bodies"]}


def nth_weekday(year, month, nth, weekday):
    """Date of the nth given weekday in a month, or None if there isn't one."""
    first = date(year, month, 1)
    day = 1 + (weekday - first.weekday()) % 7 + 7 * (nth - 1)
    if day > calendar.monthrange(year, month)[1]:
        return None
    return date(year, month, day)


def upcoming(rule, today, skip_months=(), count=2, months_ahead=14, until=None):
    """The next `count` dates for a rule from `today` on (or all up to `until`)."""
    out = []
    y, m = today.year, today.month
    for _ in range(months_ahead):
        if m not in skip_months:
            nth = int(rule.get("month_nth", {}).get(str(m), rule["nth"]))
            d = nth_weekday(y, m, nth, rule["weekday"])
            if d is not None:
                d += timedelta(days=rule.get("offset_days", 0))
                if d >= today and (until is None or d <= until):
                    out.append(d)
        m += 1
        if m > 12:
            y, m = y + 1, 1
        if until is None and len(out) >= count:
            break
    out.sort()
    return out if until else out[:count]


def rule_pattern(rule):
    if rule.get("pattern"):
        return rule["pattern"]
    return f"{ORDINALS[rule['nth']]} {WEEKDAYS[rule['weekday']]} of the month"


def _fmt(d):
    return f"{d.strftime('%a')} {d.strftime('%b')} {d.day}, {d.year}"


def today_et():
    return _to_eastern(datetime.now(timezone.utc)).date()


def _confirmed(b, d):
    through = b.get("confirmed_through")
    return b.get("status") == "confirmed" and (through is None or d <= date.fromisoformat(through))


def _exp(b, d):
    return "" if _confirmed(b, d) else ' <span class="exp">expected</span>'


def soon(today, days=SOON_DAYS):
    """Every calculated meeting in the next `days` days, soonest first."""
    until = today + timedelta(days=days)
    rows = []
    for b in effective_bodies():
        for r in b.get("rules", []):
            for d in upcoming(r, today, b.get("skip_months", ()), until=until):
                rows.append((d, b, r))
    rows.sort(key=lambda x: (x[0], x[1]["town"]))
    return rows


def next_meetings(b, today, n=3):
    """The next n calculated meetings for one body: (date, label, time, expected)."""
    rows = []
    for r in b.get("rules", []):
        for d in upcoming(r, today, b.get("skip_months", ()), count=n):
            rows.append((d, r["label"], r.get("time"), not _confirmed(b, d)))
    rows.sort(key=lambda x: x[0])
    return rows[:n]


def _mine_card(b, today):
    nxt = next_meetings(b, today)
    if nxt:
        items = "".join(f"<li>{escape(_fmt(d))} &middot; {escape(l)} &middot; {escape(t or 'time not listed')}"
                        f"{' <span class=exp>expected</span>' if e else ''}</li>" for d, l, t, e in nxt)
        body = f"<ul>{items}</ul>"
    else:
        body = "<p class='sm'>No dates are calculated for this town. See its entry below.</p>"
    return (f'<section class="mine"><h2>Your town: {escape(b["town"])}</h2>{body}'
            f'<p class="sm"><a href="#{anchor(b["town"])}">Full schedule and details</a> &middot; '
            f'change your town in Settings on the <a href="/">home page</a></p></section>')


def _card(b, today):
    label, cls = STATUS.get(b["status"], STATUS["unverified"])
    if b.get("changed"):
        label, cls = "Possibly changed", "chg"
    rows = []
    for r in b.get("rules", []):
        dates = upcoming(r, today, b.get("skip_months", ()))
        when = "<br>".join(f"{escape(_fmt(d))}{_exp(b, d)}" for d in dates) or "Check with the town"
        time = r.get("time") or "time not listed"
        rows.append(f"<tr><td><strong>{escape(r['label'])}</strong><br><span class='sm'>"
                    f"{escape(rule_pattern(r))} &middot; {escape(time)}</span></td><td>{when}</td></tr>")
    for t in b.get("text_rules", []):
        rows.append(f"<tr><td colspan='2'>{escape(t)} <span class='sm'>(no dates calculated)</span></td></tr>")
    table = f"<table><tbody>{''.join(rows)}</tbody></table>" if rows else ""
    info = []
    if b.get("location"):
        info.append(f"Where: {escape(b['location'])}")
    elif b.get("address"):
        info.append(f"Municipal office: {escape(b['address'])}")
    links = []
    if b.get("meetings_url"):
        links.append(f'<a href="{escape(b["meetings_url"])}" rel="noopener">Agendas and notices</a>')
    if b.get("website"):
        links.append(f'<a href="{escape(b["website"])}" rel="noopener">Town website</a>')
    src = (f'<a href="{escape(b["source_url"])}" rel="noopener">{escape(b["source_label"])}</a>'
           if b.get("source_url") else escape(b["source_label"]))
    links.append(f"Source: {src}")
    notes = f'<p class="note2">{escape(b["notes"])}</p>' if b.get("notes") else ""
    return (f'<section class="mt" id="{anchor(b["town"])}"><h2>{escape(b["town"])} '
            f'<span class="badge {cls}">{label}</span></h2>'
            f'<p class="sm">{escape(b["body"])}</p>{table}'
            f'{"".join(f"<p class=sm>{i}</p>" for i in info)}{notes}'
            f'<p class="sm">{" &middot; ".join(links)}</p></section>')


EXTRA_CSS = """<style>
.mt{margin:0 0 28px;scroll-margin-top:12px}.mt h2{margin-bottom:2px}.sm{font-size:14px;color:var(--soft);margin:2px 0 8px}
.note2{font-size:14px;margin:10px 0 4px}.badge{font-family:'Public Sans','Public Sans Fallback',system-ui,sans-serif;font-size:12px;font-weight:600;padding:2px 8px;border-radius:99px;vertical-align:middle;margin-left:6px;white-space:nowrap}
.badge.ok{background:#E3F1E6;color:#17552A}.badge.part{background:#EEF1F6;color:#34465E}.badge.no{background:#ECECEC;color:#555}.badge.chg{background:#FBF0D6;color:#7A5200}
.exp{font-size:12px;color:var(--soft);border:1px solid var(--border);border-radius:99px;padding:0 6px;margin-left:4px;white-space:nowrap}
.mine{background:var(--surface);border:1px solid var(--green);border-radius:10px;padding:4px 18px 12px;margin:18px 0}.mine h2{margin:12px 0 6px}.mine ul{margin:6px 0;padding-left:18px}.mt table td:first-child{width:55%}.jump{columns:3;column-gap:24px;padding-left:18px;font-size:15px}
@media(max-width:640px){.jump{columns:2}}
@media(max-width:480px){table{table-layout:fixed}th,td{padding:8px 6px;overflow-wrap:anywhere;font-size:14px}}
</style>"""


def render_page(today=None, my_town=None):
    today = today or today_et()
    data = load()
    bodies = sorted(effective_bodies(), key=lambda b: b["town"])
    soon_rows = "".join(
        f'<tr><td>{escape(_fmt(d))}{_exp(b, d)}</td><td><a href="#{anchor(b["town"])}">{escape(b["town"])}</a></td>'
        f'<td>{escape(r["label"])}</td><td>{escape(r.get("time") or "time not listed")}</td></tr>'
        for d, b, r in soon(today))
    mine = next((b for b in bodies if b["town"] == (my_town or "")), None)
    mine_html = (_mine_card(mine, today) if mine else
                 '<section class="mine"><h2>Your town</h2><p class="sm">Pick your town in Settings on the '
                 '<a href="/">home page</a> and its next meetings appear here first.</p></section>')
    soon_html = (f"<h2>In the next {SOON_DAYS} days</h2><table><thead><tr><th>Date</th><th>Town</th>"
                 f"<th>Meeting</th><th>Time</th></tr></thead><tbody>{soon_rows}</tbody></table>"
                 if soon_rows else "")
    jump = "".join(f'<li><a href="#{anchor(b["town"])}">{escape(b["town"])}</a></li>' for b in bodies)
    checked = date.fromisoformat(data["checked"])
    body = (f"<h1>Local government meetings</h1>"
            f'<p class="lede">When the governing board of each of Delaware County\'s 49 municipalities meets. '
            f"Dates are worked out from each town's regular schedule, so a date marked "
            f"<em>expected</em> follows the usual pattern and may be moved or cancelled. Check the town's "
            f"own notice before you go.</p>{mine_html}{soon_html}"
            f'<h2>All municipalities</h2><ul class="jump">{jump}</ul>'
            f'{"".join(_card(b, today) for b in bodies)}'
            f'<p class="note">Schedules were last reviewed by hand {checked.strftime("%B")} {checked.day}, {checked.year}, mainly from the '
            f"Delaware County Planning Department's Municipal Officials Directory, and are compared with the directory "
            f"every month. Planning commission, zoning and school board meetings are not listed yet. This is an unofficial summary, not a legal notice.</p>")
    return _page("Delaware County municipal meeting schedule · DelcoSpot",
                 "When council, commissioners and supervisors meet in all 49 Delaware County, PA municipalities, "
                 "with the next dates and links to each town.",
                 "/meetings/", body, current="/meetings/", extra_head=EXTRA_CSS, indexable=False)


def render_gate():
    """What a visitor who isn't signed in sees: a prompt, never the schedule."""
    body = ("<h1>Local government meetings</h1>"
            '<p class="lede">The meeting schedule for Delaware County\'s 49 municipalities is for DelcoSpot members. '
            "It is free: log in or create an account on the home page, then come back to this page.</p>"
            '<a class="cta" href="/">Log in or sign up</a>')
    return _page("Meeting schedule for members · DelcoSpot", "Members-only meeting schedule.",
                 "/meetings/", body, indexable=False)


@meetings_bp.get("/meetings/")
def meetings_page():
    # Registered accounts only. Guests aren't signed in on the server, so they get the prompt too.
    if current_user.is_authenticated:
        resp = Response(render_page(my_town=current_user.town), mimetype="text/html")
    else:
        resp = Response(render_gate(), mimetype="text/html")
    # Per-visitor content: never let a shared cache serve it to someone else.
    resp.headers["Cache-Control"] = "private, no-store"
    resp.headers["Vary"] = "Cookie"
    return resp


@meetings_bp.get("/api/meetings/town")
def my_town_meetings():
    """The signed-in member's town with its next meetings, for the home page's News card."""
    if not current_user.is_authenticated:
        return jsonify({"error": "Log in to see meetings."}), 401
    town = (request.args.get("town") or current_user.town or "").strip()
    b = next((x for x in effective_bodies() if x["town"].lower() == town.lower()), None)
    resp = jsonify({"town": town, "found": bool(b),
                    "website": (b or {}).get("website"), "anchor": anchor(b["town"]) if b else None,
                    "next": [{"date": _fmt(d), "label": l, "time": t, "expected": e}
                             for d, l, t, e in (next_meetings(b, today_et()) if b else [])]})
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
