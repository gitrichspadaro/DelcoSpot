"""
Signup report: total users, plus everyone who signed up in the last 24 hours.

Run by hand on the Render Web Shell:
    python user_report.py            # total + the last 24 hours (what the daily cron job runs)
    python user_report.py --all      # total + every account: id, name, email, town, signed up
    python user_report.py --csv      # the same list as CSV, to paste into a spreadsheet
Or on a schedule as a Render Cron Job (see render.yaml) -- the output lands
in that cron job's Logs tab each run. Needs the same DATABASE_URL
environment variable as delcospot-api; nothing is hardcoded here.
"""
import csv
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import create_app
from models import User

EASTERN = ZoneInfo("America/New_York")


def _as_utc(dt):
    # created_at is stored as a naive UTC datetime.
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _when(u):
    return _as_utc(u.created_at).astimezone(EASTERN).strftime("%Y-%m-%d %I:%M %p ET") if u.created_at else "unknown"


def run_all(as_csv=False):
    app = create_app()
    with app.app_context():
        users = User.query.order_by(User.created_at.asc(), User.id.asc()).all()
        if as_csv:
            out = csv.writer(sys.stdout)
            out.writerow(["id", "name", "email", "town", "signed_up_et"])
            for u in users:
                out.writerow([u.id, u.name, u.email, u.town or "", _when(u)])
            return
        print(f"Total users: {len(users)}")
        for u in users:
            print(f"  [{u.id}] {u.name} <{u.email}> - {u.town or 'no town'} - {_when(u)}")


def run():
    app = create_app()
    with app.app_context():
        total = User.query.count()
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        recent = (
            User.query.filter(User.created_at >= cutoff.replace(tzinfo=None))
            .order_by(User.created_at.desc())
            .all()
        )

        print(f"Total users: {total}")
        print(f"New in the last 24 hours: {len(recent)}")
        for u in recent:
            when = _as_utc(u.created_at).astimezone(EASTERN).strftime("%Y-%m-%d %I:%M %p ET")
            print(f"  [{u.id}] {u.name} <{u.email}> - {when}")


if __name__ == "__main__":
    if not os.environ.get("DATABASE_URL"):
        raise SystemExit("DATABASE_URL is not set, so this would read an empty local database, not the real one.")
    if "--csv" in sys.argv:
        run_all(as_csv=True)
    elif "--all" in sys.argv:
        run_all()
    else:
        run()
