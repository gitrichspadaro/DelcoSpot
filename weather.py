"""
Live weather for the header badge and the "More Delco resources" weather
link.

weather.com (The Weather Company/IBM) has no public, free, third-party API
-- same situation as Zillow/Redfin/Realtor.com elsewhere in this app, where
a named source turned out not to be usable and a real substitute was used
instead. This uses the National Weather Service API (api.weather.gov)
instead: free, no API key, official US government data, and it covers
Media, PA directly. The weather.com link itself is kept as the click-through
target since that's just a normal outbound link, not data reuse.

NWS requires every request to send a real User-Agent identifying the
application (they rate-limit/block the default urllib/requests UA), so this
is fetched server-side rather than directly from the browser -- browsers
don't let JS set a custom User-Agent anyway.

Responses are cached in memory for a few minutes so a burst of page loads
doesn't hammer api.weather.gov; "update every time user opens or refreshes
the page" is satisfied from the frontend's point of view (it always makes
a fresh request), the cache just avoids redundant upstream calls.

A station's newest reading often arrives incomplete (temperature but no
description), so several nearby stations are tried in order of distance. If
none reports the sky condition, the current hour of the NWS forecast is used.
The condition is None, never "Unknown", when nothing is available.
"""
import math
import time
from datetime import datetime, timedelta, timezone

import requests
from flask import Blueprint, jsonify

weather_bp = Blueprint("weather", __name__, url_prefix="/api")

# Media, PA (county seat of Delaware County).
_LAT, _LON = 39.9168, -75.3880

_HEADERS = {
    "User-Agent": "DelcoSpot (https://delcospot.com, contact: support@delcospot.com)",
    "Accept": "application/geo+json",
}

_CACHE_TTL_SECONDS = 600     # 10 minutes
_RETRY_SECONDS = 60          # after a failure, or a reading with no condition
_MAX_STALE_SECONDS = 7200    # never show a reading older than 2 hours as current
_STATIONS_TTL_SECONDS = 86400
_MAX_STATIONS = 5
_BUDGET_SECONDS = 15         # total time for one refresh; gunicorn stops a request at 30

_cache = {"data": None, "fetched_at": 0, "next_try": 0}
_place = {"stations": None, "hourly_url": None, "fetched_at": 0}


def _c_to_f(celsius):
    return round((celsius * 9 / 5) + 32)


def _get(url, deadline):
    left = deadline - time.monotonic()
    if left <= 0.5:
        raise TimeoutError("Weather refresh ran out of time.")
    resp = requests.get(url, headers=_HEADERS, timeout=min(5, left))
    resp.raise_for_status()
    return resp.json()


def _load_place(deadline):
    """Nearby station ids (closest first) and the hourly forecast address."""
    if _place["stations"] and time.time() - _place["fetched_at"] < _STATIONS_TTL_SECONDS:
        return
    props = _get(f"https://api.weather.gov/points/{_LAT},{_LON}", deadline)["properties"]
    _place["hourly_url"] = props.get("forecastHourly")
    features = _get(props["observationStations"], deadline)["features"]
    _place["stations"] = [f["properties"]["stationIdentifier"] for f in features][:_MAX_STATIONS]
    _place["fetched_at"] = time.time()


def _parse_time(text):
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def _condition_from(props):
    """The reading's own description, else one built from its present-weather codes."""
    text = (props.get("textDescription") or "").strip()
    if text and text.lower() != "unknown":
        return text
    for w in props.get("presentWeather") or []:
        name = (w.get("weather") or "").replace("_", " ").strip()
        if name and name != "unknown" and not w.get("inVicinity"):
            return " ".join(p for p in (w.get("intensity"), name) if p).capitalize()
    return None


def icon_for(condition):
    """Which picture suits a condition: storm, snow, rain, fog, wind, cloudy, partly, clear or None."""
    c = (condition or "").lower()
    if not c:
        return None

    def has(*words):
        return any(w in c for w in words)

    if "chance" in c:                 # forecast wording: it may not be falling now
        return "cloudy"
    if has("thunder", "tornado", "squall"):
        return "storm"
    if has("snow", "sleet", "ice", "freezing", "hail", "wintry", "flurries", "blizzard"):
        return "snow"
    if has("rain", "drizzle", "shower", "precipitation"):
        return "rain"
    if has("fog", "mist", "haze", "smoke", "dust", "sand", "ash"):
        return "fog"
    if has("partly", "few clouds", "mostly clear", "mostly sunny"):
        return "partly"
    if has("cloud", "overcast"):
        return "cloudy"
    if has("wind", "breezy", "blustery"):
        return "wind"
    if has("clear", "sunny", "fair"):
        return "clear"
    return None


def is_daytime(now=None):
    """Whether the sun is up in Media, from the standard solar position formula."""
    now = now or datetime.now(timezone.utc)
    hours = now.hour + now.minute / 60
    g = 2 * math.pi / 365 * (now.timetuple().tm_yday - 1 + (hours - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    hour_angle = math.radians((hours * 60 + eqtime + 4 * _LON) / 4 - 180)
    lat = math.radians(_LAT)
    elevation = math.asin(math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(hour_angle))
    return math.degrees(elevation) > -0.833


def _fetch_from_nws():
    deadline = time.monotonic() + _BUDGET_SECONDS
    now = datetime.now(timezone.utc)
    _load_place(deadline)
    if not _place["stations"]:
        raise RuntimeError("No observation stations returned for this point.")

    temp_c = condition = None
    source = "observed"
    for station in _place["stations"]:
        try:
            props = _get(f"https://api.weather.gov/stations/{station}/observations/latest", deadline)["properties"]
        except TimeoutError:
            break
        except Exception:
            continue
        taken = _parse_time(props.get("timestamp"))
        if taken is None or now - taken > timedelta(seconds=_MAX_STALE_SECONDS):
            continue
        if temp_c is None:
            temp_c = (props.get("temperature") or {}).get("value")
        condition = condition or _condition_from(props)
        if temp_c is not None and condition:
            break

    temp_f = _c_to_f(temp_c) if temp_c is not None else None
    if (temp_f is None or not condition) and _place["hourly_url"]:
        try:
            for p in _get(_place["hourly_url"], deadline)["properties"]["periods"]:
                start, end = _parse_time(p.get("startTime")), _parse_time(p.get("endTime"))
                if start and end and start <= now < end:
                    if temp_f is None:
                        temp_f = p.get("temperature")
                    if not condition:
                        condition, source = p.get("shortForecast") or None, "forecast"
                    break
        except Exception:
            pass

    if temp_f is None and not condition:
        raise RuntimeError("No current weather from any source.")
    return {"temp_f": temp_f, "condition": condition, "icon": icon_for(condition),
            "source": source, "location": "Media, PA"}


@weather_bp.get("/weather")
def get_weather():
    now = time.time()
    if now >= _cache["next_try"]:
        try:
            data = _fetch_from_nws()
            _cache.update(data=data, fetched_at=now,
                          next_try=now + (_CACHE_TTL_SECONDS if data["condition"] else _RETRY_SECONDS))
        except Exception:
            # Keep the last good reading for a while rather than breaking the page.
            _cache["next_try"] = now + _RETRY_SECONDS

    data = _cache["data"]
    if data is None or now - _cache["fetched_at"] > _MAX_STALE_SECONDS:
        data = {"temp_f": None, "condition": None, "icon": None, "source": None, "location": "Media, PA"}
    resp = jsonify(dict(data, is_day=is_daytime()))
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200
