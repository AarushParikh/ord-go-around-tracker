"""
app.py — Streamlit dashboard for the ORD Go-Around Tracker.

Run locally:   streamlit run app.py

It reads data/tracker.db (real data). If that file doesn't exist yet it
falls back to data/demo.db (fake data from make_demo_data.py) and shows a
warning banner on every page.

Layout
------
Sidebar   filters: date range, airline, runway, factor, confidence
Top       KPIs: total go-arounds, rate per 1,000 arrivals, collecting since
Tabs      Trends | Breakdowns | Map | Event detail | Data
"""

from datetime import timedelta

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

import airlines
import atc
import config
import db

st.set_page_config(page_title="ORD Go-Around Tracker", page_icon="✈️", layout="wide")

# Map colors for each factor (RGB), reused by the charts so colors match.
FACTOR_COLORS = {
    "windshear_reported": (196, 69, 54),
    "runway_occupied": (230, 145, 56),
    "insufficient_spacing": (241, 196, 15),
    "gusty_wind_or_crosswind": (52, 152, 219),
    "low_visibility_or_ceiling": (142, 68, 173),
    "high_energy_approach": (39, 174, 96),
    "insufficient_data": (149, 165, 166),
}
FACTOR_SCALE = alt.Scale(
    domain=list(config.FACTOR_LABELS.values()),
    range=[f"rgb{FACTOR_COLORS[k]}" for k in config.FACTOR_LABELS],
)

# Airlines with fewer arrivals than this are hidden from the airline rate
# chart: one go-around in 200 landings would show a misleading "5 per 1,000".
MIN_ARRIVALS_FOR_RATE = 500


# ---------------------------------------------------------------------------
# Load data (cached so filters don't re-read the database every click)
# ---------------------------------------------------------------------------

@st.cache_data(ttl=600)
def load_all(db_path: str):
    path = config.Path(db_path)
    meta = db.load_meta(path)
    events = db.load_events(path)
    arrivals = db.load_arrivals(path)
    tracks = db.load_tracks(path)

    # Add readable columns used throughout the app.
    tz = config.LOCAL_TZ
    events["time_local"] = events["go_around_time_utc"].dt.tz_convert(tz)
    events["date_local"] = events["time_local"].dt.date
    events["airline"] = events["airline_icao"].map(airlines.airline_name)
    events["airline_category"] = events["airline_icao"].map(airlines.airline_category)
    events["flow"] = events["runway"].map(config.airport_flow)
    events["factor"] = events["likely_factor"].map(config.FACTOR_LABELS).fillna("Not classified")
    events["confidence"] = events["confidence"].fillna("n/a")

    # What ATC said on the radio, for the go-arounds checked by ear (atc.py).
    checked = atc.filled(atc.load_reviews())[["event_id", "initiated_by", "stated_reason", "notes"]]
    events = events.merge(checked.rename(columns={"initiated_by": "atc_initiated_by",
                                                  "stated_reason": "atc_reason", "notes": "atc_notes"}),
                          on="event_id", how="left")
    scored = atc.agreement(atc.load_reviews(), events)
    events = events.merge(scored[["event_id", "match"]].rename(columns={"match": "atc_match"}),
                          on="event_id", how="left")

    arrivals["time_local"] = arrivals["hour_utc"].dt.tz_convert(tz)
    arrivals["date_local"] = arrivals["time_local"].dt.date
    arrivals["airline_icao"] = arrivals["airline_icao"].replace("", None)
    arrivals["airline"] = arrivals["airline_icao"].map(airlines.airline_name)
    arrivals["airline_category"] = arrivals["airline_icao"].map(airlines.airline_category)
    arrivals["flow"] = arrivals["runway"].map(config.airport_flow)
    return meta, events, arrivals, tracks


def pick_database():
    """Use real data if it exists, otherwise the demo database."""
    if config.TRACKER_DB.exists():
        return config.TRACKER_DB
    if config.DEMO_DB.exists():
        return config.DEMO_DB
    return None


