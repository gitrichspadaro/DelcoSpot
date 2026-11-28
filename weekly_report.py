"""
Weekly signup report, emailed.

Sends one email with the total number of accounts, who signed up in the last
7 days, and a CSV of every account attached. Meant to run as a Render Cron
Job (see render.yaml); can also be run by hand:

    python weekly_report.py --dry-run    # print the email instead of sending it
    python weekly_report.py              # send it

Uses plain SMTP, so any email service works (Postmark, Resend, Mailgun, SendGrid,
Gmail with an app password). Settings come from environment variables, never code:

    SMTP_HOST       e.g. smtp.postmarkapp.com
    SMTP_PORT       default 587 (STARTTLS)
    SMTP_USER       the service's username or API token
    SMTP_PASSWORD   the service's password or API token
    REPORT_FROM     the sender address, which the service must have verified
    REPORT_TO       where to send it; separate several addresses with commas

Also needs DATABASE_URL, same as the web service (the job refuses to run without it). The email contains people's
names and email addresses: send it only to addresses you control.
"""
import csv
import io
import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from app import create_app
from models import User
from user_report import EASTERN, _when

WINDOW_DAYS = 7


def build_report():
    """Returns (subject, plain-text body, csv text)."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=WINDOW_DAYS)).replace(tzinfo=None)
    users = User.query.order_by(User.created_at.asc(), User.id.asc()).all()
    recent = [u for u in users if u.created_at and u.created_at >= cutoff]
    today = now.astimezone(EASTERN).strftime("%B %d, %Y").replace(" 0", " ")

    lines = [f"DelcoSpot signups, week ending {today}", "",
             f"Total accounts: {len(users)}",
             f"New in the last {WINDOW_DAYS} days: {len(recent)}", ""]
    if recent:
        lines.append("New this week:")
        for u in sorted(recent, key=lambda u: u.created_at, reverse=True):
            lines.append(f"  {u.name} <{u.email}> - {u.town or 'no town'} - {_when(u)}")
    else:
        lines.append("Nobody new signed up this week.")
    lines += ["", "Every account is in the attached CSV."]

    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow(["id", "name", "email", "town", "signed_up_et"])
    for u in users:
        out.writerow([u.id, u.name, u.email, u.town or "", _when(u)])

    subject = f"DelcoSpot weekly signups: {len(users)} total, {len(recent)} new"
    return subject, "\n".join(lines), buf.getvalue()


def send(subject, body, csv_text):
    missing = [k for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "REPORT_FROM", "REPORT_TO") if not os.environ.get(k)]
    if missing:
        raise SystemExit("Not sent. Missing settings: " + ", ".join(missing))
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ["REPORT_FROM"]
    msg["To"] = os.environ["REPORT_TO"]
    msg.set_content(body)
    msg.add_attachment(csv_text.encode("utf-8"), maintype="text", subtype="csv",
                       filename=f"delcospot-users-{datetime.now(EASTERN):%Y-%m-%d}.csv")
    port = int(os.environ.get("SMTP_PORT", "587"))
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)
    print(f"Sent to {os.environ['REPORT_TO']}: {subject}")


if __name__ == "__main__":
    # Without DATABASE_URL the app quietly falls back to an empty local SQLite
    # file, and this job would email a confident "0 total". Fail instead.
    if not os.environ.get("DATABASE_URL"):
        raise SystemExit("Not sent. DATABASE_URL is not set, so this job can't see the real "
                         "database. Add it to this job's Environment in Render (same value as the web service).")
    app = create_app()
    with app.app_context():
        subject, body, csv_text = build_report()
    if "--dry-run" in sys.argv:
        print("Subject:", subject, "\n")
        print(body)
        print(f"\n(CSV attachment: {len(csv_text.splitlines()) - 1} rows)")
    else:
        send(subject, body, csv_text)
