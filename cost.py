"""
cost.py — Estimate what each go-around cost the airline.

A go-around turns a landing that was about a minute away into a full circuit
(typically 10-20 minutes) at low altitude. We estimate the cost of the EXTRA
time in the air, in four steps:

1. Extra minutes
     extra = (go-around -> landing time) - (time it would have taken to land
             normally from the go-around point)
   The normal-landing time is estimated from the 3-degree glide path: an
   aircraft h feet above the field is about h / 318 nautical miles from
   touchdown, flown at its groundspeed.

2. Fuel burned in those extra minutes, by aircraft category
   Aircraft type comes from the open tar1090-db aircraft database (transponder
   code -> ICAO type). Each type is placed in a category with EUROCONTROL's
   average fuel burn for the "arrival management" phase (manoeuvring near the
   airport before landing), Standard Inputs for Economic Analyses, Table 6.1:
       regional 19.9 kg/min, narrow body 35.2, wide body 85.2, business 7.7
   (Probably an UNDERESTIMATE: the first minute or two of a go-around climb
   uses much more thrust than normal arrival manoeuvring.)

3. Fuel cost
   Fuel kg -> US gallons (jet fuel ~3.04 kg/gal) x the U.S. Gulf Coast
   kerosene-type jet fuel spot price for that week (EIA, via FRED). Airlines
   actually pay into-plane prices with fees and hedging, so this is approximate.

4. Non-fuel operating cost
   Airlines for America: in 2024, U.S. passenger airlines' average direct
   operating cost was $100.76 per block minute, of which fuel was $33.06.
   The non-fuel part (crew, maintenance, aircraft ownership, other) is therefore
   $67.70 per minute, applied to the extra minutes. (An industry average:
   lower for regional jets, higher for widebodies.)

Also reported: CO2, at 3.16 kg CO2 per kg of jet fuel burned.

NOT included (would make the true cost higher): passengers' time, missed
connections and rebooking, crew duty-time knock-on effects, delays passed on to
the aircraft's next flights, and the extra thrust of the go-around climb.

Usage:  python cost.py          (costs every go-around without a cost yet)
        python cost.py --redo   (recomputes all, e.g. after a price update)
"""

import argparse
import gzip
import urllib.request
from datetime import datetime, timedelta, timezone

import pandas as pd

import config
import db

COST_MODEL_VERSION = "1.0"

AIRCRAFT_DB_URL = "https://github.com/wiedehopf/tar1090-db/raw/csv/aircraft.csv.gz"
AIRCRAFT_DB_FILE = config.DATA_DIR / "aircraft.csv.gz"
FUEL_PRICE_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=WJFUELUSGULF"
FUEL_PRICE_FILE = config.DATA_DIR / "jet_fuel_prices.csv"
FALLBACK_FUEL_PRICE_USD_GAL = 4.04   # EIA Gulf Coast spot, Nov 2026; used only if download fails

FUEL_BURN_KG_PER_MIN = {             # EUROCONTROL Standard Inputs, Table 6.1, arrival management
    "Regional": 19.9,
    "Narrow body": 35.2,
    "Wide body": 85.2,
    "Business": 7.7,
}
NON_FUEL_COST_PER_MIN = 100.76 - 33.06   # A4A 2024: total minus fuel = $67.70
KG_PER_US_GALLON = 3.04                  # jet fuel density ~0.80 kg/L
CO2_KG_PER_KG_FUEL = 3.16
GLIDE_FT_PER_NM = 318                    # 3-degree glide path

# ICAO type designator -> category. Prefixes are checked longest-first.
TYPE_PREFIXES = {
    "Regional": ["CRJ", "E135", "E145", "E170", "E175", "E75", "E190", "E195", "E290", "E295",
                 "AT4", "AT7", "DH8", "SF34", "J328"],
    "Narrow body": ["B37", "B38", "B39", "B73", "A31", "A32", "A19N", "A20N", "A21N", "BCS",
                    "B75", "MD8", "MD9", "B71", "C919"],
    "Wide body": ["B74", "B76", "B77", "B78", "A30", "A310", "A33", "A34", "A35", "A38", "MD11", "DC10"],
    "Business": ["GLF", "GLEX", "GL5", "GL7", "CL3", "CL6", "C25", "C5", "C6", "C7", "E55P", "E50P",
                 "LJ", "FA", "F2TH", "F900", "PC12", "BE", "H25", "PRM1", "HDJT"],
}


def category_of(type_code: str | None) -> str | None:
    if not type_code:
        return None
    best = None
    for category, prefixes in TYPE_PREFIXES.items():
        for p in prefixes:
            if type_code.startswith(p) and (best is None or len(p) > len(best[1])):
                best = (category, p)
    return best[0] if best else None


# ---------------------------------------------------------------------------
# Reference data (downloaded and cached in data/)
# ---------------------------------------------------------------------------

def refresh_if_old(path, url, max_age_days):
    """Download url to path if it's missing or older than max_age_days. Keeps the old copy on failure."""
    fresh = path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < max_age_days * 86400
    if fresh:
        return
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            data = r.read()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except Exception as e:
        print(f"  note: couldn't download {url} ({e}); using {'cached copy' if path.exists() else 'fallback'}")


