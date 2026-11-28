"""
Work out which Delaware County municipality a latitude/longitude falls in.

Used when the dispatch feed leaves the municipality blank but still gives
coordinates. Boundaries are US Census TIGER/Line county subdivisions
(public domain), simplified to about 3 metres, in data/delco_municipalities.json.
Names match the feed's style, e.g. "Darby Borough", "Upper Darby Township".

Pure Python (no GIS libraries): a bounding-box check, then a point-in-polygon
test for the few candidates. 49 shapes, so a lookup takes well under a millisecond.
"""
import json
import os
import re

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "delco_municipalities.json")
_shapes = None

# Exact coordinates that many unrelated calls share are dispatch defaults
# (a station or zone centre), not real incident locations. Looking them up
# would give every one of those calls the same wrong town. Found from the
# Nov 27, 2026 query of unresolved calls; extend as needed.
PLACEHOLDER_POINTS = {(40.0195, -75.3212), (39.9327, -75.3031)}


def _load():
    global _shapes
    if _shapes is None:
        with open(_PATH) as fh:
            _shapes = json.load(fh)["municipalities"]
    return _shapes


def _in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_polygon(x, y, rings):
    # First ring is the outline, any others are holes.
    if not _in_ring(x, y, rings[0]):
        return False
    return not any(_in_ring(x, y, hole) for hole in rings[1:])


def norm_name(name):
    """A comparison key that treats "Upper Darby Twp", "Upper Darby Township" and
    "UPPER DARBY TOWNSHIP" alike but keeps Chester City, Chester Township and
    Chester Heights Borough apart."""
    s = re.sub(r"\b(twp|township)\b\.?", "township", (name or "").lower())
    s = re.sub(r"\b(boro|borough)\b\.?", "borough", s)
    return re.sub(r"[^a-z]", "", s)


def municipality_names():
    """The 49 Delaware County municipality names, alphabetical."""
    return [shape["name"] for shape in _load()]


def is_placeholder(lat, lon):
    try:
        return (round(float(lat), 4), round(float(lon), 4)) in PLACEHOLDER_POINTS
    except (TypeError, ValueError):
        return False


def town_for(lat, lon):
    """Municipality name for a point, or None (outside the county, blank, zero,
    or one of the known default points)."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if lat == 0 or lon == 0 or is_placeholder(lat, lon):
        return None
    for shape in _load():
        x0, y0, x1, y1 = shape["bbox"]
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            continue
        for rings in shape["polygons"]:
            if _in_polygon(lon, lat, rings):
                return shape["name"]
    return None
