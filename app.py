"""
DelcoSpot API - minimal starting point.

This is intentionally small: a health check and a root route, just enough
to prove the pipeline (GitHub -> Render) works end to end. Real routes,
database models, and auth get added on top of this as the Implementation
Checklist items get built out.
"""
import os
import secrets
from flask import Flask, Response, abort, jsonify, redirect, send_from_directory
from flask_login import LoginManager
from werkzeug.middleware.proxy_fix import ProxyFix

import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration

from models import db, User, Incident
from extensions import limiter
from auth import auth_bp
from incidents import incidents_bp
from sports import sports_bp
from chat import chat_bp
from venues import venues_bp
from listings import listings_bp
from weather import weather_bp
from stats import stats_bp
from towns import towns_bp, indexable_slugs
from meetings import meetings_bp
from travel import travel_bp, health as travel_health

SENTRY_DSN = os.environ.get("SENTRY_DSN")

if SENTRY_DSN:
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[FlaskIntegration()],
        # Percentage of requests to trace for performance monitoring.
        # 1.0 = 100%; fine at this scale, dial down once there's real traffic.
        traces_sample_rate=1.0,
    )

login_manager = LoginManager()


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


@login_manager.unauthorized_handler
def unauthorized():
    # This is an API, not a page-based site (yet), so respond with JSON
    # instead of Flask-Login's default behavior of redirecting to a login page.
    return jsonify({"errors": {"auth": "Login required."}}), 401


