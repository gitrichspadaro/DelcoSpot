"""
Refresh meeting schedules from the county's Municipal Officials Directory.
Runs as a Render cron job; sends no email.

    python meetings_sync.py --dry-run    # show what would change, write nothing
    python meetings_sync.py --debug      # also show the text read for every town
    python meetings_sync.py              # apply changes

How it works
  1. Download the directory PDF and cut its text into one segment per town
     (the towns appear in alphabetical order).
  2. If the wording saved for a town in data/meetings.json ("directory" field)
     is still in its segment, nothing changed: any earlier override is removed
     and the curated rules stay.
  3. If the wording is gone, read the new "1st & 3rd Wednesday at 7:00 P.M."
     style text. A clean reading is saved to the database (status "updated")
     and the /meetings/ page uses it. Anything it can't read cleanly is saved
     as "changed": the page keeps the old rules but marks the town "Possibly
     changed" so a reader knows to check.
  4. If the PDF can't be read or too few towns line up, nothing is written.

Needs DATABASE_URL (same as the web service). No email settings.
Optional: MEETINGS_DIRECTORY_URL to override the PDF address.
"""
import io
import json
import os
import re
import sys
from datetime import datetime, timezone

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "meetings.json")
DIRECTORY_URLS = [
    "https://delcopa.gov/Planning/pubs/MunicipalOfficialsDirectory.pdf",
    "https://www.delcopa.gov/sites/default/files/2026-08/MunicipalOfficialsDirectory.pdf",
]
MIN_SEGMENTED_SHARE = 0.9   # below this, the PDF layout isn't what we expect: write nothing

ORD = r"(?:1st|2nd|3rd|4th|5th)"
RULE_RE = re.compile(rf"(?P<ords>{ORD}(?:\s*(?:,|&|and)\s*{ORD})*)\s+(?P<day>Mon|Tues|Wednes|Thurs|Fri)days?", re.I)
TIME_RE = re.compile(r"\s*,?\s*(?:at|@)?\s*(\d{1,2}:\d{2})\s*([AP])\.?\s*M\.?", re.I)
LABELS = ["Work Session", "Workshop", "Caucus", "Council", "Commissioners", "Committee", "Agenda", "Legislative",
          "Public", "Supervisors", "Regular"]
DAYS = {"mon": 0, "tues": 1, "wednes": 2, "thurs": 3, "fri": 4}


def squash(text):
    return re.sub(r"[^a-z0-9]", "", text.lower().replace("&", "and"))


def clean(text):
    return re.sub(r"\s+", " ", text.replace("–", "-").replace("—", "-")).strip()


def parse_rules(segment):
    """Rules from directory wording, or None if it can't be read cleanly."""
    text = clean(segment)
    rules, spans = [], []
    for m in RULE_RE.finditer(text):
        before = text[max(0, m.start() - 32): m.start()]
        before = re.split(r"[,;(]", before)[-1]
        label = next((l for l in LABELS if re.search(rf"\b{l}\b", before, re.I)), None)
        tm = TIME_RE.match(text, m.end())
        time = f"{int(tm.group(1).split(':')[0])}:{tm.group(1).split(':')[1]} {tm.group(2).upper()}M" if tm else None
        for o in re.findall(ORD, m.group("ords"), re.I):
            name = (label or "Meeting").title()
            if label in ("Council", "Commissioners", "Supervisors", "Regular", "Public", "Legislative"):
                name += " meeting"
            rules.append({"label": name, "nth": int(o[0]), "weekday": DAYS[m.group("day").lower()], "time": time})
        spans.append((m.start(), tm.end() if tm else m.end()))
    seen, out = set(), []
    for r in rules:
        k = (r["nth"], r["weekday"], r["label"])
        if k not in seen:
            seen.add(k); out.append(r)
    if not out or len(out) > 6:
        return None, ""
    snippet = text[max(0, spans[0][0] - 30): spans[-1][1] + 5]
    return out, snippet


LANDING_PAGES = [
    "https://delcopa.gov/planning/publications",
    "https://www.delcopa.gov/planning/publications",
    "https://delcopa.gov/towns",
]
PDF_LINK_RE = re.compile(r"""href=["']([^"']*MunicipalOfficialsDirectory[^"']*\.pdf)["']""", re.I)
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/pdf,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def candidate_urls(session, today=None, log=print):
    """Where the directory PDF might be: links on the county's own pages first (the
    file name changes with each revision), then recent months' paths, then old guesses."""
    from urllib.parse import urljoin
    today = today or datetime.now(timezone.utc)
    urls = []
    if os.environ.get("MEETINGS_DIRECTORY_URL"):
        urls.append(os.environ["MEETINGS_DIRECTORY_URL"])
    for page in LANDING_PAGES:
        try:
            r = session.get(page, timeout=30)
            found = [urljoin(r.url, m) for m in PDF_LINK_RE.findall(r.text)] if r.ok else []
            log(f"  {page}: HTTP {r.status_code}, {len(found)} directory link(s)")
            urls += found
        except Exception as e:
            log(f"  {page}: {e}")
    y, m = today.year, today.month
    for _ in range(14):
        urls.append(f"https://www.delcopa.gov/sites/default/files/{y}-{m:02d}/MunicipalOfficialsDirectory.pdf")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    urls += DIRECTORY_URLS
    seen = set()
    return [u for u in urls if not (u in seen or seen.add(u))]


