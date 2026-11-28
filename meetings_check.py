"""
Monthly check that data/meetings.json still matches its sources. It reports
problems by email and never edits the data.

    python meetings_check.py --dry-run   # print findings, send nothing
    python meetings_check.py             # email findings (only if there are any)
    python meetings_check.py --debug     # also print the text found next to each town

What it checks
  1. The county's Municipal Officials Directory (a PDF) is downloaded and, for
     each town, the meeting wording saved in meetings.json ("directory" field)
     must still appear near the town's name. A town whose wording is gone has
     probably changed its schedule.
  2. The file's "checked" date is not older than 11 months.
  3. A body's "confirmed_through" date has not passed (or passes within 45 days).
  4. In January, a reminder: towns reorganize and reset schedules then.

Settings (environment): the same SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD,
REPORT_FROM and REPORT_TO as weekly_report.py. MEETINGS_DIRECTORY_URL optionally
replaces the PDF address (the county renames the file; see DIRECTORY_URLS).
No database is needed.
"""
import io
import json
import os
import re
import smtplib
import sys
from datetime import date, datetime, timedelta
from email.message import EmailMessage

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "meetings.json")
DIRECTORY_URLS = [
    "https://delcopa.gov/Planning/pubs/MunicipalOfficialsDirectory.pdf",
    "https://www.delcopa.gov/sites/default/files/2026-08/MunicipalOfficialsDirectory.pdf",
]
WINDOW = 900          # characters either side of a town's name that count as "near"
MIN_MATCH_SHARE = 0.7  # below this, the text extraction itself is suspect


def squash(text):
    """Lowercase letters and digits only, so dashes, spacing, quotes and line breaks can't matter."""
    return re.sub(r"[^a-z0-9]", "", text.lower().replace("&", "and"))


def fetch_directory_text():
    import requests
    from pypdf import PdfReader
    urls = ([os.environ["MEETINGS_DIRECTORY_URL"]] if os.environ.get("MEETINGS_DIRECTORY_URL") else []) + DIRECTORY_URLS
    errors = []
    for url in urls:
        try:
            r = requests.get(url, timeout=60, headers={"User-Agent": "DelcoSpot meetings check"})
            r.raise_for_status()
            reader = PdfReader(io.BytesIO(r.content))
            text = "\n".join((p.extract_text() or "") for p in reader.pages)
            if len(text) > 20000:
                return url, text
            errors.append(f"{url}: only {len(text)} characters of text")
        except Exception as e:  # network, bad PDF, 404 ...
            errors.append(f"{url}: {e}")
    raise RuntimeError("Could not read the county directory. " + " | ".join(errors))


def near(town_key, phrase_key, compact):
    """True if phrase_key occurs within WINDOW characters of any occurrence of town_key."""
    start = 0
    while True:
        i = compact.find(town_key, start)
        if i < 0:
            return False
        if phrase_key in compact[max(0, i - WINDOW): i + len(town_key) + WINDOW]:
            return True
        start = i + 1


def check_directory(bodies, text, debug=False):
    compact = squash(text)
    found, missing = [], []
    for b in bodies:
        want = b.get("directory")
        if not want:
            continue
        ok = near(squash(b["town"]), squash(want), compact)
        (found if ok else missing).append(b)
        if debug:
            i = compact.find(squash(b["town"]))
            print(f"{'OK  ' if ok else 'MISS'} {b['town']}: expecting {want!r}")
    return found, missing


def check_dates(data, today):
    out = []
    checked = date.fromisoformat(data["checked"])
    if today - checked > timedelta(days=335):
        out.append(f"The schedule file was last checked {checked.isoformat()}, over 11 months ago.")
    for b in data["bodies"]:
        if b.get("confirmed_through"):
            end = date.fromisoformat(b["confirmed_through"])
            if end < today:
                out.append(f"{b['town']}: its confirmed schedule ended {end.isoformat()}. Dates now show as expected; "
                           f"look for its new meeting resolution or calendar.")
            elif end - today <= timedelta(days=45):
                out.append(f"{b['town']}: its confirmed schedule ends {end.isoformat()}. Check for next year's.")
    if today.month == 1:
        out.append("January: boroughs and townships hold reorganization meetings and often reset their schedules. "
                   "Compare the new county directory with data/meetings.json.")
    return out


def run(today=None, text=None, debug=False):
    today = today or date.today()
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)
    findings = check_dates(data, today)
    if text is None:
        try:
            url, text = fetch_directory_text()
            print(f"Read the county directory from {url}")
        except Exception as e:
            findings.append(str(e) + " The directory was not checked this month.")
            text = None
    if text is not None:
        found, missing = check_directory(data["bodies"], text, debug)
        total = len(found) + len(missing)
        print(f"Directory wording found for {len(found)} of {total} towns.")
        if total and len(found) / total < MIN_MATCH_SHARE:
            findings.append(
                f"Only {len(found)} of {total} towns matched the directory text. That points to a new directory "
                f"layout or a changed file name, not 40 schedule changes. Open the new directory and compare by hand; "
                f"the tool may need adjusting.")
        else:
            for b in missing:
                findings.append(f"{b['town']}: the directory no longer shows \"{b['directory']}\" near this town. "
                                f"Its schedule may have changed. Confirm with {b.get('website') or 'the town'} "
                                f"and update data/meetings.json.")
    return findings


def send(subject, body):
    need = [k for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "REPORT_FROM", "REPORT_TO") if not os.environ.get(k)]
    if need:
        raise SystemExit("Not sent. Missing settings: " + ", ".join(need))
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, os.environ["REPORT_FROM"], os.environ["REPORT_TO"]
    msg.set_content(body)
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587")), timeout=30) as smtp:
        smtp.starttls()
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)
    print(f"Sent to {os.environ['REPORT_TO']}: {subject}")


if __name__ == "__main__":
    findings = run(debug="--debug" in sys.argv)
    if not findings:
        print("Nothing to report: the meetings file matches its sources.")
        sys.exit(0)
    body = ("DelcoSpot meetings file: items to review\n\n" +
            "\n".join(f"- {f}" for f in findings) +
            "\n\nThis check never edits data/meetings.json. After you confirm a change, update the file "
            "(or send the new schedule to Claude) and set \"checked\" to today's date.\n")
    print(body)
    if "--dry-run" not in sys.argv:
        send(f"DelcoSpot meetings: {len(findings)} item(s) to review", body)