def load_aircraft_types() -> dict[str, tuple[str, str]]:
    """icao24 (lowercase) -> (ICAO type code, description)."""
    refresh_if_old(AIRCRAFT_DB_FILE, AIRCRAFT_DB_URL, max_age_days=30)
    types = {}
    if not AIRCRAFT_DB_FILE.exists():
        return types
    with gzip.open(AIRCRAFT_DB_FILE, "rt", errors="replace") as f:
        for line in f:
            p = line.rstrip("\n").split(";")
            if len(p) > 4 and p[2]:
                types[p[0].lower()] = (p[2], p[4])
    return types


def load_fuel_prices() -> pd.Series:
    """Weekly U.S. Gulf Coast jet fuel spot price ($/gal), indexed by week-ending date."""
    refresh_if_old(FUEL_PRICE_FILE, FUEL_PRICE_URL, max_age_days=7)
    if not FUEL_PRICE_FILE.exists():
        return pd.Series(dtype=float)
    df = pd.read_csv(FUEL_PRICE_FILE)
    df.columns = ["date", "price"]
    df["date"] = pd.to_datetime(df["date"])
    df["price"] = pd.to_numeric(df["price"], errors="coerce")
    return df.dropna().set_index("date")["price"].sort_index()


def fuel_price_on(prices: pd.Series, when: pd.Timestamp) -> tuple[float, str]:
    """Price for the week containing `when` (latest week ending on or before it, else the newest)."""
    if prices.empty:
        return FALLBACK_FUEL_PRICE_USD_GAL, "fallback"
    day = when.tz_convert(None).normalize() if when.tzinfo else when.normalize()
    earlier = prices[prices.index <= day + timedelta(days=6)]
    if earlier.empty:
        return float(prices.iloc[0]), f"EIA week of {prices.index[0]:%Y-%m-%d}"
    return float(earlier.iloc[-1]), f"EIA week of {earlier.index[-1]:%Y-%m-%d}"


# ---------------------------------------------------------------------------
# The cost model for one event
# ---------------------------------------------------------------------------

def estimate(ev: dict, type_info, prices) -> dict:
    type_code, desc = type_info if type_info else (None, None)
    category = category_of(type_code) or "Narrow body"   # most ORD traffic; flagged below
    out = {"aircraft_type": type_code, "aircraft_desc": desc, "category": category,
           "category_assumed": type_code is None or category_of(type_code) is None}

    minutes = ev.get("minutes_to_landing")
    if minutes is None or pd.isna(minutes):
        return {**out, "extra_minutes": None}   # never seen landing: can't cost it

    # Time a normal landing would have taken from the go-around point.
    alt = ev.get("ga_alt_true_ft")
    if alt is None or pd.isna(alt):
        alt = ev.get("ga_alt_ft")
    gs = ev.get("ga_groundspeed_kt")
    height = max(0.0, (alt or config.AIRPORT_ELEV_FT) - config.AIRPORT_ELEV_FT)
    normal_minutes = (height / GLIDE_FT_PER_NM) / gs * 60 if gs and not pd.isna(gs) and gs > 0 else 1.0
    extra = max(0.0, minutes - normal_minutes)

    fuel_kg = extra * FUEL_BURN_KG_PER_MIN[category]
    fuel_gal = fuel_kg / KG_PER_US_GALLON
    price, price_source = fuel_price_on(prices, ev["go_around_time_utc"])
    fuel_cost = fuel_gal * price
    other_cost = extra * NON_FUEL_COST_PER_MIN
    return {**out,
            "extra_minutes": round(extra, 1),
            "fuel_kg": round(fuel_kg), "fuel_gal": round(fuel_gal),
            "fuel_price_usd_gal": round(price, 3), "fuel_price_source": price_source,
            "fuel_cost_usd": round(fuel_cost), "other_cost_usd": round(other_cost),
            "total_cost_usd": round(fuel_cost + other_cost),
            "co2_kg": round(fuel_kg * CO2_KG_PER_KG_FUEL)}


def main():
    parser = argparse.ArgumentParser(description="Estimate the airline cost of each go-around.")
    parser.add_argument("--redo", action="store_true", help="recompute every event")
    args = parser.parse_args()

    events = db.load_events(config.TRACKER_DB)
    conn = db.connect(config.TRACKER_DB)
    if not args.redo:
        done = {r[0] for r in conn.execute("SELECT event_id FROM event_costs")}
        events = events[~events.event_id.isin(done)]
    if events.empty:
        print("No events need a cost estimate.")
        return

    types = load_aircraft_types()
    prices = load_fuel_prices()
    n = 0
    for ev in events.to_dict("records"):
        c = estimate(ev, types.get(ev["icao24"]), prices)
        conn.execute("UPDATE events SET aircraft_type = ? WHERE event_id = ?", (c["aircraft_type"], ev["event_id"]))
        conn.execute(
            """INSERT OR REPLACE INTO event_costs
               (event_id, aircraft_desc, category, category_assumed, extra_minutes, fuel_kg, fuel_gal,
                fuel_price_usd_gal, fuel_price_source, fuel_cost_usd, other_cost_usd, total_cost_usd,
                co2_kg, model_version)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ev["event_id"], c["aircraft_desc"], c["category"], int(c["category_assumed"]),
             c["extra_minutes"], c.get("fuel_kg"), c.get("fuel_gal"), c.get("fuel_price_usd_gal"),
             c.get("fuel_price_source"), c.get("fuel_cost_usd"), c.get("other_cost_usd"),
             c.get("total_cost_usd"), c.get("co2_kg"), COST_MODEL_VERSION))
        n += 1
    conn.commit()
    conn.close()
    print(f"Cost estimated for {n} go-arounds (model {COST_MODEL_VERSION}).")


if __name__ == "__main__":
    main()