db_path = pick_database()
if db_path is None:
    st.title("ORD Go-Around Tracker")
    st.info("No data yet. Run `python make_demo_data.py` to preview the dashboard with fake data, "
            "or run the pipeline to create `data/tracker.db`.")
    st.stop()

meta, events, arrivals, tracks = load_all(str(db_path))
is_demo = meta.get("is_demo") == "1"

# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
st.title("✈️ ORD Go-Around Tracker")
st.caption("Go-arounds at Chicago O'Hare (KORD) detected from public ADS-B data, with the weather in "
           "effect and a rule-inferred likely contributing factor. Flight data © "
           "[adsb.lol](https://adsb.lol) contributors, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/); "
           "weather: Iowa Environmental Mesonet.")
if is_demo:
    st.error("**DEMO DATA.** Everything on this page is randomly generated to preview the dashboard. "
             "None of it is real.", icon="⚠️")

# ---------------------------------------------------------------------------
# Filters (top of the page, so they're easy to find on any screen)
# ---------------------------------------------------------------------------
min_date, max_date = arrivals["date_local"].min(), arrivals["date_local"].max()
FILTER_KEYS = ["f_dates", "f_cats", "f_airlines", "f_runways", "f_factors", "f_conf"]


def reset_filters():
    for key in FILTER_KEYS:
        st.session_state.pop(key, None)


def set_last_days(n):
    st.session_state["f_dates"] = (max(min_date, max_date - timedelta(days=n - 1)), max_date)


with st.container(border=True):
    st.markdown("**Filters**")
    q1, q2, q3, q4 = st.columns(4)
    q1.button("Last 7 days", on_click=set_last_days, args=(7,), width="stretch")
    q2.button("Last 30 days", on_click=set_last_days, args=(30,), width="stretch")
    q3.button("All time", on_click=lambda: st.session_state.update(f_dates=(min_date, max_date)), width="stretch")
    q4.button("Reset filters", on_click=reset_filters, width="stretch", type="secondary")

    r1, r2, r3 = st.columns([2, 2, 3])
    st.session_state.setdefault("f_dates", (min_date, max_date))
    date_range = r1.date_input("Dates (Chicago time)", min_value=min_date, max_value=max_date, key="f_dates")
    cat_options = [c for c in ["Mainline", "Regional", "Cargo", "International", "Other"]
                   if c in set(events["airline_category"])]
    sel_cats = r2.multiselect("Airline type", cat_options, placeholder="All types", key="f_cats")
    airline_pool = events if not sel_cats else events[events["airline_category"].isin(sel_cats)]
    airline_options = sorted(airline_pool["airline"].dropna().unique())
    sel_airlines = r3.multiselect("Airline", airline_options, placeholder="All airlines", key="f_airlines")

    with st.expander("More filters: runway, contributing factor, confidence"):
        m1, m2, m3 = st.columns(3)
        sel_runways = m1.multiselect("Runway", sorted(events["runway"].dropna().unique()),
                                     placeholder="All runways", key="f_runways")
        factor_options = [f for f in config.FACTOR_LABELS.values() if f in set(events["factor"])]
        sel_factors = m2.multiselect(config.FACTOR_COLUMN_TITLE, factor_options,
                                     placeholder="All factors", key="f_factors")
        conf_options = [c for c in config.CONFIDENCE_LEVELS if c in set(events["confidence"])]
        sel_conf = m3.multiselect("Confidence", conf_options, placeholder="All levels", key="f_conf")

# While the user is mid-selection Streamlit returns only one date.
start_date, end_date = (date_range if len(date_range) == 2 else (date_range[0], date_range[0]))

if "last_updated_utc" in meta:
    updated = pd.Timestamp(meta["last_updated_utc"]).tz_convert(config.LOCAL_TZ)
    st.caption(f"Data updated {updated:%b %d, %Y %H:%M} CT · updates automatically every morning")


