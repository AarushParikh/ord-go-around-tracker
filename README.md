# ORD Go-Around Tracker

Detects go-arounds at Chicago O'Hare (KORD) from public ADS-B data, attaches the
weather in effect, infers a *likely* contributing factor with simple rules, and
shows it all in a Streamlit dashboard.

> **Status:** dashboard, draft rules and data fetcher are built; the fetcher is being
> deployed. Until detection runs on real data, the dashboard shows **demo data**
> (randomly generated, and clearly labelled as fake).

## Quick start (demo)

```bash
pip install -r requirements.txt
python make_demo_data.py      # builds data/demo.db with fake data
streamlit run app.py
```

When `data/tracker.db` (real data) exists, the dashboard uses it automatically.

## How it works

| Step | Script | What it does |
|---|---|---|
| 1 | `fetch_adsblol.py` | Each day, streams adsb.lol's public flight-history archive and keeps every position inside a box around ORD below 15,000 ft (about 1 point per second near the airport) in SQLite (`data/raw.db`). Runs daily on a free Google Cloud VM (`deploy/install_vm.sh`); `status.py` is the health check. `collector.py` (live OpenSky polling) is kept for running at home, since OpenSky blocks cloud servers. |
| 2 | `detect.py` | Rebuilds flights and detects go-arounds with the `traffic` library; counts arrivals for rates. *(to build)* |
| 3 | `weather.py` | Attaches the KORD METAR/SPECI in effect at each go-around (latest report at or before it, max 90 min old) from Iowa Environmental Mesonet, and uses the altimeter setting to correct ADS-B pressure altitudes. |
| 4 | `classify.py` | Rule-based likely contributing factor + confidence + evidence (rules v1.0). |
| 4b | `cost.py` | Estimated cost to the airline: extra minutes, fuel, operating cost, CO₂. |
| 5 | `app.py` | Dashboard: filters, rates, breakdowns, map, event detail. |

Shared pieces: `config.py` (paths, airport facts, labels), `airlines.py`
(callsign → airline), `db.py` (database tables and loaders).

