"""
Site usage: who opens which page, and how long they actively use it.

Routes:
  GET  /assets/usage.js        the small script every page loads
  POST /api/usage              called by that script; answers 204 with no body
  GET  /admin/usage/           the report, for admins only (everyone else gets a 404)
  GET  /admin/usage/export.csv every page view in the chosen period, admins only

Admins are the accounts whose email is listed in the ADMIN_EMAILS environment
variable (commas between several). Signup does not verify emails, so only list
an address that ALREADY has an account; otherwise a stranger could register it.

What is stored, one row per page view: the page, when it was opened, seconds of
active time, the member's account if signed in, and a random visit number that
lasts until the browser tab closes. No IP address, browser details, search text
or web address extras (such as ?town=) are stored.

Active time counts only while the tab is in front and the person has moved,
typed, tapped or scrolled in the last 60 seconds.
"""
import csv
import io
import os
import re
from datetime import datetime, timedelta, timezone
from html import escape

from flask import Blueprint, Response, abort, request, send_from_directory
from flask_login import current_user
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError

from extensions import limiter
from models import PageView, User, db

usage_bp = Blueprint("usage", __name__)

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend", "assets")
ID_RE = re.compile(r"^[a-z0-9]{16,40}$")
TOWN_RE = re.compile(r"^/town/([a-z0-9-]{1,80})/$")
BOT_RE = re.compile(r"bot|crawl|spider|slurp|headless|lighthouse|preview", re.I)
MAX_SECONDS = 12 * 3600
RECENT_ROWS = 100

# What the script may send -> the page name stored. The first four are sections
# of the home page, which share one web address.
PAGES = {
    "home": "home", "dispatch": "dispatch", "news": "news", "chat": "chat",
    "/map/": "map", "/ride/": "ride", "/stats/": "stats", "/meetings/": "meetings",
    "/town/": "towns", "/travel/": "travel",
}
# Signed-out visitors to these see a "log in" page instead, so count it apart.
MEMBERS_ONLY = {"ride", "stats", "meetings"}
LABELS = {
    "home": "Home", "dispatch": "Emergency Services Activity", "news": "News", "chat": "Chat",
    "map": "Map", "ride": "Delco Bike Game", "stats": "Stats", "meetings": "Meetings",
    "towns": "Towns (list)", "travel": "Travel",
}
PERIODS = [("all", "All time", None), ("90", "90 days", 90), ("30", "30 days", 30),
           ("7", "7 days", 7), ("1", "24 hours", 1)]


def is_admin(user):
    listed = {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()}
    return bool(user.is_authenticated and user.email.lower() in listed)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)  # stored as naive UTC, like the other tables


def _page_name(sent, signed_in):
    name = PAGES.get(sent)
    if name is None:
        match = TOWN_RE.match(sent)
        if not match:
            return None
        from towns import cached_towns
        return f"town:{match.group(1)}" if match.group(1) in cached_towns() else None
    return f"{name}:gate" if name in MEMBERS_ONLY and not signed_in else name


def label(page):
    if page.startswith("town:"):
        return "Town: " + page[5:].replace("-", " ").title()
    if page.endswith(":gate"):
        return LABELS.get(page[:-5], page[:-5]) + " (log in page, signed out)"
    return LABELS.get(page, page)


# ---------- Recording ----------

@usage_bp.get("/assets/usage.js")
def usage_js():
    response = send_from_directory(ASSETS, "usage.js")
    response.headers["Cache-Control"] = "no-cache"
    return response


@usage_bp.post("/api/usage")
@limiter.limit("240 per minute")
def record():
    done = ("", 204)
    if request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        return done
    if (request.content_length or 0) > 1000 or BOT_RE.search(request.headers.get("User-Agent", "")):
        return done
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return done
    view_id, visit_id, sent, seconds = (data.get(k) for k in ("view", "visit", "page", "seconds"))
    if not all(isinstance(v, str) for v in (view_id, visit_id, sent)) or type(seconds) is not int:
        return done
    if not ID_RE.match(view_id) or not ID_RE.match(visit_id) or seconds < 0:
        return done

    user_id = current_user.id if current_user.is_authenticated else None
    if _update(view_id, user_id, seconds):
        return done
    page = _page_name(sent, user_id is not None)
    if page is None:
        return done
    seconds = min(seconds, 60)
    db.session.add(PageView(view_id=view_id, visit_id=visit_id, user_id=user_id, page=page,
                            started_at=_now() - timedelta(seconds=seconds), active_seconds=seconds))
    try:
        db.session.commit()
    except IntegrityError:  # another request for the same view got there first
        db.session.rollback()
        _update(view_id, user_id, seconds)
    return done