def fetch_directory_text(log=print):
    import requests
    from pypdf import PdfReader
    session = requests.Session()
    session.headers.update(BROWSER_HEADERS)
    errors = []
    for url in candidate_urls(session, log=log):
        try:
            r = session.get(url, timeout=60)
            if r.status_code != 200:
                errors.append(f"{url}: HTTP {r.status_code}")
                continue
            text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(r.content)).pages)
            if len(text) > 20000:
                return url, text
            errors.append(f"{url}: only {len(text)} characters of text")
        except Exception as e:
            errors.append(f"{url}: {e}")
    log("Tried:\n  " + "\n  ".join(errors))
    raise RuntimeError(f"Could not read the county directory ({len(errors)} addresses tried; see above).")


def segment_by_town(text, towns):
    """{town: text} by walking the towns in directory order. The table of contents
    mentions every town first, so start from the last occurrence of the first town
    that is followed by the others in order."""
    compact_idx = []  # (squashed char, original index)
    for i, ch in enumerate(text):
        c = squash(ch)
        if c:
            compact_idx.append((c, i))
    comp = "".join(c for c, _ in compact_idx)
    pos_map = [i for _, i in compact_idx]
    keys = [squash(t) for t in towns]
    # The contents list mentions every town in order too, so several starting points
    # give a complete chain. The real entries come after it: take the last complete one.
    best = None
    start = comp.find(keys[0])
    while start >= 0:
        cur, marks = start, [start]
        for k in keys[1:]:
            j = comp.find(k, cur + len(k))
            if j < 0:
                break
            marks.append(j); cur = j
        if len(marks) == len(keys):
            best = (0, marks)
        start = comp.find(keys[0], start + 1)
    if best is None:
        return {}
    marks = best[1] + [len(comp)]
    return {t: text[pos_map[marks[i]]: pos_map[marks[i + 1]] if marks[i + 1] < len(comp) else len(text)]
            for i, t in enumerate(towns)}


def plan(bodies, text, debug=False):
    """[(town, action, rules_or_None, snippet)]; action is keep|updated|changed."""
    segs = segment_by_town(text, [b["town"] for b in bodies])
    if len(segs) < len(bodies) * MIN_SEGMENTED_SHARE:
        raise RuntimeError(f"Only {len(segs)} of {len(bodies)} towns could be found in the directory text, so the "
                           f"file layout is not what this job expects. Nothing was changed.")
    out = []
    for b in bodies:
        seg = segs[b["town"]]
        if squash(b["directory"]) in squash(seg):
            out.append((b["town"], "keep", None, b["directory"]))
            continue
        rules, snippet = parse_rules(seg)
        if rules:
            out.append((b["town"], "updated", rules, snippet))
        else:
            out.append((b["town"], "changed", None, clean(seg)[:200]))
    return out


def apply(plan_rows, dry_run=False):
    from models import MeetingSchedule, db
    now = datetime.now(timezone.utc)
    changes = 0
    for town, action, rules, snippet in plan_rows:
        row = db.session.get(MeetingSchedule, town)
        if action == "keep":
            if row:
                print(f"{town}: back to the saved schedule; override removed")
                changes += 1
                if not dry_run:
                    db.session.delete(row)
            continue
        new_json = json.dumps(rules) if rules else None
        if row and row.status == action and row.rules_json == new_json and row.directory_text == snippet:
            continue
        changes += 1
        print(f"{town}: {action}: {snippet!r}" + (f" -> {rules}" if rules else ""))
        if dry_run:
            continue
        if row is None:
            row = MeetingSchedule(town=town)
            db.session.add(row)
        row.status, row.directory_text, row.rules_json, row.refreshed_at = action, snippet, new_json, now
    if not dry_run:
        db.session.commit()
    return changes


def main(argv):
    dry = "--dry-run" in argv
    if not os.environ.get("DATABASE_URL") and not dry:
        raise SystemExit("DATABASE_URL is not set, so this job would write to an empty local file. Add it to "
                         "this job's Environment in Render (same value as the web service).")
    with open(DATA, encoding="utf-8") as f:
        bodies = json.load(f)["bodies"]
    try:
        url, text = fetch_directory_text()
    except Exception as e:
        raise SystemExit(f"{e}\nNothing was changed.")
    print(f"Read the county directory from {url}")
    try:
        rows = plan(bodies, text, debug="--debug" in argv)
    except RuntimeError as e:
        raise SystemExit(str(e))
    if "--debug" in argv:
        for town, action, rules, snippet in rows:
            print(f"  {action:8} {town}: {snippet!r}")
    from app import create_app
    app = create_app()
    with app.app_context():
        n = apply(rows, dry_run=dry)
    kept = sum(1 for r in rows if r[1] == "keep")
    print(f"{kept} of {len(rows)} towns unchanged; {n} change(s) {'found' if dry else 'applied'}.")


if __name__ == "__main__":
    main(sys.argv[1:])