## Data sources
- **adsb.lol** daily history archive (main source): aircraft tracks from a community network of ADS-B receivers. Data © adsb.lol contributors, [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
- **OpenSky Network** REST API (optional, `collector.py`): live state vectors; blocked from cloud servers, usable from a home machine.
- **Iowa Environmental Mesonet**: archived KORD METAR/SPECI reports.

## How go-arounds are detected
`detect.py`, one day at a time:
1. Split each aircraft's positions into flights (a 20-minute gap starts a new flight).
2. Keep flights that start in the air (arrivals); skip departures and taxiing.
3. Find where each flight was lined up with an ORD runway (`traffic`'s `aligned_on_ils`).
   An approach that ends on the ground is an **arrival** (the denominator for rates).
4. Flights with two or more approaches are checked with `traffic`'s built-in
   `go_around("KORD")`: two landing attempts with a climb in between.
5. The go-around point is the lowest point of the aborted approach. The "aircraft ahead"
   is the last arrival on the same runway; spacing is measured when it touched down.

**Detection precision (manual review):** 67 of 68 randomly sampled detections were real
go-arounds (**98.5%**; 95% confidence lower bound ≈ 92%). The sample spans September through
early December (38 from the first review, 30 drawn at random from Oct 1 onward). Each was
judged by eye from its track and altitude profile; the record is in `data/verify/verified.csv`.

False detections found so far, and the fixes:
- FDX9633 (2026-09-08) "landed" 0.1 min after its go-around: a data gap had faked a climb.
  Every real go-around took 9+ minutes to come back and land, so detections followed by a
  landing within 3 minutes are now discarded.
- FLC79 (2026-09-15, two events) is the FAA Flight Inspection callsign: an aircraft flying
  deliberate low approaches to test the ILS. Found because it was the cost outlier, not by
  the random review. `FLC` callsigns are now excluded.

**Not measured:** recall (how many real go-arounds are missed). There is no public list of
ORD go-arounds to compare against.

To review more: `python detect.py --plots 30`, fill in `data/verify/verify.csv`, then
`python detect.py --apply-verification data/verify/verify.csv`.

## How factors are inferred
`classify.py` (rules version 1.0) checks each piece of evidence. The strongest rule that fires
becomes the **likely contributing factor (rule-inferred)**, the next one the secondary factor.
If none fire, the event is `insufficient_data`, which is expected for many events.

| Factor | Rule | Confidence | Basis |
|---|---|---|---|
| Windshear reported | `WS`/`LLWS` in the METAR | high | Direct report (rare: US alerts usually go via ATC/ATIS) |
| Runway occupied | Aircraft ahead touched down 0–90 s before and hadn't slowed below 30 kt | medium | FAA reduced separation assumes ≤ 50 s average runway occupancy (Notice JO 7210.765) |
| Insufficient spacing | < 2.5 nm behind the aircraft ahead | medium | FAA minimum even under reduced separation on final (Notice JO 7210.765) |
| Gusty wind / crosswind | Gust spread ≥ 15 kt or crosswind ≥ 20 kt (any gust: low) | medium / low | METAR gusts mean ≥ 10 kt peak-to-lull (FMH-1 §5.4.4); 15/20 kt are this project's judgment |
| Low visibility / ceiling | Ceiling < 500 ft or visibility < 1 SM | low | Near instrument-landing minimums |
| High-energy approach | Below 1,000 ft: est. airspeed (groundspeed + headwind) > 170 kt, or descent > 1,000 ft/min | low | Flight Safety Foundation stabilized-approach criteria (Vref+20 kt, ≤ 1,000 ft/min by 1,000 ft) |

These are **not official causes**. Only ATC and the crew know why a go-around was flown.

### Checking the rules against the tower radio
`atc.py` tests the rules on a sample. For recent go-arounds it lists the tower frequency
(by runway, from the FAA airport diagram) and the 30-minute LiveATC.net archive file to open.
After listening, two things are noted in `data/atc/atc_reviews.csv`: who called the go-around
(tower / pilot) and the reason stated on frequency, if any. The dashboard then reports how often
the rule-inferred factor matched the stated reason.

This is done by ear on purpose: LiveATC keeps only 7 days of free archives and its terms forbid
automated downloading, so only notes are stored, never audio. Many go-arounds have no reason
stated on frequency; those are recorded but can't test the rules.

```
streamlit run atc_log.py   # logging page: one go-around at a time, click what you heard
python atc.py --score      # how often the rules matched the radio
```
On Windows, double-clicking `log_atc.bat` opens the logging page.

## How cost is estimated
`cost.py` estimates what each go-around cost the airline, from the **extra time in the air**:

| Step | Method | Source |
|---|---|---|
| Extra minutes | Go-around → landing time, minus the time a normal landing from that point would have taken (3° glide path at the aircraft's groundspeed) | detect.py |
| Aircraft type | Transponder code → ICAO type (e.g. B738, CRJ7) | tar1090-db (Mictronics aircraft database) |
| Fuel burn | Arrival-phase burn by category: regional 19.9, narrow body 35.2, wide body 85.2, business 7.7 kg/min | EUROCONTROL Standard Inputs for Economic Analyses, Table 6.1 |
| Fuel price | Weekly U.S. Gulf Coast jet fuel spot price for that week (~3.04 kg per gallon) | EIA, via FRED (series WJFUELUSGULF) |
| Non-fuel cost | $67.70 per minute for crew, maintenance, ownership and other ($100.76 total − $33.06 fuel, 2024) | Airlines for America, U.S. Passenger Carrier Delay Costs |
| CO₂ | 3.16 kg CO₂ per kg of fuel | ICAO standard factor |

First 12 days (Sept 1–12): median ≈ **$1,560** and ≈ 15 extra minutes per go-around.

**Likely an underestimate:** it leaves out passengers' time, missed connections and rebooking,
crew duty-time effects, delays passed on to later flights, and the extra thrust of the
go-around climb. The non-fuel cost is an industry average (lower for regional jets, higher
for widebodies), and spot fuel prices differ from what airlines actually pay.

## Known limitations
- Coverage depends on adsb.lol's volunteer receivers; near ORD it is dense (~1 s between points), but gaps are possible.
- Positions are stored at 1-second resolution; "runway occupied" stays capped at medium confidence until checked against real events.
- Missed go-arounds can't be measured (no public ground truth); only precision is measured.
- Groundspeed includes wind, so "high-energy approach" is a weak signal.
- ADS-B barometric altitude is pressure altitude (29.92 inHg). It is corrected with the METAR altimeter setting (about 1,000 ft per inHg), which is a standard approximation, not an exact conversion.
- "Runway occupied" is inferred: the aircraft ahead touched down 0-90 s before the go-around and hadn't slowed below 30 kt. There is no runway-exit data.
- METAR wind is true north and runway numbers are magnetic (a few degrees apart at ORD).
- Sample sizes per airline/runway are small; airlines under 500 arrivals are hidden from rate charts.