def _update(view_id, user_id, seconds):
    """Returns False only when this view has no row yet."""
    row = PageView.query.filter_by(view_id=view_id).first()
    if row is None:
        return False
    # After a log out (or a different log in) on the same page, leave the first
    # member's time alone rather than add someone else's to it.
    if row.user_id is not None and row.user_id != user_id:
        return True
    row.user_id = user_id
    # Nobody can be active for longer than the page has been open.
    open_for = int((_now() - row.started_at).total_seconds()) + 5
    row.active_seconds = max(row.active_seconds, min(seconds, open_for, MAX_SECONDS))
    db.session.commit()
    return True


# ---------- Report ----------

def _duration(seconds):
    seconds = int(round(seconds or 0))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600:,}h {seconds % 3600 // 60:02d}m"


def _when(dt):
    from user_report import EASTERN
    if dt is None:
        return ""
    return dt.replace(tzinfo=timezone.utc).astimezone(EASTERN).strftime("%b %d, %Y %I:%M %p")


def _filters():
    """(period key, hide admins?, member or None, list of query conditions)"""
    key = request.args.get("period", "all")
    days = {k: d for k, _, d in PERIODS}
    if key not in days:
        key = "all"
    hide = request.args.get("mine") == "0"
    conditions = []
    if days[key]:
        conditions.append(PageView.started_at >= _now() - timedelta(days=days[key]))
    if hide:
        admin_ids = [u.id for u in User.query.all() if is_admin(u)]
        conditions.append(db.or_(PageView.user_id.is_(None), PageView.user_id.notin_(admin_ids)))
    member = None
    if request.args.get("member"):
        member = db.session.get(User, request.args.get("member", type=int) or 0)
        if member is None:
            abort(404)
        conditions.append(PageView.user_id == member.id)
    return key, hide, member, conditions


def _private(resp):
    resp.headers["Cache-Control"] = "private, no-store"
    resp.headers["Vary"] = "Cookie"
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp


def _table(headers, rows, text_columns):
    """Cells are ready-made HTML; the first `text_columns` are left-aligned."""
    def cells(tag, values):
        return "".join(f'<{tag}{"" if i < text_columns else " class=n"}>{v}</{tag}>' for i, v in enumerate(values))
    body = "".join(f"<tr>{cells('td', r)}</tr>" for r in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}">Nothing recorded in this period yet.</td></tr>'
    return f'<div class="scroll"><table><thead><tr>{cells("th", headers)}</tr></thead><tbody>{body}</tbody></table></div>'


CSS = """<style>.wrap{max-width:1080px!important}.scroll{overflow-x:auto}td,th{white-space:nowrap}
.pick{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}.pick a{padding:6px 12px;border:1px solid var(--border);
border-radius:8px;background:var(--surface);text-decoration:none;font-size:15px}
.pick a[aria-current]{background:var(--green);border-color:var(--green);color:#fff}</style>
"""


@usage_bp.get("/admin/usage/")
def report():
    if not is_admin(current_user):
        abort(404)
    from towns import _page
    key, hide, member, conditions = _filters()

    def url(path="", **change):
        args = {"period": key, "mine": "0" if hide else None, "member": member.id if member else None, **change}
        query = "&".join(f"{k}={v}" for k, v in args.items() if v is not None)
        return escape(f"/admin/usage/{path}?{query}")

    views = func.count(PageView.id)
    seconds = func.coalesce(func.sum(PageView.active_seconds), 0)
    members = func.count(func.distinct(PageView.user_id))
    guests = func.count(func.distinct(case((PageView.user_id.is_(None), PageView.visit_id))))

    total = db.session.query(views, seconds, members, guests).filter(*conditions).one()
    by_page = (db.session.query(PageView.page, views, members, guests, seconds)
               .filter(*conditions).group_by(PageView.page).order_by(views.desc(), PageView.page).all())
    recent = (db.session.query(PageView, User).outerjoin(User, User.id == PageView.user_id)
              .filter(*conditions).order_by(PageView.started_at.desc(), PageView.id.desc()).limit(RECENT_ROWS).all())

    def who(user):
        return f'<a href="{url(member=user.id)}">{escape(user.name)}</a>' if user else "Signed out"

    picks = "".join(f'<a href="{url(period=k)}"{" aria-current=true" if k == key else ""}>{name}</a>'
                    for k, name, _ in PERIODS)
    parts = []
    if member:
        parts.append(f'<p class="crumbs"><a href="{url(member=None)}">Site usage</a> &rsaquo; {escape(member.name)}</p>'
                     f"<h1>{escape(member.name)}</h1><p class=lede>{escape(member.email)}</p>")
    else:
        parts.append("<h1>Site usage</h1>")
    parts.append(f'<nav class="pick" aria-label="Period">{picks}</nav>')
    summary = f"<strong>{total[0]:,}</strong> page views and <strong>{_duration(total[1])}</strong> of active time"
    if not member:
        summary += (f", from <strong>{total[2]:,}</strong> signed-in member{'' if total[2] == 1 else 's'} and "
                    f"<strong>{total[3]:,}</strong> signed-out visit{'' if total[3] == 1 else 's'}")
    parts.append(f"<p>{summary}.</p>")
    toggle = "" if member else (f'<a href="{url(mine=None)}">Include admin visits</a> &middot; ' if hide
                                else f'<a href="{url(mine=0)}">Leave out admin visits</a> &middot; ')
    parts.append(f'<p>{toggle}<a href="{url("export.csv")}">Download as CSV</a></p>')

    parts.append("<h2>Pages, most viewed first</h2>")
    if member:
        parts.append(_table(["Page", "Views", "Active time", "Average per view"],
                            [(escape(label(p)), f"{v:,}", _duration(s), _duration(s / v)) for p, v, _, _, s in by_page], 1))
    else:
        parts.append(_table(["Page", "Views", "Members", "Signed-out visits", "Active time", "Average per view"],
                            [(escape(label(p)), f"{v:,}", f"{m:,}", f"{g:,}", _duration(s), _duration(s / v))
                             for p, v, m, g, s in by_page], 1))
        people = (db.session.query(User, views, seconds, func.max(PageView.started_at))
                  .join(PageView, PageView.user_id == User.id).filter(*conditions)
                  .group_by(User.id).order_by(seconds.desc(), User.id).all())
        parts.append("<h2>Members, most active first</h2>")
        parts.append(_table(["Member", "Email", "Last page opened (Eastern)", "Views", "Active time"],
                            [(who(u), escape(u.email), _when(last), f"{v:,}", _duration(s)) for u, v, s, last in people], 3))

    parts.append(f"<h2>Latest page views</h2><p class=note>The newest {RECENT_ROWS} at most. The CSV has them all.</p>")
    parts.append(_table(["Opened (Eastern)", "Who", "Page", "Active time"],
                        [(_when(v.started_at), who(u), escape(label(v.page)), _duration(v.active_seconds))
                         for v, u in recent], 3))
    parts.append('<p class="note">Active time counts only while the page is in front and the person has moved, typed, '
                 "tapped or scrolled in the last 60 seconds. A signed-out visit is one browser tab until it is closed, "
                 "so one person can make several.</p>")
    html = _page("Site usage · DelcoSpot", "Site usage report.", "/admin/usage/", "".join(parts), indexable=False)
    return _private(Response(html.replace("</head>", CSS + "</head>", 1), mimetype="text/html"))


@usage_bp.get("/admin/usage/export.csv")
def export():
    if not is_admin(current_user):
        abort(404)
    from user_report import EASTERN
    _, _, _, conditions = _filters()
    rows = (db.session.query(PageView, User).outerjoin(User, User.id == PageView.user_id)
            .filter(*conditions).order_by(PageView.started_at, PageView.id).all())

    def safe(text):  # a name like "=1+1" must not run as a spreadsheet formula
        return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text

    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow(["opened_et", "page", "active_seconds", "member_id", "name", "email", "visit"])
    for v, u in rows:
        opened = v.started_at.replace(tzinfo=timezone.utc).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        out.writerow([opened, label(v.page), v.active_seconds, u.id if u else "",
                      safe(u.name) if u else "", safe(u.email) if u else "", v.visit_id])
    resp = Response(buf.getvalue(), mimetype="text/csv")
    resp.headers["Content-Disposition"] = "attachment; filename=delcospot-usage.csv"
    return _private(resp)
