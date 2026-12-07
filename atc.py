"""
atc.py — check the rule-inferred go-around causes against what ATC actually said.

The idea
--------
classify.py *infers* a likely cause from data. The only first-hand evidence of why
a go-around happened is the tower radio. So for a sample of recent go-arounds you
listen to the tower recording on LiveATC.net and write down two things:

  initiated_by   who called it: tower, pilot or unclear
  stated_reason  the reason said on frequency (see REASONS below), or none_stated

Those notes go in data/atc/atc_reviews.csv (committed to git, like verified.csv).
The dashboard reads that file and shows, for every event with a stated reason,
whether the rules got the cause right.

Why manual: LiveATC's free archive only goes back 7 days, and its terms of use
forbid automated downloading without permission. Listening is allowed; saving or
republishing the audio is not, so only your notes are stored.

Usage (on your PC, after `git pull` so data/tracker.db is fresh)
-----
  python atc.py            list recent unchecked go-arounds and add them to the CSV
  python atc.py --days 3   only the last 3 days
  python atc.py --score    print how often the rules matched the radio
"""

import argparse
from datetime import datetime, timedelta, timezone

import pandas as pd

import config
import db

REVIEW_FILE = config.DATA_DIR / "atc" / "atc_reviews.csv"
COLUMNS = ["event_id", "callsign", "go_around_time_utc", "runway", "tower_mhz",
           "archive_block_utc", "initiated_by", "stated_reason", "notes"]

# O'Hare runs a separate local (tower) controller for each runway or runway pair.
# Source: FAA airport diagram for KORD (AL-166), checked Dec 2026. Frequencies
# change rarely, but confirm on the current diagram if a recording sounds wrong.
TOWER_MHZ = {
    "10R": "133.0", "28L": "133.0",
    "10L": "132.7", "28R": "132.7",
    "09L": "128.15", "27R": "128.15",
    "09R": "126.9", "27L": "126.9", "22R": "126.9",
    "09C": "121.15", "27C": "121.15",
    "10C": "120.75", "28C": "120.75", "04R": "120.75", "22L": "120.75",
}

# What you may write in each column. Anything else is ignored by the dashboard.
INITIATORS = ["tower", "pilot", "unclear"]
REASONS = {
    "runway_occupied": "Runway not clear (traffic on the runway)",
    "spacing": "Too close to the aircraft ahead / compression",
    "windshear": "Windshear reported",
    "wind": "Gusts, crosswind or tailwind",
    "visibility": "Didn't see the runway / low visibility",
    "unstable": "Unstable approach (too high, too fast)",
    "other": "Something else (write it in notes)",
    "none_stated": "No reason given on frequency",
}

# Which rule-inferred factors count as a match for each stated reason.
# "unstable" accepts high-energy and wind: both are ways an approach goes unstable.
MATCHES = {
    "runway_occupied": {"runway_occupied"},
    "spacing": {"insufficient_spacing"},
    "windshear": {"windshear_reported"},
    "wind": {"gusty_wind_or_crosswind", "windshear_reported"},
    "visibility": {"low_visibility_or_ceiling"},
    "unstable": {"high_energy_approach", "gusty_wind_or_crosswind"},
}


def load_reviews(path=REVIEW_FILE) -> pd.DataFrame:
    """All rows of the review file, with blanks as empty strings. Empty table if no file yet."""
    if not path.exists():
        return pd.DataFrame(columns=COLUMNS)
    df = pd.read_csv(path, dtype=str).fillna("")
    for col in ("initiated_by", "stated_reason"):
        df[col] = df[col].str.strip().str.lower()
    return df


def filled(reviews: pd.DataFrame) -> pd.DataFrame:
    """Only the rows you have actually listened to (a valid initiated_by or stated_reason)."""
    ok = reviews["initiated_by"].isin(INITIATORS) | reviews["stated_reason"].isin(REASONS)
    return reviews[ok]


def agreement(reviews: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """One row per checked event that has a stated reason, with match = rules agreed with ATC.

    Events where no reason was said on frequency, or the reason was 'other', can't
    test the rules, so they are left out of the score (but still shown per event).
    """
    r = filled(reviews)
    r = r[r["stated_reason"].isin(MATCHES)]
    merged = r.merge(events[["event_id", "likely_factor"]], on="event_id", how="inner")
    merged["match"] = [factor in MATCHES[reason]
                       for reason, factor in zip(merged["stated_reason"], merged["likely_factor"])]
    return merged


def archive_block(t: pd.Timestamp) -> str:
    """LiveATC archives are 30-minute files; this names the block that contains `t` (UTC)."""
    start = t.floor("30min")
    return f"{start:%Y-%m-%d %H%M}Z"


def add_recent(days: int) -> pd.DataFrame:
    """Append go-arounds from the last `days` days that aren't in the review file yet."""
    events = db.load_events(config.TRACKER_DB)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    recent = events[events["go_around_time_utc"] >= cutoff]

    reviews = load_reviews()
    new = recent[~recent["event_id"].isin(reviews["event_id"])].sort_values("go_around_time_utc")
    if new.empty:
        return new

    rows = pd.DataFrame({
        "event_id": new["event_id"],
        "callsign": new["callsign"].fillna(""),
        "go_around_time_utc": new["go_around_time_utc"].dt.strftime("%Y-%m-%d %H:%M:%SZ"),
        "runway": new["runway"],
        "tower_mhz": new["runway"].map(TOWER_MHZ).fillna("check diagram"),
        "archive_block_utc": new["go_around_time_utc"].map(archive_block),
        "initiated_by": "", "stated_reason": "", "notes": "",
    })
    REVIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
    pd.concat([reviews, rows])[COLUMNS].to_csv(REVIEW_FILE, index=False)
    return rows


def print_score():
    events = db.load_events(config.TRACKER_DB)
    reviews = load_reviews()
    done = filled(reviews)
    scored = agreement(reviews, events)
    print(f"Checked on the radio: {len(done)} go-arounds")
    if len(done):
        print("  called by:", done["initiated_by"].replace("", "not noted").value_counts().to_dict())
        print("  reason   :", done["stated_reason"].replace("", "not noted").value_counts().to_dict())
    if len(scored):
        n, k = len(scored), int(scored["match"].sum())
        print(f"Rules matched the stated reason in {k} of {n} ({100 * k / n:.0f}%)")
    else:
        print("No events with a stated reason yet, so no score.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=7, help="how far back to look (LiveATC keeps 7 days free)")
    parser.add_argument("--score", action="store_true", help="print the agreement score and stop")
    args = parser.parse_args()

    if args.score:
        print_score()
        return

    rows = add_recent(args.days)
    if rows.empty:
        print(f"No new go-arounds in the last {args.days} days. (Did you `git pull` first?)")
        return
    print(f"Added {len(rows)} go-arounds to {REVIEW_FILE}. Listen to as many as you like:\n")
    print(rows[["callsign", "go_around_time_utc", "runway", "tower_mhz", "archive_block_utc"]]
          .to_string(index=False))
    print("\nOn liveatc.net: search KORD, pick the tower feed carrying that frequency, open")
    print("Archives, choose the 30-min block, and skip to the minute. Then fill in")
    print("initiated_by (" + " / ".join(INITIATORS) + ") and stated_reason (" + " / ".join(REASONS) + ").")
    print("Leave rows you skip blank; the dashboard ignores them.")


if __name__ == "__main__":
    main()
