"""
Fix saved incidents whose town is blank or "Unknown", using their coordinates.

Run by hand on the Render Web Shell (it only changes data when told to):

    python backfill_towns.py --check     # how accurate is the map lookup? (read-only)
    python backfill_towns.py             # dry run: shows what would change (read-only)
    python backfill_towns.py --apply     # saves the new towns

--check compares the lookup with the town the feed itself gave for calls that
already have one, so you can see how often the two agree before changing anything.
Needs the same DATABASE_URL as the web service. Prints counts only.
"""
import sys
from collections import Counter

from app import create_app
from models import db, Incident
from municipality import town_for, is_placeholder

BLANK = ("", "unknown")


def _blank(town):
    return (town or "").strip().lower() in BLANK


def _has_coords(inc):
    return inc.latitude not in (None, 0) and inc.longitude not in (None, 0)


def check():
    rows = Incident.query.filter(Incident.latitude.isnot(None), Incident.longitude.isnot(None)).all()
    same = diff = outside = skipped = 0
    mismatches = Counter()
    for inc in rows:
        if _blank(inc.town) or not _has_coords(inc) or is_placeholder(inc.latitude, inc.longitude):
            skipped += 1
            continue
        found = town_for(inc.latitude, inc.longitude)
        if found is None:
            outside += 1
        elif found.lower() == inc.town.strip().lower():
            same += 1
        else:
            diff += 1
            mismatches[(inc.town.strip(), found)] += 1
    done = same + diff + outside
    print(f"Calls with a feed town and usable coordinates: {done}")
    if done:
        print(f"  lookup agrees with the feed:         {same}  ({same * 100 // done}%)")
        print(f"  lookup disagrees with the feed:      {diff}  ({diff * 100 // done}%)")
        print(f"  coordinates outside the county map:  {outside}  ({outside * 100 // done}%)")
    if mismatches:
        print("Most common disagreements (feed town -> map town):")
        for (a, b), n in mismatches.most_common(10):
            print(f"  {a} -> {b}: {n}")


def backfill(apply):
    rows = [i for i in Incident.query.all() if _blank(i.town)]
    fixed = Counter()
    no_coords = placeholder = outside = 0
    for inc in rows:
        if not _has_coords(inc):
            no_coords += 1
        elif is_placeholder(inc.latitude, inc.longitude):
            placeholder += 1
        else:
            found = town_for(inc.latitude, inc.longitude)
            if found is None:
                outside += 1
            else:
                fixed[found] += 1
                if apply:
                    inc.town = found
    if apply:
        db.session.commit()
    verb = "Updated" if apply else "Would update"
    print(f"Calls with no town: {len(rows)}")
    print(f"  {verb}: {sum(fixed.values())}")
    print(f"  Left as is, no coordinates: {no_coords}")
    print(f"  Left as is, default dispatch point: {placeholder}")
    print(f"  Left as is, outside the county map: {outside}")
    for town, n in fixed.most_common(10):
        print(f"    {town}: {n}")
    if not apply:
        print("Nothing was changed. Run with --apply to save.")


if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        if "--check" in sys.argv:
            check()
        else:
            backfill("--apply" in sys.argv)