def create_app():
    app = Flask(__name__)

    # Render puts the app behind a reverse proxy, so every request arrives
    # from Render's internal address unless we trust its X-Forwarded-For
    # header -- without this, get_remote_address() would see one IP for
    # every visitor and rate limit the whole site as a single client.
    # x_for=1 trusts exactly one hop, matching Render's setup.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # DATABASE_URL is read from the environment, never hardcoded, so the
    # real connection string never ends up in the code or in Git. Falls
    # back to a local SQLite file if it's not set, so the app still runs
    # for quick local testing without Postgres.
    database_url = os.environ.get("DATABASE_URL", "sqlite:///dev.db")
    # Some providers still hand out "postgres://" URLs; SQLAlchemy 1.4+
    # requires "postgresql://" instead, so rewrite it if needed.
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)
    # Be explicit about the driver so SQLAlchemy doesn't try to guess
    # between psycopg2 (what's actually installed, via psycopg2-binary)
    # and psycopg/psycopg3 (a different, separate package it might
    # otherwise auto-prefer and fail to find).
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg2://", 1)

    is_production = database_url != "sqlite:///dev.db"

    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}

    # SECRET_KEY signs the session cookie. Set a real, stable value via the
    # SECRET_KEY environment variable on Render -- otherwise a new random
    # key is generated on every restart, which silently logs everyone out
    # on each redeploy.
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # Secure cookies only work over HTTPS, which is fine on Render but would
    # block the session cookie during local http://localhost testing.
    app.config["SESSION_COOKIE_SECURE"] = is_production

    db.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)

    @app.errorhandler(404)
    def not_found(e):
        # API callers keep getting JSON; people get a page with a way home.
        from flask import request
        if request.path.startswith("/api/"):
            return jsonify({"errors": {"not_found": "Not found."}}), 404
        page = (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Page not found · DelcoSpot</title><meta name="robots" content="noindex">'
            '<link rel="icon" href="/favicon.ico" sizes="any">'
            '<style>body{margin:0;font-family:system-ui,sans-serif;background:#FAF8F4;color:#26302B;'
            'display:grid;place-items:center;min-height:100vh;text-align:center;padding:20px}'
            'a{color:#1D6B32;font-weight:600}</style></head><body><main>'
            '<h1>Page not found</h1><p>That page isn\'t on DelcoSpot.</p>'
            '<p><a href="/">Go to the home page</a> '
            '&middot; <a href="/map/">Map</a></p></main></body></html>'
        )
        return Response(page, status=404, mimetype="text/html")

    @app.errorhandler(429)
    def rate_limited(e):
        return jsonify({"errors": {"rate_limit": "Too many requests. Please wait and try again."}}), 429

    with app.app_context():
        # Creates the users/incidents tables if they don't exist yet.
        # Fine for this early stage; once the schema is stabilizing,
        # switch to Flask-Migrate for real migrations instead.
        db.create_all()
        ensure_user_town_column()

    app.register_blueprint(auth_bp)
    app.register_blueprint(incidents_bp)
    app.register_blueprint(sports_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(venues_bp)
    app.register_blueprint(listings_bp)
    app.register_blueprint(weather_bp)
    app.register_blueprint(stats_bp)
    app.register_blueprint(towns_bp)
    app.register_blueprint(meetings_bp)
    app.register_blueprint(travel_bp)

    # The frontend is a single self-contained HTML file (no build step),
    # served directly from this Flask app so the site and its API share
    # one origin -- no CORS setup needed, and the session cookie just works.
    frontend_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend")

    @app.get("/")
    def index():
        # no-cache: browsers must re-check with the server on every visit,
        # so a new deploy shows up immediately instead of an old cached copy.
        response = send_from_directory(frontend_dir, "index.html")
        response.headers["Cache-Control"] = "no-cache"
        return response

    # Delco 3D map: a separate self-contained page in frontend/map/.
    # /map redirects to /map/ so the page's relative paths (data/...) resolve.
    map_dir = os.path.join(frontend_dir, "map")

    @app.get("/map")
    def map_redirect():
        return redirect("/map/", code=301)

    @app.get("/map/")
    def map_page():
        response = send_from_directory(map_dir, "index.html")
        response.headers["Cache-Control"] = "no-cache"
        return response

    # Delco Bike Game: a separate self-contained page in frontend/ride/.
    # /ride redirects to /ride/ so the page's relative script paths resolve.
    ride_dir = os.path.join(frontend_dir, "ride")
    ride_files = {"ride.js", "media-data.js", "textures.js"}

    @app.get("/ride")
    def ride_redirect():
        return redirect("/ride/", code=301)

    @app.get("/ride/")
    def ride_page():
        response = send_from_directory(ride_dir, "index.html")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/ride/<name>")
    def ride_file(name):
        if name not in ride_files:
            abort(404)
        # no-cache: the browser keeps its copy (about 2.8 MB in all) but asks
        # whether it changed, so a new version of the game shows up at once.
        response = send_from_directory(ride_dir, name)
        response.headers["Cache-Control"] = "no-cache"
        return response

    # Icons and the social share image. Real files (not inline data) because
    # Google's favicon crawler and Facebook/X/iMessage previews need a URL.
    assets_dir = os.path.join(frontend_dir, "assets")
    asset_files = {"favicon.ico", "favicon.png", "apple-touch-icon.png", "icon-192.png", "og.png"}

    def _asset(name):
        response = send_from_directory(assets_dir, name)
        response.headers["Cache-Control"] = "public, max-age=604800"  # 1 week
        return response

    for _name in asset_files:
        app.add_url_rule(f"/{_name}", endpoint=f"asset_{_name}", view_func=lambda n=_name: _asset(n))

    # Self-hosted fonts: one stylesheet plus the two font files it points at.
    # The font files never change, so browsers may keep them for a year.
    @app.get("/assets/fonts.css")
    def fonts_css():
        response = send_from_directory(assets_dir, "fonts.css")
        response.headers["Cache-Control"] = "public, max-age=604800"
        return response

    @app.get("/assets/fonts/<name>")
    def font_file(name):
        if not name.endswith(".woff2"):
            return Response("Not found", status=404)
        response = send_from_directory(os.path.join(assets_dir, "fonts"), name)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

    @app.get("/map/data/<path:filename>")
    def map_data(filename):
        return send_from_directory(os.path.join(map_dir, "data"), filename)

    # SITE_URL lets this work correctly on Render preview/staging URLs too,
    # without hardcoding the production domain -- defaults to production
    # since that's what matters for actual search indexing.
    site_url = os.environ.get("SITE_URL", "https://www.delcospot.com").rstrip("/")

    @app.get("/robots.txt")
    def robots_txt():
        body = (
            "User-agent: *\n"
            "Allow: /\n"
            f"Sitemap: {site_url}/sitemap.xml\n"
        )
        return Response(body, mimetype="text/plain")

    @app.get("/sitemap.xml")
    def sitemap_xml():
        # The main site is a single-page app -- Dispatch/News/Chat are all sections
        # of the same document (#-routed client-side), not separate URLs
        # search engines can crawl independently, so there's exactly one
        # real page to list there, plus the separate 3D map page at /map/
        # and the bike game at /ride/.
        # Nightlife/Jobs/Real Estate are hidden from navigation until they
        # have real data, so nothing new to add for those.
        # lastmod: the home and map pages use their file dates (i.e. the last
        # deploy that changed them); stats are recomputed daily, so today.
        from datetime import date, datetime, timezone

        def _filedate(*parts):
            ts = os.path.getmtime(os.path.join(frontend_dir, *parts))
            return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()

        pages = [
            ("/", _filedate("index.html"), "hourly"),
            ("/map/", _filedate("map", "index.html"), "monthly"),
            ("/ride/", _filedate("ride", "index.html"), "monthly"),
            ("/town/", date.today().isoformat(), "daily"),
        ]
        from travel import PUBLIC as travel_public
        if travel_public:
            pages.append(("/travel/", date.today().isoformat(), "hourly"))
        # Only towns with enough calls to be worth indexing (see towns.py).
        # A database hiccup must never break the sitemap, so fall back to none.
        try:
            pages += [(f"/town/{s}/", date.today().isoformat(), "daily") for s in indexable_slugs()]
        except Exception:
            db.session.rollback()
        urls = "".join(
            f"<url><loc>{site_url}{path}</loc><lastmod>{mod}</lastmod><changefreq>{freq}</changefreq></url>"
            for path, mod, freq in pages
        )
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{urls}"
            "</urlset>"
        )
        return Response(body, mimetype="application/xml")

    @app.get("/api/status")
    def api_status():
        return jsonify({
            "service": "DelcoSpot API",
            "status": "ok",
            "message": "DelcoSpot backend is running. See /healthz for the health check endpoint.",
        })

    @app.get("/healthz")
    def healthz():
        # Render (or any uptime monitor) can poll this to confirm the
        # service is alive, including that the database connection works.
        try:
            db.session.execute(db.text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False
        status_code = 200 if db_ok else 503
        return jsonify({"status": "healthy" if db_ok else "database unreachable"}), status_code

    @app.get("/api/health")
    def api_health():
        # Detailed health for an uptime monitor or a quick look in a browser.
        # /healthz above stays as Render's own check (database only), so a
        # quiet dispatch feed can never make Render restart the service.
        # Returns 503 when the database is down or no incident has been
        # imported for HEALTH_FEED_STALE_HOURS (default 6). No user data here.
        from datetime import datetime, timedelta, timezone
        stale_hours = float(os.environ.get("HEALTH_FEED_STALE_HOURS", "6"))
        now = datetime.now(timezone.utc).replace(tzinfo=None)  # timestamps are stored as naive UTC
        out = {"checked_at": now.isoformat(timespec="seconds") + "Z", "database": "ok"}
        try:
            last_import = db.session.query(db.func.max(Incident.created_at)).scalar()
            last_occurred = db.session.query(db.func.max(Incident.occurred_at)).scalar()
            last_24h = Incident.query.filter(Incident.created_at >= now - timedelta(hours=24)).count()
        except Exception:
            db.session.rollback()
            out.update({"status": "unhealthy", "database": "unreachable"})
            return jsonify(out), 503

        def _naive(dt):
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt is not None and dt.tzinfo else dt

        last_import, last_occurred = _naive(last_import), _naive(last_occurred)
        age_min = round((now - last_import).total_seconds() / 60) if last_import else None
        stale = age_min is None or age_min > stale_hours * 60
        out.update({
            "status": "degraded" if stale else "healthy",
            "dispatch_feed": {
                "state": "stale" if stale else "fresh",
                "last_import_at": last_import.isoformat(timespec="seconds") + "Z" if last_import else None,
                "minutes_since_last_import": age_min,
                "latest_incident_at": last_occurred.isoformat(timespec="seconds") + "Z" if last_occurred else None,
                "incidents_imported_last_24h": last_24h,
                "stale_after_hours": stale_hours,
            },
            # Informational only: a SEPTA or PennDOT outage never changes the status code.
            "travel_feeds": travel_health(),
        })
        resp = jsonify(out)
        resp.headers["Cache-Control"] = "no-store"
        return resp, (503 if stale else 200)

    @app.get("/debug-sentry")
    def trigger_error():
        # Temporary route to confirm Sentry is actually receiving errors.
        # Safe to delete once you've seen one show up in the Sentry dashboard.
        1 / 0

    return app


def ensure_user_town_column():
    """Add users.town to an existing database if it isn't there yet.

    create_all() makes new tables but never adds columns to existing ones.
    This only ever adds the one column and never drops or changes data. It
    runs on every start, so a deploy needs no manual migration step. With
    several workers starting at once, more than one may try; the losers'
    "already exists" error is expected and ignored.
    """
    from sqlalchemy import inspect, text
    try:
        columns = {c["name"] for c in inspect(db.engine).get_columns("users")}
        if "town" not in columns:
            db.session.execute(text("ALTER TABLE users ADD COLUMN town VARCHAR(80)"))
            db.session.commit()
            print("added users.town")
    except Exception as exc:  # another worker added it first
        db.session.rollback()
        print(f"users.town check: {exc.__class__.__name__}")


app = create_app()

if __name__ == "__main__":
    # Render sets the PORT environment variable at runtime; default to
    # 5000 for local development.
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)