def apply_filters(df: pd.DataFrame, use_factor_filters: bool) -> pd.DataFrame:
    """Filter a table. Arrivals have no factor/confidence, so those filters are optional."""
    mask = (df["date_local"] >= start_date) & (df["date_local"] <= end_date)
    if sel_cats:
        mask &= df["airline_category"].isin(sel_cats)
    if sel_airlines:
        mask &= df["airline"].isin(sel_airlines)
    if sel_runways:
        mask &= df["runway"].isin(sel_runways)
    if use_factor_filters:
        if sel_factors:
            mask &= df["factor"].isin(sel_factors)
        if sel_conf:
            mask &= df["confidence"].isin(sel_conf)
    return df[mask]


ev = apply_filters(events, use_factor_filters=True)
arr = apply_filters(arrivals, use_factor_filters=False)

# One line saying what's currently shown.
parts = [f"{start_date:%b %d} – {end_date:%b %d, %Y}"]
for label, chosen in [("", sel_cats), ("", sel_airlines), ("Runway ", sel_runways),
                      ("", sel_factors), ("Confidence: ", sel_conf)]:
    if chosen:
        parts.append(label + (", ".join(chosen) if len(chosen) <= 3 else f"{len(chosen)} selected"))
st.markdown(f"Showing **{len(ev):,} go-arounds** · " + " · ".join(parts))


def rate_per_1000(n_goarounds: int, n_arrivals: int) -> float | None:
    return 1000 * n_goarounds / n_arrivals if n_arrivals else None


# ---------------------------------------------------------------------------
# KPIs
# ---------------------------------------------------------------------------
total_arrivals = int(arr["arrivals"].sum())
rate = rate_per_1000(len(ev), total_arrivals)
collecting_since = pd.Timestamp(meta.get("collection_start_utc", arrivals["hour_utc"].min()))
n_checked = int(ev["verified"].notna().sum())
n_confirmed = int((ev["verified"] == 1).sum())

k1, k2, k3, k4 = st.columns(4)
k1.metric("Go-arounds", f"{len(ev):,}")
k2.metric("Rate per 1,000 arrivals", f"{rate:.2f}" if rate is not None else "—",
          help="Go-arounds ÷ arrivals in the same filters × 1,000. Factor and confidence filters "
               "narrow the go-arounds only, giving e.g. the windshear-related rate.")
k3.metric("Arrivals in range", f"{total_arrivals:,}")
k4.metric("Data since", f"{collecting_since:%b %d, %Y}")  # a UTC calendar day
if n_checked:
    st.caption(f"Detection check: {n_confirmed} of {n_checked} manually reviewed events in this "
               f"selection were real go-arounds ({100 * n_confirmed / n_checked:.0f}% precision).")
n_atc = int(ev["atc_match"].notna().sum())
if n_atc:
    n_agree = int((ev["atc_match"] == True).sum())  # noqa: E712 (column holds True/False/NaN)
    st.caption(f"Cause check against tower radio: the rule-inferred factor matched the reason stated "
               f"by ATC or the crew in {n_agree} of {n_atc} go-arounds ({100 * n_agree / n_atc:.0f}%).")

# Estimated airline cost (cost.py). Only shown once costs exist in the data.
if "total_cost_usd" in ev and ev["total_cost_usd"].notna().any():
    costed = ev[ev["total_cost_usd"].notna()]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Est. cost to airlines", f"${costed['total_cost_usd'].sum():,.0f}",
              help="Extra minutes × (EUROCONTROL arrival fuel burn by aircraft category × weekly jet fuel "
                   "price + A4A non-fuel operating cost of $67.70/min). Excludes passenger time, "
                   "missed connections and knock-on delays, so the true cost is higher.")
    c2.metric("Median per go-around", f"${costed['total_cost_usd'].median():,.0f}")
    c3.metric("Extra flying time", f"{costed['extra_minutes'].sum() / 60:,.1f} h",
              help=f"Median {costed['extra_minutes'].median():.0f} extra minutes per go-around.")
    c4.metric("Extra fuel / CO₂", f"{costed['fuel_gal'].sum():,.0f} gal",
              help=f"≈ {costed['co2_kg'].sum() / 1000:,.1f} tonnes of CO₂ (3.16 kg per kg of fuel).")

if ev.empty:
    st.warning("No go-arounds match these filters.")
    st.stop()

