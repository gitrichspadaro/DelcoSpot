"""
Incident feed routes.

This is DelcoSpot's flagship feature: an organized, filterable view of
emergency dispatch activity across Delaware County. The core access rule
from the original site plan is enforced here, server-side:

  - Anonymous (not logged in) visitors can only see incidents from the
    last 24 hours.
  - Logged-in users can see full history.

On the static demo, this rule only existed in JavaScript (which anyone
could bypass by opening dev tools). Here, the check happens in the query
itself, so there's no way for a client to see more than it's allowed to
just by editing the page.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request
from flask_login import current_user

from models import Incident, db

incidents_bp = Blueprint("incidents", __name__, url_prefix="/api")

ANONYMOUS_WINDOW_HOURS = 24

# A county of 49 towns normally has fire or EMS calls every few minutes, so
# this long without one means the data has stopped arriving (the county feed or
# our own import), not that nothing is happening.
QUIET_FEED_HOURS = float(os.environ.get("QUIET_FEED_HOURS", "3"))


def feed_status(now=None):
    """When the newest call happened, and whether the feed has gone quiet.

    Looks at all calls, not just the visitor's 24-hour window: after a long
    outage that window is empty and the date would otherwise be lost. Only the
    time is exposed, never anything about an older call.
    """
    latest = db.session.query(db.func.max(Incident.occurred_at)).scalar()
    if latest is None:
        return {"latest_at": None, "quiet": False}
    if latest.tzinfo:
        latest = latest.astimezone(timezone.utc).replace(tzinfo=None)
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return {"latest_at": latest.isoformat(timespec="seconds") + "Z",
            "quiet": now - latest > timedelta(hours=QUIET_FEED_HOURS)}


def quiet_notice(status):
    """The banner sentence for server-rendered pages, or "" when calls are arriving."""
    if not status["quiet"]:
        return ""
    at = datetime.fromisoformat(status["latest_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    when = f"{at:%a, %b} {at.day}, {at.hour % 12 or 12}:{at:%M %p}"
    return (f"Dispatch data has not updated since {when} Eastern. The data feed may be interrupted. "
            "This does not mean there are no emergencies. In an emergency, call 911.")


@incidents_bp.get("/feed-status")
def get_feed_status():
    response = jsonify(feed_status())
    response.headers["Cache-Control"] = "no-store"
    return response


# The county feed has no priority or severity field, so instead of guessing
# one we show which service responded (Fire / EMS). That comes from the
# county's own call type, falling back to the kind of units dispatched.
#
# There is no "Police" branch here on purpose: the feed behind this
# (api.delcodispat.ch) only ever carries Fire and EMS dispatch calls --
# confirmed by sampling it directly, not an assumption. PA county CAD feeds
# generally don't publish police dispatch at all (unlike fire/EMS, which
# municipalities commonly broadcast), since it can tip off suspects or
# reveal officer locations during active calls. If police incidents are
# ever added, they'll have to come from a different, manually-curated
# source (e.g. a police_admin.py CLI fed from press releases/township
# social media, matching the venue_admin.py/listing_admin.py pattern) --
# not from this feed, which will never contain them.
EMS_TYPE_WORDS = ("EMS", "ALS", "BLS", "MEDICAL", "AMBULANCE", "CARDIAC", "OVERDOSE")
FIRE_TYPE_WORDS = ("FIRE", "ALARM", "SMOKE", "GAS", "HAZMAT", "HAZ MAT", "RESCUE",
                   "WIRES", "WIRE", "EXPLOSION", "CO", "CARBON MONOXIDE", "ODOR",
                   "ELEVATOR", "FD")
EMS_UNIT_WORDS = ("MEDIC", "AMBULANCE", "MICU", "EMS", "BLS", "ALS")
FIRE_UNIT_WORDS = ("COMPANY", "ENGINE", "LADDER", "TRUCK", "SQUAD", "RESCUE", "TOWER",
                   "CHIEF", "FIRE", "TANKER", "BRUSH", "QUINT")


def _has_word(text, words):
    """True if any of `words` appears in `text` as a whole word, so "ALS"
    matches "ALS-EMS FALL" but not "FALSE ALARM"."""
    return any(re.search(r"\b" + re.escape(word) + r"\b", text) for word in words)


def classify_service(incident_type, unit):
    call = (incident_type or "").upper().replace("-", " ")
    # "ALS-EMS ...", "BLS-EMS ..." -- the county's own EMS call codes.
    if _has_word(call, EMS_TYPE_WORDS):
        return "EMS"
    if _has_word(call, FIRE_TYPE_WORDS):
        return "Fire"

    units = (unit or "").upper()
    if _has_word(units, FIRE_UNIT_WORDS):
        return "Fire"
    if _has_word(units, EMS_UNIT_WORDS):
        return "EMS"
    return "Other"


def _serialize(incident):
    return {
        "id": incident.id,
        "incident_number": incident.incident_number,
        "incident_type": incident.incident_type,
        "service": classify_service(incident.incident_type, incident.unit),
        "status": incident.status,
        "location": incident.location,
        "town": incident.town,
        "unit": incident.unit,
        "narrative": incident.narrative,
        "latitude": incident.latitude,
        "longitude": incident.longitude,
        # occurred_at is stored as a naive UTC datetime (see scraper.py), so
        # isoformat() alone would omit the timezone and let a browser
        # misread it as local time. Appending "Z" makes the UTC explicit.
        "occurred_at": incident.occurred_at.isoformat() + "Z",
    }


@incidents_bp.get("/incidents")
def get_incidents():
    query = Incident.query

    # This is the real access-control check the original demo faked in
    # JS. It runs here regardless of what the client sends, so an
    # anonymous request can never pull more than 24 hours of data.
    is_full_access = current_user.is_authenticated
    if not is_full_access:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=ANONYMOUS_WINDOW_HOURS)
        query = query.filter(Incident.occurred_at >= cutoff)

    # Optional filters -- available to everyone, they just narrow within
    # whatever window the user is already allowed to see.
    town = request.args.get("town")
    if town:
        query = query.filter(Incident.town.ilike(town))

    status = request.args.get("status")
    if status:
        query = query.filter(Incident.status.ilike(status))

    incidents = query.order_by(Incident.occurred_at.desc()).limit(500).all()

    return jsonify({
        "access": "full_history" if is_full_access else "last_24_hours",
        "count": len(incidents),
        "feed": feed_status(),
        "incidents": [_serialize(i) for i in incidents],
    }), 200
