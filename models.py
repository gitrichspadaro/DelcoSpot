"""
Database models for DelcoSpot.

Kept intentionally simple for now: enough to store real users and real
incidents. Fields will grow as more of the site gets wired up to a real
backend (chat messages, listings, jobs, etc.).
"""
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class User(db.Model, UserMixin):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    # Chat moderation state. `chat_last_strike_at` lets the second-strike
    # check look back only 24 hours, matching the room rules shown to
    # users ("a second flag inside 24 hours issues a ban").
    chat_strikes = db.Column(db.Integer, nullable=False, default=0)
    chat_last_strike_at = db.Column(db.DateTime, nullable=True)
    chat_banned = db.Column(db.Boolean, nullable=False, default=False)
    # For testing the chat feature without tripping the real moderation --
    # set via `python chat_admin.py exempt <email>`. Not exposed anywhere
    # in the UI; this is a manual, deliberate flag for a specific account.
    chat_moderation_exempt = db.Column(db.Boolean, nullable=False, default=False)

    # The user's home municipality ("My town"), e.g. "Media Borough". Blank
    # until they pick one. Added Nov 2026; the column is created on startup
    # by ensure_user_town_column() in app.py.
    town = db.Column(db.String(80), nullable=True)

    def __repr__(self):
        return f"<User {self.email}>"


class ChatMessage(db.Model):
    __tablename__ = "chat_messages"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    # Snapshot the name at post time so a later name change doesn't rewrite
    # history, and so the room still works even if the user record changes.
    author_name = db.Column(db.String(120), nullable=False)
    text = db.Column(db.String(300), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), index=True)

    def __repr__(self):
        return f"<ChatMessage {self.id} by user {self.user_id}>"


class Venue(db.Model):
    __tablename__ = "venues"

    # Real venue directory, manually curated (matching the chat_admin.py
    # pattern) rather than pulled from an API: no free API covers small
    # local bars/clubs with any real accuracy, and Google Places would
    # need a billed API key. Add/edit/remove venues via venue_admin.py on
    # the Render Web Shell.
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    town = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(60), nullable=True)     # e.g. "Bar", "Brewery", "Club"
    blurb = db.Column(db.String(400), nullable=True)
    website_url = db.Column(db.String(500), nullable=True)
    instagram_url = db.Column(db.String(500), nullable=True)
    # Controls whether it shows on the site without deleting the row.
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def __repr__(self):
        return f"<Venue {self.name} ({self.town})>"


class Listing(db.Model):
    __tablename__ = "listings"

    # Real estate listings, manually curated -- same reasoning as Venue:
    # IDX/MLS feeds require a real estate license. Zillow, Redfin, and
    # Realtor.com are NOT valid sources for listing_url/source_label --
    # each one's Terms of Use restricts not just automated scraping but
    # displaying their listing data at all (even hand-typed), and limits
    # linking to their listing pages to real-estate-licensed sites, which
    # this isn't. listing_url should be the listing agent's/brokerage's
    # own page, an FSBO platform that allows link-outs, or similar.
    # Add/edit/remove via listing_admin.py on the Render Web Shell.
    id = db.Column(db.Integer, primary_key=True)
    address = db.Column(db.String(200), nullable=False)
    town = db.Column(db.String(120), nullable=False)
    price = db.Column(db.Integer, nullable=False)
    beds = db.Column(db.Integer, nullable=False)
    baths = db.Column(db.Float, nullable=False)
    sqft = db.Column(db.Integer, nullable=True)
    property_type = db.Column(db.String(40), nullable=False)   # Single, Twin, Row, Condo
    listing_url = db.Column(db.String(500), nullable=False)    # agent's/brokerage's own listing page
    source_label = db.Column(db.String(60), nullable=True)     # e.g. "Jane Doe Realty", "Listed by owner"
    # Controls whether it shows on the site without deleting the row.
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def __repr__(self):
        return f"<Listing {self.address} ({self.town})>"


class Incident(db.Model):
    __tablename__ = "incidents"

    id = db.Column(db.Integer, primary_key=True)

    # The county dispatch feed's own incident number (e.g. "F26070982").
    # Unique + indexed so the scraper can upsert: the same incident often
    # pages several units separately, and re-running the scraper on a
    # schedule will see the same incident again as it updates. This is
    # how we avoid creating duplicate rows.
    incident_number = db.Column(db.String(50), unique=True, index=True, nullable=True)

    incident_type = db.Column(db.String(120), nullable=False)
    # The raw feed has no priority field of its own, so this stays optional
    # until a real priority signal (e.g. keyword rules on `incident_type`)
    # gets built -- see the Parking Lot.
    priority = db.Column(db.String(20), nullable=True)         # High / Medium / Low
    # Likewise, the feed has no explicit "cleared" event, so every scraped
    # incident currently lands as "Active". Real status tracking (e.g. an
    # incident aging out after N hours of no updates) is a future step.
    status = db.Column(db.String(20), nullable=False, default="Active")  # Active / Cleared
    location = db.Column(db.String(255), nullable=False)
    town = db.Column(db.String(120), nullable=False, index=True)
    unit = db.Column(db.String(255))
    narrative = db.Column(db.Text)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    occurred_at = db.Column(db.DateTime, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                            onupdate=lambda: datetime.now(timezone.utc))

    def __repr__(self):
        return f"<Incident {self.incident_type} @ {self.town}>"


class PageView(db.Model):
    """One opening of one page (see usage.py for exactly what is recorded)."""
    __tablename__ = "page_views"

    id = db.Column(db.Integer, primary_key=True)
    # Made up by the browser for each view, so later updates find their row.
    view_id = db.Column(db.String(40), nullable=False, unique=True)
    # Random, and forgotten when the browser tab closes.
    visit_id = db.Column(db.String(40), nullable=False)
    # Blank for signed-out visitors.
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    page = db.Column(db.String(100), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False, index=True)  # naive UTC
    active_seconds = db.Column(db.Integer, nullable=False, default=0)


class MeetingSchedule(db.Model):
    """A meeting schedule the nightly/monthly sync found in the county directory
    that differs from data/meetings.json. One row per town; absence means the
    hand-curated rules in the JSON file apply.

    status "updated": rules_json holds new rules parsed from the directory.
    status "changed": the directory wording changed but could not be parsed, so
                      the page keeps the old rules and flags the town."""
    __tablename__ = "meeting_schedules"
    town = db.Column(db.String(80), primary_key=True)
    status = db.Column(db.String(16), nullable=False)
    directory_text = db.Column(db.Text, nullable=False, default="")
    rules_json = db.Column(db.Text, nullable=True)
    refreshed_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