tab_trend, tab_break, tab_map, tab_detail, tab_data, tab_about = st.tabs(
    ["📈 Trends", "📊 Breakdowns", "🗺️ Map", "🔍 Event detail", "📄 All events", "ℹ️ About"])

# Ways to sort the event list (detail picker and table share them).
has_costs = "total_cost_usd" in ev and ev["total_cost_usd"].notna().any()
SORTS = {"Newest first": ("go_around_time_utc", False), "Oldest first": ("go_around_time_utc", True)}
if has_costs:
    SORTS["Most expensive first"] = ("total_cost_usd", False)
SORTS["Lowest go-around first"] = ("ga_alt_true_ft", True)
SORTS["Longest until landing first"] = ("minutes_to_landing", False)


def sorted_events(choice):
    col, ascending = SORTS[choice]
    return ev.sort_values(col, ascending=ascending, na_position="last")

# ---------------------------------------------------------------------------
# Trends: rate over time
# ---------------------------------------------------------------------------
with tab_trend:
    period = st.radio("Group by", ["Day", "Week"], horizontal=True)
    freq = "D" if period == "Day" else "W-MON"

    def to_period(dates: pd.Series) -> pd.Series:
        return pd.to_datetime(dates).dt.to_period(freq).dt.start_time

    ga_by_period = ev.groupby(to_period(ev["date_local"])).size().rename("go_arounds")
    arr_by_period = arr.groupby(to_period(arr["date_local"]))["arrivals"].sum()
    trend = pd.concat([ga_by_period, arr_by_period], axis=1).fillna(0).reset_index(names="period")
    trend["rate"] = 1000 * trend["go_arounds"] / trend["arrivals"].where(trend["arrivals"] > 0)

    rate_chart = alt.Chart(trend).mark_line(point=True).encode(
        x=alt.X("period:T", title=None),
        y=alt.Y("rate:Q", title="Go-arounds per 1,000 arrivals"),
        tooltip=[alt.Tooltip("period:T", title=period), alt.Tooltip("go_arounds:Q", title="Go-arounds"),
                 alt.Tooltip("arrivals:Q", title="Arrivals", format=","),
                 alt.Tooltip("rate:Q", title="Rate", format=".2f")],
    ).properties(height=320)
    st.altair_chart(rate_chart, width="stretch")

    # Stacked count by factor underneath, to show WHAT drove the spikes.
    by_factor_time = ev.assign(period=to_period(ev["date_local"])).groupby(
        ["period", "factor"]).size().reset_index(name="count")
    stack = alt.Chart(by_factor_time).mark_bar().encode(
        x=alt.X("period:T", title=None),
        y=alt.Y("count:Q", title="Go-arounds"),
        color=alt.Color("factor:N", title=config.FACTOR_COLUMN_TITLE, scale=FACTOR_SCALE),
        tooltip=["period:T", "factor:N", "count:Q"],
    ).properties(height=260)
    st.altair_chart(stack, width="stretch")

    # Hour of day: when do go-arounds happen relative to traffic?
    st.subheader("By hour of day (Chicago time)")
    hourly = pd.concat([
        ev.groupby(ev["time_local"].dt.hour).size().rename("go_arounds"),
        arr.groupby(arr["time_local"].dt.hour)["arrivals"].sum(),
    ], axis=1).fillna(0).reset_index(names="hour")
    hourly["rate"] = 1000 * hourly["go_arounds"] / hourly["arrivals"].where(hourly["arrivals"] > 0)
    st.altair_chart(alt.Chart(hourly).mark_bar().encode(
        x=alt.X("hour:O", title="Hour"),
        y=alt.Y("rate:Q", title="Go-arounds per 1,000 arrivals"),
        tooltip=["hour", "go_arounds", "arrivals", alt.Tooltip("rate:Q", format=".2f")],
    ).properties(height=240), width="stretch")

# ---------------------------------------------------------------------------
# Breakdowns: runway, airline, factor, flow, airline category
# ---------------------------------------------------------------------------


