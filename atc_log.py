"""
atc_log.py — a simple page for logging what you hear on the tower radio.

Run it on your PC (after `git pull`, so data/tracker.db is fresh):

    streamlit run atc_log.py          (or double-click log_atc.bat on Windows)

It shows one recent go-around at a time with the frequency and recording to open.
Click who called it and the reason, then "Save & next". Every save goes straight
into data/atc/atc_reviews.csv, so there's no spreadsheet to edit. When you're done,
commit that file in GitHub Desktop and push; the dashboard picks it up.
"""

from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

import atc
import config
import db

LIVEATC_KORD = "https://www.liveatc.net/search/?icao=KORD"
FREE_ARCHIVE_DAYS = 7  # LiveATC's free archive only goes this far back

st.set_page_config(page_title="ATC cause log", page_icon="🎧", layout="centered")
st.title("🎧 ATC cause log")

if not config.TRACKER_DB.exists():
    st.error("data/tracker.db not found. Run `git pull` in the project folder first.")
    st.stop()

# Add any new go-arounds from the last week to the review file (once per session).
if "added" not in st.session_state:
    st.session_state.added = len(atc.add_recent(FREE_ARCHIVE_DAYS))
    st.session_state.skipped = set()

reviews = atc.load_reviews()
events = db.load_events(config.TRACKER_DB)

# ---------------------------------------------------------------------------
# Progress and score
# ---------------------------------------------------------------------------
logged = atc.filled(reviews)
scored = atc.agreement(reviews, events)
c1, c2, c3 = st.columns(3)
c1.metric("Logged", len(logged))
c2.metric("With a stated reason", len(scored))
c3.metric("Rules matched ATC", f"{scored['match'].mean():.0%}" if len(scored) else "—",
          help="Of the go-arounds where a reason was said on frequency, how often the "
               "rule-inferred factor agreed. Needs ~30 before it means much.")

# ---------------------------------------------------------------------------
# The queue: unlogged, still in LiveATC's free archive, not skipped this session
# ---------------------------------------------------------------------------
times = pd.to_datetime(reviews["go_around_time_utc"], utc=True)
cutoff = datetime.now(timezone.utc) - timedelta(days=FREE_ARCHIVE_DAYS)
queue = reviews[~reviews["event_id"].isin(logged["event_id"])
                & (times >= cutoff)
                & ~reviews["event_id"].isin(st.session_state.skipped)]
queue = queue.assign(t=times).sort_values("t")  # oldest first: they expire soonest

if queue.empty:
    st.success("Nothing left to log. New go-arounds appear after the VM's morning run "
               "(then `git pull` and reopen this page).")
    st.caption("Done for now? Commit data/atc/atc_reviews.csv in GitHub Desktop and push.")
    st.stop()

row = queue.iloc[0]
event = events.set_index("event_id").loc[row["event_id"]] if row["event_id"] in set(events["event_id"]) else None
t_utc = row["t"]
t_ct = t_utc.tz_convert(config.LOCAL_TZ)
expires = t_utc + timedelta(days=FREE_ARCHIVE_DAYS)
days_left = (expires - datetime.now(timezone.utc)).total_seconds() / 86400

st.caption(f"{len(queue)} waiting · oldest first · this one leaves the free archive in "
           f"{days_left:.1f} days")

# ---------------------------------------------------------------------------
# What to listen to
# ---------------------------------------------------------------------------
with st.container(border=True):
    st.subheader(f"{row['callsign'] or 'Unknown'} · runway {row['runway']}")
    a, b = st.columns(2)
    a.markdown(f"**Go-around:** {t_utc:%b %d %H:%M:%S}Z  \n({t_ct:%a %b %d, %I:%M %p} Central)")
    a.markdown(f"**Tower frequency:** {row['tower_mhz']} MHz")
    minute_in = (t_utc - t_utc.floor('30min')).total_seconds() / 60
    b.markdown(f"**Recording:** the {row['archive_block_utc']} file  \n"
               f"skip to about **{minute_in:.0f} min** in")
    b.link_button("Open KORD on LiveATC ↗", LIVEATC_KORD)
    # Hidden by default: knowing the rules' answer first would bias what you hear.
    if event is not None:
        with st.expander("What the rules said (open only after you've listened)"):
            factor = config.FACTOR_LABELS.get(event["likely_factor"], "not classified")
            st.write(f"{factor} ({event['confidence']} confidence)")
    st.caption("Listen from about a minute before: the go-around call is usually short, "
               "e.g. 'United 1131, go around' or 'United 1131 going around'.")

# ---------------------------------------------------------------------------
# What you heard
# ---------------------------------------------------------------------------
with st.form(key=f"log-{row['event_id']}", clear_on_submit=True):
    who = st.radio("Who called the go-around?", atc.INITIATORS, horizontal=True, index=None,
                   format_func={"tower": "Tower", "pilot": "Pilot", "unclear": "Couldn't tell"}.get)
    reason = st.radio("Reason said on frequency", list(atc.REASONS), index=None,
                      format_func=atc.REASONS.get)
    notes = st.text_input("Notes (optional)", placeholder="e.g. 'traffic still on the runway'")
    save, skip = st.columns(2)
    saved = save.form_submit_button("Save & next", type="primary")
    skipped = skip.form_submit_button("Skip for now")

if skipped:
    st.session_state.skipped.add(row["event_id"])
    st.rerun()

if saved:
    if who is None and reason is None:
        st.warning("Pick at least who called it or the reason (or press Skip).")
    else:
        all_rows = atc.load_reviews()
        mask = all_rows["event_id"] == row["event_id"]
        all_rows.loc[mask, "initiated_by"] = who or ""
        all_rows.loc[mask, "stated_reason"] = reason or ""
        all_rows.loc[mask, "notes"] = notes.strip()
        all_rows[atc.COLUMNS].to_csv(atc.REVIEW_FILE, index=False)
        st.toast(f"Saved {row['callsign']}")
        st.rerun()

# ---------------------------------------------------------------------------
# Recently logged (to double-check your entries)
# ---------------------------------------------------------------------------
if len(logged):
    with st.expander(f"Logged so far ({len(logged)})"):
        shown = logged[["callsign", "go_around_time_utc", "runway", "initiated_by",
                        "stated_reason", "notes"]].iloc[::-1]
        st.dataframe(shown, hide_index=True)
        st.caption("To fix a mistake, edit that row in data/atc/atc_reviews.csv.")
