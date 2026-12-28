"""
Delco Bike Game: a 3D bike ride through Media, for signed-in members.

Routes:
  GET /ride/         the game page (frontend/ride/index.html); registered users only
  GET /ride/<name>   the game's three script files; registered users only

Signed-out visitors get a short page with log in and sign up links instead.
The game itself is static and self-contained; it reads nothing from the site.
"""
import os

from flask import Blueprint, Response, abort, redirect, send_from_directory
from flask_login import current_user

ride_bp = Blueprint("ride", __name__)

RIDE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend", "ride")
RIDE_FILES = {"ride.js", "media-data.js", "textures.js", "people-data.js", "voices-data.js"}


def _gate_page():
    """Shown to anyone who isn't signed in. The links open the home page's
    log in or sign up window, which then returns here."""
    from towns import _page
    body = ("<h1>Delco Bike Game</h1>"
            '<p class="lede">Ride a bike through a 3D Media, PA. The game is for DelcoSpot members. '
            "It is free: log in or create an account to play.</p>"
            '<p><strong>Made for PC only.</strong> The game is designed for a desktop or laptop computer '
            "with a keyboard. It is not designed for phone or tablet browsers.</p>"
            '<a class="cta" href="/?ride=login">Log in to play</a> '
            '<a class="cta" href="/?ride=signup">Sign up free</a>')
    resp = Response(_page("Delco Bike Game for members · DelcoSpot", "A 3D bike ride through Media, PA, for DelcoSpot members.",
                          "/ride/", body, indexable=False), mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    resp.headers["Vary"] = "Cookie"
    return resp


@ride_bp.get("/ride")
def ride_redirect():
    # The page's relative script paths need the trailing slash.
    return redirect("/ride/", code=301)


@ride_bp.get("/ride/")
def ride_page():
    if not current_user.is_authenticated:
        return _gate_page()
    response = send_from_directory(RIDE_DIR, "index.html")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@ride_bp.get("/ride/<name>")
def ride_file(name):
    if name not in RIDE_FILES:
        abort(404)
    if not current_user.is_authenticated:
        abort(401)
    # "private" keeps shared caches from handing members' files to others.
    # "no-cache" lets the browser keep its copy (about 2.8 MB in all) but ask
    # whether it changed, so a new version of the game shows up at once.
    response = send_from_directory(RIDE_DIR, name)
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Vary"] = "Cookie"
    return response