def rate_table(group_col: str) -> pd.DataFrame:
    """Go-arounds, arrivals and rate for each value of a column."""
    table = pd.concat([
        ev.groupby(group_col).size().rename("go_arounds"),
        arr.groupby(group_col)["arrivals"].sum(),
    ], axis=1).fillna(0)
    table["rate"] = 1000 * table["go_arounds"] / table["arrivals"].where(table["arrivals"] > 0)
    return table.reset_index(names=group_col)


def rate_bar(table: pd.DataFrame, col: str, title: str):
    return alt.Chart(table).mark_bar().encode(
        y=alt.Y(f"{col}:N", sort="-x", title=None),
        x=alt.X("rate:Q", title="Go-arounds per 1,000 arrivals"),
        tooltip=[col, "go_arounds", alt.Tooltip("arrivals:Q", format=","),
                 alt.Tooltip("rate:Q", format=".2f")],
    ).properties(title=title, height=max(160, 28 * len(table)))


with tab_break:
    left, right = st.columns(2)

    with left:
        st.altair_chart(rate_bar(rate_table("runway"), "runway", "Rate by runway"),
                        width="stretch")
        st.altair_chart(rate_bar(rate_table("flow"), "flow", "Rate by airport flow"),
                        width="stretch")

    with right:
        by_airline = rate_table("airline")
        small = by_airline[by_airline["arrivals"] < MIN_ARRIVALS_FOR_RATE]
        by_airline = by_airline[by_airline["arrivals"] >= MIN_ARRIVALS_FOR_RATE]
        st.altair_chart(rate_bar(by_airline, "airline", "Rate by airline"),
                        width="stretch")
        if not small.empty:
            st.caption(f"Hidden (fewer than {MIN_ARRIVALS_FOR_RATE:,} arrivals, rate too noisy): "
                       + ", ".join(small["airline"]))

        factor_counts = ev.groupby("factor").size().reset_index(name="count")
        st.altair_chart(alt.Chart(factor_counts).mark_bar().encode(
            y=alt.Y("factor:N", sort="-x", title=None),
            x=alt.X("count:Q", title="Go-arounds"),
            color=alt.Color("factor:N", scale=FACTOR_SCALE, legend=None),
            tooltip=["factor", "count"],
        ).properties(title=config.FACTOR_COLUMN_TITLE, height=240), width="stretch")

    if "total_cost_usd" in ev and ev["total_cost_usd"].notna().any():
        st.subheader("Estimated cost by aircraft category")
        by_cat = ev.groupby("aircraft_category").agg(
            go_arounds=("event_id", "size"), median_extra_min=("extra_minutes", "median"),
            median_cost=("total_cost_usd", "median"), total_cost=("total_cost_usd", "sum"),
        ).reset_index()
        st.altair_chart(alt.Chart(by_cat).mark_bar().encode(
            y=alt.Y("aircraft_category:N", sort="-x", title=None),
            x=alt.X("total_cost:Q", title="Estimated total cost (USD)"),
            tooltip=["aircraft_category", "go_arounds", alt.Tooltip("median_extra_min:Q", format=".0f"),
                     alt.Tooltip("median_cost:Q", format="$,.0f"), alt.Tooltip("total_cost:Q", format="$,.0f")],
        ).properties(height=max(120, 34 * len(by_cat))), width="stretch")

    st.subheader("Confidence of the inferred factor")
    conf_table = pd.crosstab(ev["factor"], ev["confidence"]).reindex(
        columns=[c for c in config.CONFIDENCE_LEVELS if c in set(ev["confidence"])])
    st.dataframe(conf_table, width="stretch")
    st.caption("Factors are inferred by simple rules from trajectory and METAR data. They are not "
               "official causes: only ATC and the flight crew know why a go-around was flown.")

# ---------------------------------------------------------------------------
# Map of all filtered go-around tracks
# ---------------------------------------------------------------------------


def track_paths(event_ids) -> pd.DataFrame:
    """One row per event with its path as a list of [lon, lat] points, for pydeck."""
    sel = tracks[tracks["event_id"].isin(event_ids)]
    paths = sel.groupby("event_id")[["lon", "lat"]].apply(lambda d: d.values.tolist())
    df = paths.rename("path").reset_index().merge(
        ev[["event_id", "callsign", "runway", "factor", "likely_factor", "time_local"]], on="event_id")
    df["color"] = df["likely_factor"].map(lambda f: list(FACTOR_COLORS.get(f, (100, 100, 100))))
    df["when"] = df["time_local"].dt.strftime("%b %d %H:%M")
    return df.drop(columns=["time_local"])


def ord_view(zoom=9.5):
    return pdk.ViewState(latitude=config.AIRPORT_LAT, longitude=config.AIRPORT_LON, zoom=zoom)


with tab_map:
    max_tracks = 300
    shown = ev.sort_values("go_around_time_utc", ascending=False).head(max_tracks)
    if len(ev) > max_tracks:
        st.caption(f"Showing the {max_tracks} most recent of {len(ev)} go-arounds.")
    paths = track_paths(shown["event_id"])
    st.pydeck_chart(pdk.Deck(
        layers=[pdk.Layer("PathLayer", paths, get_path="path", get_color="color",
                          width_min_pixels=2, opacity=0.6, pickable=True)],
        initial_view_state=ord_view(),
        tooltip={"text": "{callsign} · RWY {runway}\n{when} CT\n{factor}"},
        map_provider="carto", map_style="light",
    ))
    st.markdown(" · ".join(
        f"<span style='color:rgb{FACTOR_COLORS[k]}'>■</span> {label}"
        for k, label in config.FACTOR_LABELS.items()), unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Event detail
# ---------------------------------------------------------------------------


def fmt(value, pattern="{}", missing="—"):
    return missing if value is None or pd.isna(value) else pattern.format(value)


with tab_detail:
    p1, p2 = st.columns([1, 3])
    sort_choice = p1.selectbox("Sort by", list(SORTS), key="detail_sort")
    ordered = sorted_events(sort_choice)

    def cost_txt(v):
        return f" · ${v:,.0f}" if has_costs and pd.notna(v) else ""

    labels = {row.event_id: f"{row.time_local:%b %d %H:%M} CT · {row.callsign} · {row.airline} · RWY {row.runway}"
                            f" · {row.factor}{cost_txt(getattr(row, 'total_cost_usd', None))}"
              for row in ordered.itertuples()}
    chosen = p2.selectbox(f"Choose a go-around ({len(labels)})", list(labels), format_func=labels.get)
    e = ordered.set_index("event_id").loc[chosen]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Callsign", e["callsign"])
    c2.metric("Runway", e["runway"])
    c3.metric("Height at go-around",
              fmt(e["ga_alt_true_ft"] - config.AIRPORT_ELEV_FT, "{:,.0f} ft above field"),
              help="Lowest point of the aborted approach. Corrected with the METAR altimeter setting "
                   "when available; otherwise uncorrected pressure altitude (can be off by a few hundred ft).")
    c4.metric("Groundspeed", fmt(e["ga_groundspeed_kt"], "{:.0f} kt"))

    st.markdown(f"**{e['airline']}** ({e['airline_category']}) · go-around at "
                f"**{e['time_local']:%a %b %d, %Y %H:%M:%S} CT** · "
                f"landed **{fmt(e['minutes_to_landing'], '{:.1f} min')}** later"
                + (f" on {e['landing_runway']}" if pd.notna(e["landing_runway"]) else ""))

    # The model output, always labelled as inferred.
    st.subheader(config.FACTOR_COLUMN_TITLE)
    secondary = config.FACTOR_LABELS.get(e["secondary_factor"]) if pd.notna(e["secondary_factor"]) else None
    st.info(f"**{e['factor']}** (confidence: {e['confidence']})"
            + (f" · secondary: {secondary}" if secondary else "")
            + f"\n\nEvidence: {fmt(e['evidence'])}")
    if pd.notna(e.get("atc_reason")) or pd.notna(e.get("atc_initiated_by")):
        said = atc.REASONS.get(e["atc_reason"], "reason not noted")
        who = e["atc_initiated_by"] if e["atc_initiated_by"] else "not noted"
        verdict = {True: "✅ matches the rules", False: "❌ rules got it wrong"}.get(
            e["atc_match"], "can't score (no testable reason stated)")
        st.success(f"**Checked on the tower radio:** {said} · called by: {who} · {verdict}"
                   + (f"\n\nNotes: {e['atc_notes']}" if e["atc_notes"] else ""))

    left, right = st.columns([3, 2])
    with left:
        one = track_paths([chosen])
        pts = tracks[tracks["event_id"] == chosen]
        st.pydeck_chart(pdk.Deck(
            layers=[
                pdk.Layer("PathLayer", one, get_path="path", get_color="color", width_min_pixels=3),
                pdk.Layer("ScatterplotLayer", pts, get_position=["lon", "lat"], get_radius=120,
                          get_fill_color=[30, 30, 30, 160]),
            ],
            initial_view_state=ord_view(zoom=10), map_provider="carto", map_style="light"))
        profile = pts.assign(
            minutes=(pts["time_utc"] - e["go_around_time_utc"]).dt.total_seconds() / 60)
        st.altair_chart(alt.Chart(profile).mark_line(point=True).encode(
            x=alt.X("minutes:Q", title="Minutes from go-around"),
            y=alt.Y("alt_ft:Q", title="Altitude (ft MSL)"),
            tooltip=[alt.Tooltip("minutes:Q", format=".1f"), "alt_ft"],
        ).properties(title="Altitude profile", height=220), width="stretch")

    with right:
        st.markdown("**Weather (METAR in effect)**")
        st.code(fmt(e["metar_raw"], missing="No METAR attached"), language=None)
        wind = ("calm/variable" if pd.isna(e["wind_dir_deg"])
                else f"{e['wind_dir_deg']:03.0f}° at {e['wind_kt']:.0f} kt")
        if pd.notna(e["gust_kt"]):
            wind += f", gusts {e['gust_kt']:.0f} kt"
        st.markdown(
            f"- Wind: {wind}\n"
            f"- Visibility: {fmt(e['visibility_sm'], '{:g} SM')}\n"
            f"- Ceiling: {fmt(e['ceiling_ft'], '{:,.0f} ft', missing='none reported')}\n"
            f"- Weather: {e['wx_codes'] or 'none'}\n"
            f"- Windshear reported: {'yes' if e['llws'] == 1 else 'no'}")

        st.markdown("**Spacing to the preceding arrival**")
        on_rwy = {1: "yes", 0: "no"}.get(e["prev_on_runway"], "unknown")
        st.markdown(
            f"- Preceding arrival: {fmt(e['prev_callsign'])}\n"
            f"- Distance: {fmt(e['prev_spacing_nm'], '{:.1f} nm')}\n"
            f"- Time: {fmt(e['prev_spacing_s'], '{:.0f} s')}\n"
            f"- Still on/near runway: {on_rwy}")

        if "total_cost_usd" in e and pd.notna(e["total_cost_usd"]):
            st.markdown("**Estimated cost to the airline**")
            st.markdown(
                f"- Aircraft: {fmt(e['aircraft_desc'])} ({fmt(e['aircraft_type'])}, {e['aircraft_category']})\n"
                f"- Extra flying time: {e['extra_minutes']:.1f} min\n"
                f"- Extra fuel: {e['fuel_gal']:,.0f} gal × ${e['fuel_price_usd_gal']:.2f} = ${e['fuel_cost_usd']:,.0f}\n"
                f"- Crew, maintenance, ownership: ${e['other_cost_usd']:,.0f}\n"
                f"- **Total ≈ ${e['total_cost_usd']:,.0f}** · CO₂ ≈ {e['co2_kg'] / 1000:.1f} t")

        verified = {1: "✅ confirmed real", 0: "❌ false detection"}.get(e["verified"], "not yet reviewed")
        st.caption(f"Manual check: {verified}")

# ---------------------------------------------------------------------------
# Raw table + download
# ---------------------------------------------------------------------------
with tab_data:
    t1, t2 = st.columns([1, 3])
    table_sort = t1.selectbox("Sort by", list(SORTS), key="table_sort")
    t2.caption("Tip: you can also click any column header to sort, and drag column edges to resize.")
    readable = {
        "time_local": "Time (CT)", "callsign": "Callsign", "airline": "Airline",
        "aircraft_type": "Aircraft", "runway": "Runway", "ga_alt_true_ft": "Lowest point (ft MSL)",
        "ga_groundspeed_kt": "Groundspeed (kt)", "minutes_to_landing": "Min. to landing",
        "prev_spacing_nm": "Spacing ahead (nm)", "prev_on_runway": "Aircraft ahead on runway",
        "factor": config.FACTOR_COLUMN_TITLE, "confidence": "Confidence", "evidence": "Evidence",
        "extra_minutes": "Extra minutes", "fuel_gal": "Extra fuel (gal)", "total_cost_usd": "Est. cost (USD)",
        "co2_kg": "CO₂ (kg)", "metar_raw": "METAR", "verified": "Manually verified",
        "atc_reason": "ATC-stated reason", "atc_match": "Rules match ATC",
    }
    columns = [c for c in readable if c in ev]
    table = sorted_events(table_sort)[columns].rename(columns=readable)
    table["Time (CT)"] = table["Time (CT)"].dt.strftime("%Y-%m-%d %H:%M")
    table["Aircraft ahead on runway"] = table["Aircraft ahead on runway"].map({1: "yes", 0: "no"})
    table["Manually verified"] = table["Manually verified"].map({1: "real", 0: "false detection"})
    table["ATC-stated reason"] = table["ATC-stated reason"].map(atc.REASONS)
    table["Rules match ATC"] = table["Rules match ATC"].map({True: "yes", False: "no"})
    st.dataframe(
        table, width="stretch", hide_index=True,
        column_config={
            "Est. cost (USD)": st.column_config.NumberColumn(format="$%d"),
            "Lowest point (ft MSL)": st.column_config.NumberColumn(format="%d"),
            "Extra fuel (gal)": st.column_config.NumberColumn(format="%d"),
            "CO₂ (kg)": st.column_config.NumberColumn(format="%d"),
            "Evidence": st.column_config.TextColumn(width="large"),
        })
    st.download_button("Download these rows as CSV", table.to_csv(index=False).encode(),
                       file_name="ord_go_arounds.csv", mime="text/csv")

# ---------------------------------------------------------------------------
# About: data, method, limitations (for anyone reviewing the project)
# ---------------------------------------------------------------------------
with tab_about:
    st.markdown("""
### What this is
Every go-around (aborted landing) at Chicago O'Hare detected in public flight-tracking data,
with the weather at the time, a **rule-inferred** likely contributing factor, and an estimated
cost to the airline. It updates automatically every morning.

### How it works
1. **Flight data:** adsb.lol's open daily archive of aircraft positions (about one per second near ORD).
2. **Detection:** each arrival's runway approach is found with the open-source `traffic` library;
   flights with two approaches and a climb between them are go-arounds. **Manual review: 67 of 68
   sampled detections were real (98.5%).**
3. **Weather:** the ORD METAR in effect at each go-around (Iowa Environmental Mesonet).
4. **Likely factor:** simple, published rules (windshear report, aircraft ahead still on the runway,
   spacing under 2.5 nm, gusts/crosswind, low visibility/ceiling, unstabilized approach).
5. **Cause check:** for a sample of recent go-arounds, the tower radio (LiveATC.net archives) is
   checked by ear and the stated reason compared with the rules. Only notes are kept, not audio.
6. **Cost:** extra minutes × (EUROCONTROL arrival fuel burn by aircraft category × weekly jet fuel
   price + Airlines for America non-fuel cost of $67.70/min).

### Limitations
- Factors are **not official causes**; only ATC and the crew know why a go-around was flown.
  The tower-radio check tests the rules on a sample; often no reason is said on frequency at all.
- Missed go-arounds (recall) can't be measured yet: there's no public list to compare against.
- Costs are a conservative estimate: passenger time, missed connections and knock-on delays are excluded.

Code and full method: the project's GitHub README.
""")
