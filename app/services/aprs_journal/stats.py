"""APRS journal statistics: what the collected numbers say about one period or one month (numbers only, no text).

The result is a plain dict of aggregates and callsigns, safe to keep and to publish later: no times of other
stations' events, no positions, no routes (the user, 2026-11-25). The report is about the whole network in the
area; the station's own receivers and the remote receive page are only sources, never compared with each other.

Who is "ours" is decided by behaviour, not by the call district (the districts are a convention, the user): a
station with a fixed position in the area, any station whose base callsign has one, and any station seen in the
area on many recent days is local. Guests are the others - usually mobile.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from app.db import fetch_all, fetch_one
from app.services.aprs_journal import optout, periods, uhf
from app.services.aprs_journal.area import distance_km, in_silesia
from app.services.aprs_journal.collector import base_call, callsign_km, own_call

POLISH_PREFIXES = ("SP", "SQ", "SR", "SN", "SO", "3Z", "HF")
CWOP_RE = re.compile(r"^[A-Z]W\d{4}$")
# 70 cm FM (432,500 MHz) next to 2 m, LoRa and the internet: stations a 70 cm gateway put into the network (SQ9KFZ,
# 2026-12-29; the gateways in data/dziennik/bramki-70cm.txt).
SYSTEMS = ("2m", "lora", "uhf", "net")
# A station a 70 cm gateway heard in this many last periods (this one included) and no other ear heard directly in
# them is on 70 cm alone: frames of the mixed gateways (70 cm and 2 m under one callsign) count on 70 cm FM for it.
UHF_MEMORY_DAYS = 30
LOCAL_DAYS = 30  # the window for "has a home here" and "is here often"
REGULAR_DAYS = 8  # in the area on this many of the last LOCAL_DAYS periods: one of ours, whatever the callsign
NEW_HISTORY = 14  # periods of history before anybody is called new
RETURN_GAP = 14  # back after this many days of silence
MISSING_HISTORY = 10
MISSING_SILENT = 3  # regulars not heard for this many periods
FIXED_RATE_PER_DAY = 144  # a fixed station more often than every 10 minutes
TELEMETRY_PER_DAY = 288  # telemetry more often than every 5 minutes
MOBILE_MIN_GAP_S = 15
REPEATS_LIMIT = 10
BASELINE_PERIODS = 5
BASELINE_FACTOR = 3.0
# The nominal series of supply voltages (the user's electrician friend, 2026-11-25): which battery it is comes from
# the highest reading of the day - 3 V is a 3,7 V cell, 7 V a 7,4 V pack, 11 V a 12-14 V battery. Per kind: empty and
# full (how discharged it is - the order of the "low" list), the warning line and a big swing within one day.
# 5 V is USB power, not a battery: never judged, like readings outside every range.
SERIES: dict[str, dict[str, float]] = {
    "liion": {"empty": 3.0, "full": 4.2, "low": 3.5, "swing": 0.3},   # 1S, 2,8-4,4 V
    "2s": {"empty": 6.0, "full": 8.4, "low": 7.0, "swing": 0.5},      # 5,6-8,9 V
    "12v": {"empty": 11.5, "full": 12.7, "low": 11.8, "swing": 0.6},  # 8,9-15,5 V (lead, LiFePO4 4S, 3S)
    "24v": {"empty": 23.0, "full": 25.4, "low": 23.6, "swing": 1.0},  # 20-31 V
}
LOW_LIION, LOW_12V, LOW_24V = SERIES["liion"]["low"], SERIES["12v"]["low"], SERIES["24v"]["low"]
# The station's own solar station(s): always in the daily report, also when all is well or nothing came
# (2026-11-25); listed in data/dziennik/obserwowane-znaki.txt since 2026-11-30 (no callsign in the code).
_WATCHED: tuple[str, ...] = ()
# A battery value that never moved: at least this many readings over at least this many hours.
BATTERY_STUCK_READINGS = 6
BATTERY_STUCK_SPAN_H = 12
COVERAGE_WARN = 0.9
RECORD_HISTORY = 7
TOP = 3
GATEWAYS_SHOWN = 5  # gateways named in the line of internet messages put on the air
STUCK_SPAN_H = 18  # a weather value that has not moved for this long
STUCK_MIN_READINGS = 48
# Snow (the user, 2026-11-28): an IMGW warning about snow heard on the air AND most WX stations in frost with a
# humidity of 90% or more for some hours (26/27.11: 13 h over 60% of the stations; 28.11: at most 26%).
SNOW_RE = re.compile(r"(?i)\bśnie|\bsnie|\bsnow|zawiej|zamie[ćc]")
SNOW_T_MAX = 0.5
SNOW_RH_MIN = 90.0
SNOW_SHARE = 0.6
SNOW_MIN_HOURS = 6
SNOW_MIN_STATIONS = 10
GAUGES_DRY_MM = 0.2  # a rain gauge that showed no more than this the whole day stayed dry
FROZEN_LOOKBACK_DAYS = 7  # an anemometer on zero in frost that measured wind in these days before
FROZEN_MIN_WINDY = 3
SOLAR_HISTORY_DAYS = 7  # a solar battery that charged by day before and does not now
SOLAR_HISTORY_MIN = 3
SOLAR_FLAT_SHARE = 0.25
SOLAR_RISE_MIN = {"liion": 0.05, "2s": 0.1, "12v": 0.3, "24v": 0.6}
# The symbols of a station that stays put (house, digipeater, iGate, weather, repeater, yagi): one of them on the
# move is worth a note; a car or a tracker never (LoRa trackers send no course: "stationary" to the parser).
FIXED_SYMBOL_CODES = frozenset("-#&_ry")
# The mean temperature of the day: stations with at least AVG_MIN_HOURS hours of readings, at least AVG_MIN_STATIONS
# of them, the ones further than AVG_OUTLIER_C from the median left out (a broken sensor pulls a mean far away).
AVG_MIN_HOURS = 12
AVG_MIN_STATIONS = 3
AVG_OUTLIER_C = 10.0
# Traps in the weather data (2026-11-26): a single reading far off its neighbours in time is a glitch; the coldest /
# warmest station must agree with the stations within NEIGHBOUR_KM (its mean within AVG_OUTLIER_C of theirs) - a
# broken sensor or one sending Celsius in the Fahrenheit field is no record.
SPIKE_C = 5.0
SPIKE_AGREE_C = 2.0
# One mean-wind reading this strong between two readings at least WIND_SPIKE_FACTOR times weaker is the sensor (the
# user, 2026-11-29: SR9WXY on Babia Gora 0 -> 52 m/s -> 0 with the vane stuck at north).
WIND_SPIKE_MS = 20.0
WIND_SPIKE_FACTOR = 4.0
# A gust over GUST_SANE_MIN and more than GUST_FACTOR_MAX times the mean wind of the same reading is the sensor
# (gusts reach ~1.5-2.5 times the mean wind, up to ~3 on a windy summit), 2026-11-27.
GUST_SANE_MIN = 15.0
WINDY_MS = 15.0  # a station with a gust this strong counts for the wind topic (it needs several: 2026-12-04)
GUST_FACTOR_MAX = 4.0
GUST_CALM_MS = 2.0
NEIGHBOUR_KM = 40.0
NEIGHBOUR_MIN_HOURS = 3
# A sensor in the sun (no radiation shield): hours this much warmer than the stations around don't count, when
# they are at most SUN_MAX_SHARE of the station's hours (SP9UVG-13, 01.12: +10..+15 C at 10-12, normal at night).
SUN_EXCESS_C = 8.0
SUN_MAX_SHARE = 0.5
SUN_DAY_HOURS = (8, 17)  # local: readings in these hours = the sun; others just "warmer than around"
# Bad positions named only when repeated: one broken frame is a transmission error (2026-11-26).
BAD_MIN_FRAMES = 3
# A corrupted copy of a callsign (LSQ9MLW-9 next to SQ9MLW-9, 2026-11-26): at most COPY_MAX_FRAMES frames, one
# character off a callsign with the same SSID and at least COPY_SOURCE_MIN_FRAMES frames that day, the same radio
# or no valid callsign shape - not a station of its own.
COPY_MAX_FRAMES = 2
COPY_SOURCE_MIN_FRAMES = 5
# A direct reception from farther than this is a wrong position, not a DX - REPEAT, a transmitter in Silesia with a
# position in Virginia, "7465 km" (2026-11-27). Real tropospheric ducting up to it stays.
DX_MAX_KM = 1500.0
PROPER_CALL_RE = re.compile(r"^(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{3,9}$")
DEFAULT_CALLS = {"N0CALL", "NOCALL", "MYCALL"}
# Path aliases are never a callsign: WIDE1 as a sender was one broken frame (27.11, 2026-11-28).
PATH_ALIAS_RE = re.compile(r"^(?:WIDE|TRACE|RELAY|ECHO|GATE|TEMP)\d*$")
# A misfit on the air is named from this many receptions on the radio - one frame is a transmission error.
MISFIT_MIN_HEARD = 3
CALL_SHAPE_RE = re.compile(r"^(?:[A-Z]{1,2}[0-9]{1,2}[A-Z]{1,4}|[0-9][A-Z][0-9][A-Z]{1,3})$")
# A thermometer indoors (the "buddy check" of weather networks such as MADIS for CWOP, the user 2026-11-25): for at
# least INDOOR_HOURS_SHARE of the hours more than INDOOR_DIFF_C warmer than the median of its neighbours within
# INDOOR_RADIUS_KM (at least INDOOR_NEIGHBOURS of them), and its own day hardly moves (range under INDOOR_RANGE_C).
INDOOR_RADIUS_KM = 30.0
INDOOR_NEIGHBOURS = 3
INDOOR_DIFF_C = 6.0
INDOOR_HOURS_SHARE = 0.75
INDOOR_MIN_HOURS = 6
INDOOR_RANGE_C = 4.0
DRY_POINTS = 30.0  # humidity this much lower than the neighbours: shown as a hint, never required
# A battery getting weaker (the user 2026-11-25): the daily minimum of the last TREND_DAYS periods (at least
# TREND_MIN_DAYS of them) fell on TREND_MIN_DECLINES days and by TREND_DROP of its kind; frost below 0 is noted.
TREND_DAYS = 7
TREND_MIN_DAYS = 5
TREND_MIN_DECLINES = 4
TREND_DROP = {"liion": 0.1, "2s": 0.2, "12v": 0.3, "24v": 0.6}
TREND_ETA_DAYS = 14
FROST_RADIUS_KM = 20.0


# Callsigns the journal never names (data/dziennik/pomijane-znaki.txt, the user 2026-11-25), read at the start of
# daily() and monthly(): they still count in the totals, but no ranking or line names them.
_HIDDEN: frozenset[str] = frozenset()


def proper_callsign(call: str) -> bool:
    """A callsign as amateurs have it - letters and digits, at least one of each (special event calls like HF100PZK
    too) - or a CWOP weather ID; REPEAT, NOCALL, N0CALL or a telemetry name like ER-SR9PS are none (2026-11-27)."""
    if is_cwop(call):
        return True
    base = base_call(call)
    return bool(PROPER_CALL_RE.match(base)) and base not in DEFAULT_CALLS and not PATH_ALIAS_RE.match(base)


def _named(call: str) -> bool:
    """May the report name this station in its lists: not on the user's list of hidden calls and a proper callsign
    (a source without one is named only in the anomalies)."""
    return not optout.is_hidden(call, _HIDDEN) and proper_callsign(call)


def _epoch(value: str) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ------------------------------------------------------------------------------------------------ loading
def _one_off(a: str, b: str) -> bool:
    """One character changed, added or lost."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:index] + long_[index + 1:] == short for index in range(len(long_)))


def corrupted_copies(rows: dict[str, dict[str, Any]]) -> set[str]:
    """Callsigns that are a corrupted copy of a station active that day: at most COPY_MAX_FRAMES frames, one character
    off a callsign with the same SSID and COPY_SOURCE_MIN_FRAMES or more frames, and either no valid callsign shape
    or (with a single frame) the same radio. LSQ9MLW-9 (1 frame) next to SQ9MLW-9, both AT-D878 (2026-11-25)."""
    strong: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for call, row in rows.items():
        if int(row.get("n", 0)) >= COPY_SOURCE_MIN_FRAMES:
            base, _dash, ssid = call.partition("-")
            strong[ssid].append((base, call))
    copies = set()
    for call, row in rows.items():
        frames = int(row.get("n", 0))
        if frames > COPY_MAX_FRAMES:
            continue
        base, _dash, ssid = call.partition("-")
        for other_base, other in strong.get(ssid, ()):
            if other_base == base or not _one_off(base, other_base):
                continue
            same_radio = bool(row.get("dev")) and row.get("dev") == rows[other].get("dev") and frames <= 1
            if not CALL_SHAPE_RE.match(base) or same_radio:
                copies.add(call)
                break
    return copies


def _rows(period: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in fetch_all("SELECT call, frames, in_area, fixed, mobile, data_json FROM journal_station_period "
                         "WHERE period_key = ?", (period,)):
        try:
            data = json.loads(row["data_json"] or "{}")
        except ValueError:
            data = {}
        data.update({"n": int(row["frames"] or 0), "in_area": int(row["in_area"] or 0),
                     "fixed": int(row["fixed"] or 0), "mobile": int(row["mobile"] or 0)})
        result[str(row["call"])] = data
    return result


def _links(period: str) -> list[tuple[str, str, str, int, int]]:
    return [(str(r["hearer"]), str(r["kind"]), str(r["call"]), int(r["seen"] or 0), int(r["direct"] or 0))
            for r in fetch_all("SELECT hearer, kind, call, seen, direct FROM journal_link_period WHERE period_key = ?",
                               (period,))]


def _meta(period: str) -> dict[str, Any]:
    row = fetch_one("SELECT data_json FROM journal_period_meta WHERE period_key = ?", (period,))
    try:
        return json.loads(row["data_json"]) if row is not None else {}
    except ValueError:
        return {}


def stored_stats(kind: str, key: str) -> dict[str, Any] | None:
    row = fetch_one("SELECT stats_json FROM journal_reports WHERE kind = ? AND period_key = ?", (kind, key))
    if row is None:
        return None
    try:
        return json.loads(row["stats_json"])
    except ValueError:
        return None


def observed(period: str) -> bool:
    """The journal read frames itself in this period: only such a period is a day (a report, history, a comparison)."""
    return fetch_one("SELECT 1 AS x FROM journal_station_period WHERE period_key = ? AND frames > 0 LIMIT 1",
                     (period,)) is not None


def history_days(period: str) -> int:
    row = fetch_one("SELECT COUNT(DISTINCT period_key) AS n FROM journal_station_period WHERE period_key < ? "
                    "AND frames > 0", (period,))
    return int(row["n"] or 0) if row is not None else 0


def is_cwop(call: str) -> bool:
    return bool(CWOP_RE.match(str(call or "").upper()))


def is_polish(call: str) -> bool:
    return str(call or "").upper().startswith(POLISH_PREFIXES)


# ------------------------------------------------------------------------------------------------ one period
class Period:
    """The collected rows of one period, classified: area, systems, local or guest."""

    def __init__(self, key: str, *, own: str | None = None, now: float | None = None) -> None:
        self.key = key
        self.now = now  # a period still running: listening is judged up to now
        self.own = (own if own is not None else own_call()).upper()
        self.rows = _rows(key)
        self.copies = corrupted_copies(self.rows)  # LSQ9MLW-9 next to SQ9MLW-9: not a station (2026-11-26)
        for call in self.copies:
            self.rows.pop(call, None)
        self.links = [link for link in _links(key) if link[0] not in self.copies and link[2] not in self.copies]
        self.meta = _meta(key)
        self.hours = periods.hours(key)
        self._classify()

    # classification
    def _positioned_in_area(self, call: str) -> bool:
        row = self.rows.get(call)
        return bool(row and row.get("rlat") is not None and in_silesia(row["rlat"], row["rlon"]))

    def _classify(self) -> None:
        rows = self.rows
        igate_lora = {call for call, row in rows.items() if "lora" in str(row.get("dev") or "").lower()}
        listed = uhf.load()
        uhf_gateways, mixed = listed.gateways, listed.mixed
        self.uhf_only = self._uhf_only(listed)
        gated: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        direct_hearers: dict[str, set[str]] = defaultdict(set)
        for hearer, kind, call, seen, direct in self.links:
            if kind == "igate":
                gated[call][hearer] += seen
            if kind in ("igate", "rxd") and direct:
                direct_hearers[call].add(hearer)
        # Receivers in the area by base callsign: a receive page or an iGate may beacon under another SSID.
        area_bases = {base_call(call) for call in rows if self._positioned_in_area(call)}
        start = periods.shift(self.key, -LOCAL_DAYS)
        home_bases = {base_call(r["call"]) for r in fetch_all(
            "SELECT DISTINCT call FROM journal_station_period WHERE period_key >= ? AND period_key <= ? AND fixed = 1",
            (start, self.key))}
        regular = {str(r["call"]) for r in fetch_all(
            "SELECT call, COUNT(*) AS days FROM journal_station_period WHERE period_key >= ? AND period_key < ? "
            "AND in_area = 1 GROUP BY call HAVING days >= ?", (start, self.key, REGULAR_DAYS))}
        self.systems: dict[str, set[str]] = {call: set() for call in rows}
        self.primary: dict[str, str] = {}
        self.area: set[str] = set()
        self.local: set[str] = set()
        self.guests: set[str] = set()
        for call, row in rows.items():
            counts = {"2m": float(row.get("rf2m", 0) + row.get("dlm2m", 0)),
                      "lora": float(row.get("rflora", 0) + row.get("dlmlora", 0)), "uhf": 0.0, "net": 0.0}
            for igate, seen in gated.get(call, {}).items():
                if igate in uhf_gateways or (igate in mixed and call in self.uhf_only):
                    counts["uhf"] += seen
                elif row.get("lora") and not (row.get("rf2m") or row.get("dlm2m")):
                    counts["lora"] += seen
                elif igate in igate_lora:
                    counts["lora"] += seen
                else:
                    counts["2m"] += seen
            if call in uhf_gateways:
                # The 70 cm gateway itself transmits on 70 cm; what it sends on 2 m goes out under its 2 m callsign.
                counts = {"2m": 0.0, "lora": 0.0, "uhf": float(max(1, int(row.get("n", 0)))), "net": 0.0}
            elif counts["uhf"]:
                # Heard on 70 cm: its frames passed on to 2 m by the gateway's own 2 m digipeater are no 2 m
                # transmissions of the station (the user, 2026-12-29: "żeby nie podbijały 2 m").
                moved = min(float(row.get("x70", 0)), counts["2m"])
                counts["2m"] -= moved
                counts["uhf"] += moved
            if not (counts["2m"] or counts["lora"] or counts["uhf"]):
                counts["net"] = float(row.get("net", 0) + row.get("cwop", 0))
            self.systems[call] = {system for system, value in counts.items() if value > 0}
            self.primary[call] = max(counts, key=lambda system: counts[system]) if any(counts.values()) else "net"
            inside = bool(row.get("in_area"))
            if not inside and not row.get("pos"):
                # No position: here when a receiver in the area heard it directly, or when it has a home here.
                heard_here = any(base_call(hearer) in area_bases for hearer in direct_hearers.get(call, ()))
                inside = heard_here or base_call(call) in home_bases
            if not inside:
                continue
            self.area.add(call)
            if row.get("fixed") or base_call(call) in home_bases or call in regular:
                self.local.add(call)
            else:
                self.guests.add(call)

    # views
    def _uhf_only(self, listed: uhf.Gateways) -> set[str]:
        """Stations on 70 cm alone: a 70 cm gateway heard them in the last UHF_MEMORY_DAYS periods and no other ear
        (the own radios, the receive page, any iGate but the 70 cm and mixed ones) heard them directly in that time.
        SQ9ONP (2026-12-29): 1.7 km from the own radio and never heard on 2 m in 82 days, yet counted on 2 m because
        SP9ARL, SP9SKP-10 and SP9WPN-11 - mixed gateways - put it into the network more often than SR9KFZ-2."""
        if not listed.gateways or not listed.mixed:
            return set()
        start = periods.shift(self.key, -(UHF_MEMORY_DAYS - 1))
        gateways = sorted(listed.gateways)
        heard = sorted({str(r["call"]) for r in fetch_all(
            "SELECT DISTINCT call FROM journal_link_period WHERE period_key >= ? AND period_key <= ? "
            f"AND kind = 'igate' AND hearer IN ({','.join('?' * len(gateways))})", (start, self.key, *gateways))})
        ears = listed.gateways | listed.mixed
        elsewhere: set[str] = set()
        for index in range(0, len(heard), 400):
            chunk = heard[index:index + 400]
            for r in fetch_all(
                    "SELECT DISTINCT call, hearer, kind FROM journal_link_period WHERE period_key >= ? AND period_key <= ? "
                    f"AND direct > 0 AND kind IN ('igate', 'rxd') AND call IN ({','.join('?' * len(chunk))})",
                    (start, self.key, *chunk)):
                if r["kind"] == "rxd" or str(r["hearer"]) not in ears:
                    elsewhere.add(str(r["call"]))
        return set(heard) - elsewhere - set(listed.gateways)

    def stations(self) -> list[str]:
        """Amateur stations in the area (the CWOP weather stations are counted with the weather only)."""
        return sorted(call for call in self.area if not is_cwop(call))

    def row(self, call: str) -> dict[str, Any]:
        return self.rows.get(call, {})

    def totals(self) -> dict[str, Any]:
        stations = self.stations()
        result: dict[str, Any] = {"stations": len(stations), "frames": sum(self.row(c).get("n", 0) for c in stations)}
        for system in SYSTEMS:
            members = [call for call in stations if system in self.systems.get(call, set())]
            result[system] = {"stations": len(members),
                              "frames": sum(self.row(c).get("n", 0) for c in stations if self.primary.get(c) == system)}
        hearers = defaultdict(set)
        for hearer, kind, call, _seen, _direct in self.links:
            if kind in ("igate", "digi") and hearer in self.area:
                hearers[kind].add(hearer)
        # Each station once, by its main system: the parts of one whole (the chart "where the stations transmit").
        main = Counter(self.primary.get(call, "net") for call in stations)
        result["primary"] = {system: int(main.get(system, 0)) for system in SYSTEMS}
        result["digis"] = len(hearers["digi"])
        result["igates"] = len(hearers["igate"])
        result["wx"] = len([c for c in self.area if self.row(c).get("wx")])
        result["guests"] = len([c for c in self.guests if not is_cwop(c)])
        result["foreign"] = len([c for c in self.guests if not is_cwop(c) and not is_polish(c)])
        result["multi"] = self.multi_system()
        return result

    def multi_system(self) -> dict[str, Any]:
        """The same callsign (without SSID) in several systems (the user, 2026-11-26): operators with separate
        stations on 2 m, LoRa and the internet - each SSID counts by its main system, so one cross-band gateway
        alone does not make a callsign "several systems"."""
        by_base: dict[str, set[str]] = defaultdict(set)
        for call in self.stations():
            by_base[base_call(call)].add(self.primary.get(call, "net"))
        multi = {base: systems for base, systems in by_base.items() if len(systems) >= 2}
        combos: Counter[str] = Counter("+".join(s for s in SYSTEMS if s in systems) for systems in multi.values())
        named = sorted((base for base in multi if not optout.is_hidden_base(base, _HIDDEN)),
                       key=lambda base: (-len(multi[base]), base))
        return {"count": len(multi), "combos": dict(combos),
                "examples": [{"call": base, "systems": [s for s in SYSTEMS if s in multi[base]]} for base in named[:3]]}

    def coverage(self) -> dict[str, Any]:
        buckets = set(int(b) for b in self.meta.get("b") or [])
        start, end = periods.bounds(self.key)
        until = min(end, self.now) if self.now is not None else end
        expected = max(1, int(round((until - start) / 600)))
        present = len([b for b in buckets if 0 <= b < expected])
        longest = run = 0
        for bucket in range(expected):
            if bucket in buckets:
                run = 0
            else:
                run += 1
                longest = max(longest, run)
        return {"share": round(present / expected, 3), "gap_h": round(longest * 600 / 3600, 1), "frames":
                int(self.meta.get("frames") or 0), "unparsed": int(self.meta.get("unparsed") or 0)}

    def listened_seconds(self) -> float:
        """How long the station actually listened in this period (10 minute buckets with frames)."""
        return max(600.0, 600.0 * len(set(int(b) for b in self.meta.get("b") or [])))


def period_totals(key: str) -> dict[str, Any] | None:
    stored = stored_stats("daily", key)
    if stored and stored.get("totals"):
        return {"totals": stored["totals"], "coverage": stored.get("coverage") or {}}
    if not observed(key):
        return None
    period = Period(key)
    return {"totals": period.totals(), "coverage": period.coverage()}


# ------------------------------------------------------------------------------------------------ sections
def _top(items: list[tuple[str, float]], count: int = TOP) -> list[tuple[str, float]]:
    """The biggest first - hidden callsigns left out, so the next station takes their place."""
    return sorted((item for item in items if _named(item[0])), key=lambda item: (-item[1], item[0]))[:count]


def _talk(period: Period) -> dict[str, Any]:
    stations = period.stations()
    rf = [c for c in stations if period.systems.get(c, set()) & {"2m", "lora", "uhf"}]
    listened = period.listened_seconds()
    day_share = max(0.05, listened / 86400.0)
    talkers = [{"call": c, "frames": n} for c, n in _top([(c, period.row(c).get("n", 0)) for c in stations])]
    baseline_rows = fetch_all(
        "SELECT call, frames FROM journal_station_period WHERE period_key >= ? AND period_key < ? AND frames > 0",
        (periods.shift(period.key, -LOCAL_DAYS), period.key))
    history: dict[str, list[int]] = defaultdict(list)
    for row in baseline_rows:
        history[str(row["call"])].append(int(row["frames"]))
    too_much: list[dict[str, Any]] = []
    for call in rf:
        if not _named(call):
            continue
        row = period.row(call)
        frames = int(row.get("n", 0))
        reason: dict[str, Any] | None = None
        positions = int(row.get("pos", 0))  # beacons and weather reports; telemetry and status are judged apart
        if not row.get("mobile") and positions > FIXED_RATE_PER_DAY * day_share:
            reason = {"why": "fixed_rate", "every_s": round(listened / max(1, positions))}
        if int(row.get("tel", 0)) > TELEMETRY_PER_DAY * day_share:
            reason = {"why": "telemetry", "every_s": round(listened / max(1, int(row["tel"])))}
        if row.get("mobile") and frames >= 50 and float(row.get("gap") or 999) < MOBILE_MIN_GAP_S:
            reason = {"why": "mobile_fast", "gap_s": round(float(row["gap"]))}
        if int(row.get("rep", 0)) >= REPEATS_LIMIT:
            reason = {"why": "repeats", "repeats": int(row["rep"])}
        past = history.get(call, [])
        if len(past) >= BASELINE_PERIODS and frames >= 50:
            normal = statistics.median(past)
            if normal > 0 and frames > BASELINE_FACTOR * normal:
                reason = reason or {"why": "x_normal"}
                reason["x"] = round(frames / normal, 1)
        if reason:
            too_much.append({"call": call, "frames": frames, **reason})
    too_much.sort(key=lambda item: (-float(item.get("x") or 0), -item["frames"], item["call"]))
    rare = sorted(c for c in stations if 1 <= period.row(c).get("n", 0) <= 2)
    named_rare = [c for c in rare if _named(c)]
    return {"talkers": talkers, "too_much": too_much[:5], "rare": {"count": len(rare), "calls": named_rare[:6]}}


def _mobile_km(period: Period) -> dict[str, float]:
    """Kilometres per callsign (the user, 2026-11-25): its SSIDs one after another add up (-6 in the morning, -8 later),
    at the same time they do not (two trackers in one car) - see collector.callsign_km. A closed period keeps the
    result in its meta (the time windows are gone by then)."""
    frozen = period.meta.get("kmc")
    if isinstance(frozen, dict):
        merged = {str(call): float(km) for call, km in frozen.items()}
    else:
        merged = callsign_km((call, period.row(call)) for call in period.stations())
    return {call: km for call, km in merged.items() if km >= 1.0}


def _km(period: Period) -> dict[str, Any]:
    items = list(_mobile_km(period).items())
    named = [(c, km) for c, km in items if not optout.is_hidden_base(c, _HIDDEN)]  # the total still counts everybody
    return {"top": [{"call": c, "km": int(round(km))} for c, km in _top(named)],
            "total": int(round(sum(km for _c, km in items))), "stations": len(items)}


def _ears(period: Period) -> dict[str, Any]:
    heard: dict[tuple[str, str], set[str]] = defaultdict(set)
    for hearer, kind, call, _seen, _direct in period.links:
        if kind in ("igate", "digi") and hearer in period.area and not is_cwop(call):
            heard[(kind, hearer)].add(call)
    result: dict[str, Any] = {}
    for kind in ("igate", "digi"):
        items = [(hearer, float(len(calls))) for (k, hearer), calls in heard.items() if k == kind]
        result[kind] = [{"call": c, "stations": int(n)} for c, n in _top(items)]
    return result


def _dx(period: Period) -> dict[str, Any]:
    best: dict[str, dict[str, Any]] = {}
    listed = uhf.load()
    for hearer, kind, call, _seen, direct in period.links:
        if kind not in ("igate", "rxd") or not direct or not (_named(call) and _named(hearer)):
            continue
        station, receiver = period.row(call), period.row(hearer)
        if station.get("mobile") or receiver.get("mobile"):
            continue  # only fixed stations: a distance never tells where somebody drove
        if station.get("rlat") is None or receiver.get("rlat") is None:
            continue
        if call not in period.area and hearer not in period.area:
            continue
        km = distance_km(station["rlat"], station["rlon"], receiver["rlat"], receiver["rlon"])
        system = period.primary.get(call, "2m")
        if kind == "igate" and (hearer in listed.gateways or (hearer in listed.mixed and call in period.uhf_only)):
            system = "uhf"  # heard by the 70 cm gateway: a 70 cm reception, whatever the station's main system
        elif system == "uhf":
            system = "2m"  # a 70 cm station heard by an ear on 2 m (2026-12-29)
        if system == "net" or km < 1 or km > DX_MAX_KM:
            continue  # beyond DX_MAX_KM: a wrong position (see _rf_misfits), not a DX
        if system not in best or km > best[system]["km"]:
            best[system] = {"call": call, "hearer": hearer, "km": int(round(km))}
    return best


def _rf_misfits(period: Period) -> tuple[list[dict[str, Any]], list[str]]:
    """Heard on the air by a receiver in the area, yet (a) giving a position farther than DX_MAX_KM - heard
    directly, so the position is wrong - or (b) sending without a proper callsign (REPEAT, 2026-11-27). Named here
    even without a proper callsign; the user's hidden calls stay hidden."""
    # Not misfits (2026-11-28): sources that come from the internet - APRS-IS services like ANSRVR, MAIL, OTA or
    # REPEAT, put on the air by some gateway - and anything heard fewer than MISFIT_MIN_HEARD times on the radio (one
    # broken frame with WIDE1 as its sender).
    heard: dict[str, int] = defaultdict(int)
    for call, row in period.rows.items():  # the own receivers and the remote receive page
        heard[call] += sum(int(row.get(name, 0)) for name in ("rf2m", "rflora", "dlm2m", "dlmlora"))
    far: dict[str, int] = {}
    candidates: set[str] = set()
    for hearer, kind, call, seen, direct in period.links:
        if kind not in ("igate", "rxd", "digi") or hearer not in period.area:
            continue
        heard[call] += int(seen)
        candidates.add(call)
        station, receiver = period.row(call), period.row(hearer)
        if kind == "digi" or not direct or station.get("rlat") is None or receiver.get("rlat") is None:
            continue
        km = distance_km(station["rlat"], station["rlon"], receiver["rlat"], receiver["rlon"])
        if km > DX_MAX_KM:
            far[call] = max(far.get(call, 0), int(round(km)))
    candidates |= {call for call, row in period.rows.items() if row.get("rf2m") or row.get("rflora")}

    def misfit(call: str) -> bool:
        row = period.row(call)
        return (not optout.is_hidden(call, _HIDDEN) and not is_cwop(call) and not row.get("net")
                and heard[call] >= MISFIT_MIN_HEARD)

    no_call = sorted(call for call in candidates if not proper_callsign(call) and misfit(call))
    items = [{"call": call, "km": km} for call, km in sorted(far.items(), key=lambda item: (-item[1], item[0]))
             if misfit(call)]
    return items[:TOP], no_call[:5]


def battery_series(vmax: float) -> str | None:
    """The kind of supply by the highest reading of the day (the nominal series): "liion" (a 3,7 V cell), "usb"
    (5 V), "2s" (a 7,4 V pack), "12v", "24v" - None when it fits none of them."""
    if 2.8 <= vmax <= 4.4:
        return "liion"
    if 4.4 < vmax <= 5.6:
        return "usb"
    if 5.6 < vmax < 8.9:
        return "2s"
    if 8.9 <= vmax <= 15.5:
        return "12v"
    if 20.0 <= vmax <= 31.0:
        return "24v"
    return None


def _battery_kind(vmax: float) -> tuple[str | None, float, float]:
    """The battery by its highest reading: (kind, too low below, a big swing within the day); (None, 0, 0) for USB
    power and unknown kinds - those are never judged."""
    kind = battery_series(vmax)
    if kind not in SERIES:
        return None, 0.0, 0.0
    return kind, SERIES[kind]["low"], SERIES[kind]["swing"]


def charge_level(kind: str, volts: float) -> float:
    """How full by the series: 0 = empty, 1 = full (below 0: under "empty")."""
    series = SERIES[kind]
    return (volts - series["empty"]) / (series["full"] - series["empty"])


def _stuck_battery(row: dict[str, Any]) -> bool:
    """The same voltage all day long: a sensor or a fixed value, not a battery going flat."""
    if row.get("bmin") is None or float(row["bmin"]) != float(row.get("bmax", row["bmin"])):
        return False
    first, last = row.get("_bt0"), row.get("_bt1")
    return (int(row.get("bn", 0)) >= BATTERY_STUCK_READINGS and first is not None and last is not None
            and float(last) - float(first) >= BATTERY_STUCK_SPAN_H * 3600)


def _watched(period: Period) -> list[dict[str, Any]]:
    """The user's own solar station(s): min-max of the day, its kind and state - always, "none" when nothing came."""
    result: list[dict[str, Any]] = []
    for call in _WATCHED:
        if not _named(call):
            continue
        row = period.row(call)
        if row.get("bmin") is None:
            result.append({"call": call, "state": "none"})
            continue
        vmin, vmax = float(row["bmin"]), float(row.get("bmax", row["bmin"]))
        kind, limit, _swing = _battery_kind(vmax)
        state = "unknown" if kind is None else "stuck" if _stuck_battery(row) else "low" if vmin < limit else "ok"
        result.append({"call": call, "vmin": vmin, "vmax": vmax, "kind": kind or battery_series(vmax), "state": state})
    return result


def _battery(period: Period) -> dict[str, Any]:
    """Batteries judged by their nominal series: the low ones (most discharged for their kind first), the ones stuck
    on one value, big swings (not at solar stations - charging by day is normal there), the trend and the user's own
    solar station."""
    low, drops, stuck, count, solar = [], [], [], 0, 0
    for call in period.stations():
        row = period.row(call)
        if row.get("bmin") is None:
            continue
        vmin, vmax = float(row["bmin"]), float(row.get("bmax", row["bmin"]))
        kind, limit, swing = _battery_kind(vmax)
        if kind is None:
            continue  # USB power or an unknown kind: not a battery the report can judge
        count += 1
        solar += 1 if row.get("solar") else 0
        if not _named(call) or call in _WATCHED:
            continue  # hidden, or the user's own solar station with a line of its own
        item = {"call": call, "kind": kind, "solar": bool(row.get("solar"))}
        if _stuck_battery(row):
            if vmin < limit:
                stuck.append({**item, "v": vmin})  # "stały odczyt – czujnik?" instead of "zjechał do …"
            continue
        if vmin < limit:
            low.append({**item, "v": vmin, "level": round(charge_level(kind, vmin), 3)})
        if vmax - vmin >= swing and not item["solar"]:
            drops.append({**item, "vmin": vmin, "vmax": vmax})
    low.sort(key=lambda item: (item["level"], item["call"]))
    drops.sort(key=lambda item: (item["vmin"] - item["vmax"], item["call"]))
    stuck.sort(key=lambda item: item["call"])
    return {"count": count, "solar": solar, "low": low[:TOP], "drops": drops[:2], "stuck": stuck[:TOP],
            "trend": _battery_trend(period), "watched": _watched(period)}


def _infrastructure(period: Period) -> dict[str, str]:
    """The digipeaters and iGates of the period: callsign -> "digi", "iGate" or "digi i iGate"."""
    kinds: dict[str, set[str]] = defaultdict(set)
    for hearer, kind, _call, _seen, _direct in period.links:
        if kind in ("digi", "igate"):
            kinds[hearer].add(kind)
    return {call: "digi i iGate" if len(found) == 2 else ("digi" if "digi" in found else "iGate")
            for call, found in kinds.items()}


def _slope(points: list[tuple[float, float]]) -> float:
    mean_x = sum(x for x, _y in points) / len(points)
    mean_y = sum(y for _x, y in points) / len(points)
    spread = sum((x - mean_x) ** 2 for x, _y in points)
    return sum((x - mean_x) * (y - mean_y) for x, y in points) / spread if spread else 0.0


def _battery_trend(period: Period) -> list[dict[str, Any]]:
    """Batteries whose daily minimum falls day after day (solar sites in winter); digipeaters and iGates first."""
    calls = sorted(c for c in period.stations() if period.row(c).get("bmin") is not None)
    first_key = periods.shift(period.key, -(TREND_DAYS - 1))
    series: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for start in range(0, len(calls), 400):
        chunk = calls[start:start + 400]
        marks = ",".join("?" for _ in chunk)
        for row in fetch_all(f"SELECT period_key, call, data_json FROM journal_station_period WHERE period_key >= ? "
                             f"AND period_key <= ? AND call IN ({marks})", (first_key, period.key, *chunk)):
            try:
                data = json.loads(row["data_json"] or "{}")
            except ValueError:
                continue
            if data.get("bmin") is not None:
                series[str(row["call"])].append((str(row["period_key"]), float(data["bmin"])))
    roles = _infrastructure(period)
    role_of_base = {base_call(call): role for call, role in roles.items()}
    found = []
    for call, points in series.items():
        points.sort()
        if len(points) < TREND_MIN_DAYS or not _named(call):
            continue
        values = [value for _key, value in points]
        row = period.row(call)
        kind, limit, _swing = _battery_kind(float(row.get("bmax", values[-1])))
        if kind is None:
            continue
        declines = sum(1 for before, after in zip(values, values[1:]) if after < before - 0.005)
        if declines < TREND_MIN_DECLINES or values[0] - values[-1] < TREND_DROP[kind]:
            continue
        origin = periods.date_of(points[0][0])
        slope = _slope([(float((periods.date_of(key) - origin).days), value) for key, value in points])
        eta = None
        if slope < 0 and values[-1] > limit:
            days = (values[-1] - limit) / -slope
            if days <= TREND_ETA_DAYS:
                eta = max(1, int(round(days)))
        role = roles.get(call) or (role_of_base.get(base_call(call), "") if row.get("fixed") else "")
        found.append({"call": call, "role": role, "first": round(values[0], 2), "last": round(values[-1], 2),
                      "days": (periods.date_of(points[-1][0]) - origin).days + 1, "eta": eta, "limit": limit,
                      "frost": _frosty(period, call)})
    found.sort(key=lambda item: (not item["role"], item["eta"] if item["eta"] is not None else 99,
                                 item["last"] - item["first"], item["call"]))
    return found[:TOP]


def _place(period: Period, call: str) -> tuple[float, float] | None:
    row = period.row(call)
    return (float(row["rlat"]), float(row["rlon"])) if row.get("rlat") is not None else None


def _wx(period: Period) -> dict[str, Any]:
    """The weather readings of the period, read once: per station all values, the time span, hourly temperatures and
    humidity, and the lowest sane temperature."""
    cached = getattr(period, "_wx_cache", None)
    if cached is not None:
        return cached
    start, end = periods.bounds(period.key)
    since = datetime.fromtimestamp(start, tz=timezone.utc).isoformat(timespec="seconds")
    until = datetime.fromtimestamp(end, tz=timezone.utc).isoformat(timespec="seconds")
    values: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    spans: dict[str, list[str]] = {}
    hourly_t: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    hourly_h: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    extremes: dict[str, dict[str, tuple[float, str]]] = defaultdict(dict)
    readings: dict[str, list[Any]] = defaultdict(list)
    for row in fetch_all("SELECT station_key, observed_at, temperature_c, humidity_percent, wind_speed_ms, wind_gust_ms, "
                         "rain_24h_mm, rain_midnight_mm FROM weather_observations WHERE observed_at >= ? "
                         "AND observed_at < ? ORDER BY observed_at", (since, until)):
        call = str(row["station_key"] or "").upper()
        if call in period.area:
            readings[call].append(row)
    spiked: dict[str, set[int]] = {}
    wind_spiked: dict[str, set[int]] = {}
    for call, rows_of_call in readings.items():
        with_temperature = [index for index, row in enumerate(rows_of_call) if row["temperature_c"] is not None]
        spikes = temperature_spikes([float(rows_of_call[index]["temperature_c"]) for index in with_temperature])
        spiked[call] = {with_temperature[position] for position in spikes}
        with_wind = [index for index, row in enumerate(rows_of_call) if row["wind_speed_ms"] is not None]
        blown = wind_spikes([float(rows_of_call[index]["wind_speed_ms"]) for index in with_wind])
        wind_spiked[call] = {with_wind[position] for position in blown}
    # The hours of a sensor heated by the sun: their temperatures go like a spike's (not the weather).
    first_hours: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for call, rows_of_call in readings.items():
        for index, row in enumerate(rows_of_call):
            if index not in spiked[call] and row["temperature_c"] is not None \
                    and -45.0 <= float(row["temperature_c"]) <= 50.0:
                first_hours[call][str(row["observed_at"])[:13]].append(float(row["temperature_c"]))
    sunny = _sun_readings(period, readings, spiked, {call: {hour: statistics.fmean(found)
                                                            for hour, found in hours.items()}
                                                     for call, hours in first_hours.items()})
    for call, index, row in ((c, i, r) for c, rows_of_call in readings.items() for i, r in enumerate(rows_of_call)):
        observed = str(row["observed_at"])
        span = spans.setdefault(call, [observed, observed])
        span[0], span[1] = min(span[0], observed), max(span[1], observed)
        spike = index in spiked[call] or index in sunny.get(call, {})  # the sensor, not the weather
        bad_wind = index in wind_spiked[call]  # the whole wind of a glitching reading goes, mean and gust
        bad_gust = bad_wind or not gust_plausible(row["wind_gust_ms"], row["wind_speed_ms"])
        for name in ("temperature_c", "humidity_percent", "wind_gust_ms", "wind_speed_ms", "rain_24h_mm",
                     "rain_midnight_mm"):
            if row[name] is None or (spike and name == "temperature_c") or (bad_gust and name == "wind_gust_ms") \
                    or (bad_wind and name == "wind_speed_ms"):
                continue
            values[call][name].append(float(row[name]))
        hour = observed[:13]
        if not spike and row["temperature_c"] is not None and -45.0 <= float(row["temperature_c"]) <= 50.0:
            hourly_t[call][hour].append(float(row["temperature_c"]))
            _keep_extreme(extremes[call], "low", float(row["temperature_c"]), observed, lower=True)
            _keep_extreme(extremes[call], "high", float(row["temperature_c"]), observed, lower=False)
        if row["humidity_percent"] is not None and 0.0 < float(row["humidity_percent"]) <= 100.0:
            hourly_h[call][hour].append(float(row["humidity_percent"]))
        if row["wind_gust_ms"] is not None and 0 <= float(row["wind_gust_ms"]) <= 70 and not bad_gust:
            _keep_extreme(extremes[call], "gust", float(row["wind_gust_ms"]), observed, lower=False)
    lows = {}
    for call, series in values.items():
        sane = [t for t in series.get("temperature_c", []) if -45.0 <= t <= 50.0]
        if sane:
            lows[call] = min(sane)
    cached = {"values": values, "spans": spans, "hourly_t": hourly_t, "hourly_h": hourly_h, "lows": lows,
              "extremes": extremes,
              "sunny": {call: {"excess": max(warm.values()),
                               "sun": all(_daytime(str(readings[call][index]["observed_at"])) for index in warm)}
                        for call, warm in sunny.items()}}
    period._wx_cache = cached  # type: ignore[attr-defined]
    return cached


def _sun_readings(period: Period, readings: dict[str, list[Any]], spiked: dict[str, set[int]],
                  hourly: dict[str, dict[str, float]]) -> dict[str, dict[int, float]]:
    """Per station its readings (index: how much warmer) SUN_EXCESS_C or more above the median of the hourly means
    of at least INDOOR_NEIGHBOURS stations within NEIGHBOUR_KM in the same hour - when they are at most SUN_MAX_SHARE
    of its readings (warm all day: the indoor rule)."""
    places = {call: _place(period, call) for call in readings}
    found: dict[str, dict[int, float]] = {}
    for call, rows_of_call in readings.items():
        here = places.get(call)
        if here is None:
            continue
        near = [other for other in hourly if other != call and places.get(other) is not None
                and distance_km(*here, *places[other]) <= NEIGHBOUR_KM]
        warm: dict[int, float] = {}
        counted = 0
        hours_seen: set[str] = set()
        for index, row in enumerate(rows_of_call):
            if index in spiked.get(call, set()) or row["temperature_c"] is None \
                    or not -45.0 <= float(row["temperature_c"]) <= 50.0:
                continue
            counted += 1
            hour = str(row["observed_at"])[:13]
            hours_seen.add(hour)
            around = [hourly[other][hour] for other in near if hour in hourly[other]]
            if len(around) >= INDOOR_NEIGHBOURS:
                excess = float(row["temperature_c"]) - statistics.median(around)
                if excess >= SUN_EXCESS_C:
                    warm[index] = round(excess, 1)
        # Warm most of a long day: the indoor rule's; a station with few hours is judged here too.
        if warm and (len(warm) <= SUN_MAX_SHARE * counted or len(hours_seen) < INDOOR_MIN_HOURS):
            found[call] = warm
    return found


def _daytime(observed: str) -> bool:
    hour = datetime.fromtimestamp(_epoch(observed)).hour
    return SUN_DAY_HOURS[0] <= hour < SUN_DAY_HOURS[1]


def gust_plausible(gust: Any, speed: Any) -> bool:
    """A gust the wind of that reading can give: at most GUST_FACTOR_MAX times the mean wind (taken as at least
    GUST_CALM_MS) - or below GUST_SANE_MIN, or no mean wind to judge by. SR9WXZ, 26.11: mean 4-6 m/s and "gusts"
    32 / 21 / 45 m/s - the sensor; SR9WXY the same evening: mean 20 m/s, gusts 45 m/s - a real gale (2026-11-27)."""
    if gust is None or speed is None or float(gust) < GUST_SANE_MIN:
        return True
    return float(gust) <= GUST_FACTOR_MAX * max(float(speed), GUST_CALM_MS)


def temperature_spikes(values: list[float]) -> set[int]:
    """Readings that jump more than SPIKE_C away from the reading before AND after while those two agree (within
    SPIKE_AGREE_C): a sensor glitch, not weather (the user, 2026-11-26: SQ9IDT-13 0,6 / −15,6 / 0,6 °C,
    SQ9IWE-13 −1,1 / −13,3 / −1,1 °C became "the coldest station")."""
    found = set()
    for index in range(1, len(values) - 1):
        before, now, after = values[index - 1], values[index], values[index + 1]
        if abs(before - after) <= SPIKE_AGREE_C and abs(now - before) > SPIKE_C and abs(now - after) > SPIKE_C:
            found.add(index)
    return found


def wind_spikes(values: list[float]) -> set[int]:
    """Mean-wind readings of WIND_SPIKE_MS or more between a reading before and after at least WIND_SPIKE_FACTOR
    times weaker: a glitch of the anemometer (a real storm lasts longer than one reading)."""
    found = set()
    for index in range(1, len(values) - 1):
        before, now, after = values[index - 1], values[index], values[index + 1]
        if now >= WIND_SPIKE_MS and before * WIND_SPIKE_FACTOR <= now and after * WIND_SPIKE_FACTOR <= now:
            found.add(index)
    return found


def _keep_extreme(found: dict[str, tuple[float, str]], name: str, value: float, observed: str, *, lower: bool) -> None:
    """The extreme reading of a station and when it first came (the user, 2026-11-25: temperatures and the strongest
    gust go into the report with the hour of the reading)."""
    best = found.get(name)
    if best is None or (value < best[0] if lower else value > best[0]) or (value == best[0] and observed < best[1]):
        found[name] = (value, observed)


def _at(extreme: tuple[float, str] | None) -> dict[str, str]:
    return {"at": extreme[1]} if extreme else {}


def _frosty(period: Period, call: str) -> bool:
    """Below 0 °C at the station that day - its own thermometer, or the median of the weather stations around it:
    frost pulls a battery's voltage down, so the reading may look worse than the battery is."""
    lows = _wx(period)["lows"]
    if call in lows:
        return lows[call] < 0
    here = _place(period, call)
    if here is None:
        return False
    around = [low for other, low in lows.items()
              if (there := _place(period, other)) is not None and distance_km(*here, *there) <= FROST_RADIUS_KM]
    return bool(around) and statistics.median(around) < 0


def _indoor(period: Period, wx: dict[str, Any]) -> list[dict[str, Any]]:
    """Thermometers that are far warmer than their neighbours for most of the day and hardly move: indoors."""
    means = {call: {hour: statistics.fmean(found) for hour, found in hours.items()}
             for call, hours in wx["hourly_t"].items() if _place(period, call) is not None}
    humid = {call: {hour: statistics.fmean(found) for hour, found in hours.items()}
             for call, hours in wx["hourly_h"].items()}
    result = []
    for call, hours in means.items():
        temps = [t for t in wx["values"][call].get("temperature_c", []) if -45.0 <= t <= 50.0]
        if not temps or max(temps) - min(temps) >= INDOOR_RANGE_C:
            continue
        here = _place(period, call)
        neighbours = [other for other in means if other != call
                      and distance_km(*here, *_place(period, other)) <= INDOOR_RADIUS_KM]  # type: ignore[misc]
        if len(neighbours) < INDOOR_NEIGHBOURS:
            continue
        diffs: list[float] = []
        mine_rh: list[float] = []
        their_rh: list[float] = []
        for hour, value in hours.items():
            around = [means[other][hour] for other in neighbours if hour in means[other]]
            if len(around) < INDOOR_NEIGHBOURS:
                continue
            diffs.append(value - statistics.median(around))
            around_rh = [humid[other][hour] for other in neighbours if hour in humid.get(other, {})]
            if hour in humid.get(call, {}) and len(around_rh) >= INDOOR_NEIGHBOURS:
                mine_rh.append(humid[call][hour])
                their_rh.append(statistics.median(around_rh))
        if len(diffs) < INDOOR_MIN_HOURS or sum(1 for d in diffs if d > INDOOR_DIFF_C) / len(diffs) < INDOOR_HOURS_SHARE:
            continue
        item: dict[str, Any] = {"call": call, "diff": int(round(statistics.median(diffs)))}
        if mine_rh and statistics.median(their_rh) - statistics.median(mine_rh) >= DRY_POINTS:
            item["rh"], item["rh_around"] = int(round(statistics.median(mine_rh))), int(round(statistics.median(their_rh)))
        result.append(item)
    result.sort(key=lambda item: (-item["diff"], item["call"]))
    return result[:5]


def fixed_symbol(symbol: Any) -> bool:
    text = str(symbol or "")
    return len(text) == 2 and text[1] in FIXED_SYMBOL_CODES


def _snow_hours(wx: dict[str, Any]) -> int:
    """Hours in which most WX stations (a humidity that never moves left out) were in frost at 90% or more."""
    constant = {call for call, series in wx["values"].items()
                if len(set(series.get("humidity_percent", []))) == 1}
    by_hour: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for call, hours in wx["hourly_t"].items():
        if call in constant:
            continue
        humid = wx["hourly_h"].get(call) or {}
        for hour, temps in hours.items():
            found = humid.get(hour)
            if not temps or not found:
                continue
            slot = by_hour[hour]
            slot[1] += 1
            if statistics.fmean(temps) <= SNOW_T_MAX and statistics.fmean(found) >= SNOW_RH_MIN:
                slot[0] += 1
    return sum(1 for wet, total in by_hour.values() if total >= SNOW_MIN_STATIONS and wet / total >= SNOW_SHARE)


def _snow_warning(period: Period) -> dict[str, Any] | None:
    """The snow warnings heard on the air in the period (bulletins - IMGW via SP9DLK-13 and a gateway)."""
    found = [item for item in (period.meta.get("warn") or {}).values()
             if isinstance(item, dict) and SNOW_RE.search(str(item.get("text") or ""))]
    if not found:
        return None
    found.sort(key=lambda item: (-int(item.get("n") or 0), str(item.get("text"))))
    texts: list[str] = []
    for item in found:
        if item["text"] not in texts:
            texts.append(str(item["text"]))
    named = lambda calls: sorted({c for c in calls if c and not optout.is_hidden(c, _HIDDEN)})  # noqa: E731
    return {"texts": texts[:2], "n": sum(int(item.get("n") or 0) for item in found),
            "from": named(item.get("from") for item in found)[:2], "via": named(item.get("via") for item in found)[:2]}


def _rain_gauges(wx: dict[str, Any]) -> dict[str, int]:
    gauges = {call: [r for r in series.get("rain_24h_mm", []) + series.get("rain_midnight_mm", []) if 0 <= r <= 300]
              for call, series in wx["values"].items()}
    gauges = {call: found for call, found in gauges.items() if found}
    return {"stations": len(gauges), "dry": sum(1 for found in gauges.values() if max(found) <= GAUGES_DRY_MM)}


def _frozen_anemometers(period: Period, wx: dict[str, Any]) -> list[dict[str, Any]]:
    """Anemometers on zero the whole period in frost that measured wind in the days before (SR9WXP, SR9NSK-5: wind
    until 24.11, zero since 25.11 at -5..-10 C)."""
    start, _end = periods.bounds(period.key)
    since = datetime.fromtimestamp(start - FROZEN_LOOKBACK_DAYS * 86400, tz=timezone.utc).isoformat(timespec="seconds")
    until = datetime.fromtimestamp(start, tz=timezone.utc).isoformat(timespec="seconds")
    found = []
    for call, series in wx["values"].items():
        speeds, gusts = series.get("wind_speed_ms", []), series.get("wind_gust_ms", [])
        temps = [t for t in series.get("temperature_c", []) if -45.0 <= t <= 50.0]
        if len(speeds) < STUCK_MIN_READINGS or any(s > 0 for s in speeds) or any(g > 0 for g in gusts):
            continue
        if not temps or max(temps) > SNOW_T_MAX or not _named(call):
            continue
        windy = fetch_one("SELECT COUNT(*) AS n, MAX(observed_at) AS at FROM weather_observations WHERE "
                          "UPPER(station_key) = ? AND observed_at >= ? AND observed_at < ? AND "
                          "(wind_speed_ms > 0.4 OR wind_gust_ms > 0.4)", (call, since, until))
        if windy is None or int(windy["n"] or 0) < FROZEN_MIN_WINDY or not windy["at"]:
            continue
        calm = fetch_one("SELECT MIN(observed_at) AS at FROM weather_observations WHERE UPPER(station_key) = ? "
                         "AND observed_at > ?", (call, windy["at"]))
        moment = _epoch(str(calm["at"] if calm is not None and calm["at"] else windy["at"]))
        found.append({"call": call, "since": datetime.fromtimestamp(moment).date().isoformat()})
    found.sort(key=lambda item: (item["since"], item["call"]))
    return found[:5]


def _solar_flat(period: Period) -> list[dict[str, Any]]:
    """Solar stations whose battery did not rise by day though it did in the days before (snow on the panel?)."""
    found = []
    for call in sorted(period.area):
        row = period.row(call)
        night, day = row.get("bnt"), row.get("bdy")
        if not row.get("solar") or night is None or day is None or not _named(call):
            continue
        minimum = SOLAR_RISE_MIN.get(battery_series(float(row.get("bmax") or day)) or "")
        if minimum is None:
            continue
        rises = []
        for other in fetch_all("SELECT data_json FROM journal_station_period WHERE call = ? AND period_key >= ? "
                               "AND period_key < ?", (call, periods.shift(period.key, -SOLAR_HISTORY_DAYS), period.key)):
            try:
                data = json.loads(other["data_json"] or "{}")
            except ValueError:
                continue
            if data.get("bnt") is not None and data.get("bdy") is not None:
                rises.append(float(data["bdy"]) - float(data["bnt"]))
        if len(rises) < SOLAR_HISTORY_MIN:
            continue
        typical, rise = statistics.median(rises), float(day) - float(night)
        if typical >= minimum and rise <= typical * SOLAR_FLAT_SHARE:
            found.append({"call": call, "rise": round(rise, 2), "typical": round(typical, 2)})
    return found[:TOP]


def _snowed_before(period: Period) -> bool:
    row = fetch_one("SELECT stats_json FROM journal_reports WHERE kind = 'daily' AND period_key = ?",
                    (periods.shift(period.key, -1),))
    try:
        snow = ((json.loads(row["stats_json"] or "{}") if row is not None else {}).get("weather") or {}).get("snow")
    except ValueError:
        return False
    return bool(snow) and bool(snow.get("warning") or snow.get("conditions"))


def _warnings_on_air(period: Period) -> list[dict[str, Any]]:
    """Weather warnings heard on the air other than snow (\"IMGW st.1: Silny mroz do 30.11 08:00\"; snow goes with
    the snow lines) - the user, 2026-11-29."""
    found: dict[str, dict[str, Any]] = {}
    for item in (period.meta.get("warn") or {}).values():
        text = str(item.get("text") or "") if isinstance(item, dict) else ""
        if not text or SNOW_RE.search(text):
            continue
        entry = found.setdefault(text, {"text": text, "n": 0, "from": set(), "via": set()})
        entry["n"] += int(item.get("n") or 0)
        for name in ("from", "via"):
            call = str(item.get(name) or "")
            if call and not optout.is_hidden(call, _HIDDEN):
                entry[name].add(call)
    items = sorted(found.values(), key=lambda entry: (-entry["n"], entry["text"]))[:3]
    return [{"text": e["text"], "n": e["n"], "from": sorted(e["from"])[:2], "via": sorted(e["via"])[:2]}
            for e in items]


def _snow(period: Period, wx: dict[str, Any]) -> dict[str, Any]:
    """Snow and frost on the air (the user, 2026-11-28): the IMGW warning heard on the air, the hours of frost at
    a high humidity at most WX stations, the rain gauges that stay dry (snow does not fall into the bucket), the
    anemometers frozen on zero, and solar stations whose panel did not charge (snow on it?)."""
    hours = _snow_hours(wx)
    warning = _snow_warning(period)
    conditions = hours >= SNOW_MIN_HOURS
    result: dict[str, Any] = {"hours": hours, "conditions": conditions, "warning": warning,
                              "fell": bool(warning) and conditions}
    if warning or conditions:
        result["gauges"] = _rain_gauges(wx)
    frozen = _frozen_anemometers(period, wx)
    if frozen:
        result["frozen"] = frozen
    if warning or conditions or _snowed_before(period):
        solar = _solar_flat(period)
        if solar:
            result["solar"] = solar
    return result


def _weather(period: Period) -> dict[str, Any]:
    wx = _wx(period)
    values, spans = wx["values"], wx["spans"]
    indoor = _indoor(period, wx)
    indoors = {item["call"] for item in indoor}  # no "warmest" or "coldest" from a living room
    indoors |= _stray_thermometers(period, wx)  # ... nor from a sensor far off the stations around it
    cold = hot = gust = rain = None
    stuck, crazy = [], []
    for call, series in values.items():
        if not _named(call):
            continue  # still a neighbour in the comparisons above, never named
        temps = series.get("temperature_c", [])
        sane = [t for t in temps if -45.0 <= t <= 50.0]
        if temps and len(sane) < len(temps):
            crazy.append(call)
        first, last = (spans.get(call) or ["", ""])
        long_span = bool(first and last) and (_epoch(last) - _epoch(first)) >= STUCK_SPAN_H * 3600
        if long_span and len(temps) >= STUCK_MIN_READINGS and max(temps) == min(temps):
            stuck.append(call)  # a whole day on one value: the sensor (or the software) hangs
        humidity = series.get("humidity_percent", [])
        if long_span and len(humidity) >= STUCK_MIN_READINGS and max(humidity) == min(humidity) \
                and humidity[0] in (0.0, 100.0) and call not in stuck:
            stuck.append(call)
        extreme = wx["extremes"].get(call, {})
        if sane and call not in indoors:
            low, high = min(sane), max(sane)
            if cold is None or low < cold["t"]:
                cold = {"call": call, "t": round(low, 1), **_at(extreme.get("low"))}
            # A sensor found heating up in the sun is no warmest station that day (its tail cools slowly).
            if call not in wx.get("sunny", {}) and (hot is None or high > hot["t"]):
                hot = {"call": call, "t": round(high, 1), **_at(extreme.get("high"))}
        gusts = [g for g in series.get("wind_gust_ms", []) if 0 <= g <= 70]
        if gusts and (gust is None or max(gusts) > gust["ms"]):
            gust = {"call": call, "ms": round(max(gusts), 1), **_at(extreme.get("gust"))}
        rains = [r for r in series.get("rain_24h_mm", []) + series.get("rain_midnight_mm", []) if 0 <= r <= 300]
        if rains and max(rains) > 0 and (rain is None or max(rains) > rain["mm"]):
            rain = {"call": call, "mm": round(max(rains), 1)}
    # Stations with a (plausible) gust of WINDY_MS or more: one mountain top alone is no windy day (SR9SMR, 03.12).
    windy = sorted(call for call, series in values.items()
                   if any(WINDY_MS <= g <= 70 for g in series.get("wind_gust_ms", [])))
    return {"stations": len(values), "cold": cold, "hot": hot, "gust": gust, "rain": rain, "windy": windy,
            "avg": _average_temperature(wx, indoors), "stuck": sorted(stuck)[:5], "crazy": sorted(crazy)[:5],
            "snow": _snow(period, wx), "warnings": _warnings_on_air(period),
            "sunny": [{"call": call, **found} for call, found in sorted(
                wx.get("sunny", {}).items(), key=lambda item: (-item[1]["excess"], item[0])) if _named(call)][:5],
            "indoor": [item for item in indoor if _named(item["call"])]}


def _stray_thermometers(period: Period, wx: dict[str, Any]) -> set[str]:
    """Thermometers whose day is more than AVG_OUTLIER_C off the stations within NEIGHBOUR_KM (or, with fewer than
    INDOOR_NEIGHBOURS there, off all of them): a broken sensor, or Celsius sent in the Fahrenheit field - no coldest
    or warmest station from them (2026-11-26)."""
    means = {call: statistics.fmean(statistics.fmean(found) for found in hours.values())
             for call, hours in wx["hourly_t"].items() if len(hours) >= NEIGHBOUR_MIN_HOURS}
    strays = set()
    for call, mine in means.items():
        here = _place(period, call)
        around = [value for other, value in means.items() if other != call and here is not None
                  and (there := _place(period, other)) is not None and distance_km(*here, *there) <= NEIGHBOUR_KM]
        if len(around) < INDOOR_NEIGHBOURS:
            around = [value for other, value in means.items() if other != call]
        if len(around) >= INDOOR_NEIGHBOURS and abs(mine - statistics.median(around)) > AVG_OUTLIER_C:
            strays.add(call)
    return strays


def _average_temperature(wx: dict[str, Any], indoors: set[str]) -> dict[str, Any] | None:
    """The mean temperature of the day (the user, 2026-11-26): the mean of the stations' own daily means (each the
    mean of its hourly means, at least AVG_MIN_HOURS of them), without thermometers indoors, sensors that read
    nonsense or never move, and stations further than AVG_OUTLIER_C from the median of the others."""
    means: dict[str, float] = {}
    for call, hours in wx["hourly_t"].items():
        temps = wx["values"][call].get("temperature_c", [])
        if call in indoors or len(hours) < AVG_MIN_HOURS or any(not -45.0 <= t <= 50.0 for t in temps):
            continue
        if len(temps) >= STUCK_MIN_READINGS and max(temps) == min(temps):
            continue  # a value that never moves
        means[call] = statistics.fmean(statistics.fmean(found) for found in hours.values())
    if len(means) < AVG_MIN_STATIONS:
        return None
    middle = statistics.median(means.values())
    kept = [value for value in means.values() if abs(value - middle) <= AVG_OUTLIER_C]
    return {"t": round(statistics.fmean(kept), 1), "stations": len(kept)}


# Two devices on one callsign by their programs (2026-11-26): the frames' program changed at least DEVICE_SWITCHES
# times in the period and at least two programs sent DEVICE_MIN_FRAMES frames each.
DEVICE_SWITCHES = 6
DEVICE_MIN_FRAMES = 3
DEVICE_APART_KM = 1.0  # ... and their positions this far apart (the user: same position = no anomaly)


def _anomalies(period: Period) -> dict[str, Any]:
    teleports, dual, bad, moving, clocks, paths, gateways = [], [], [], [], [], [], []
    bad_format, two_devices, no_fix = [], [], []
    corrupted: dict[str, list[Any]] = defaultdict(lambda: [0, set()])
    for call in sorted(period.area):
        if not _named(call):
            continue
        row = period.row(call)
        returns = int(row.get("dual", 0))
        # Far away and back at once: again and again to the same spot is a second transmitter; otherwise the copies
        # were corrupted on the way (counted for the iGate that passed them). Rows from before 2026-11-25 (no "gvia")
        # keep the old rule: three returns.
        second = returns >= 3 and (int(row.get("xsame", 0)) >= 2 or "gvia" not in row)
        if second:
            dual.append(call)
        elif returns >= 1:
            for via, frames in (row.get("gvia") or {}).items():
                if via and not _named(str(via)):
                    continue
                corrupted[str(via)][0] += int(frames)
                corrupted[str(via)][1].add(call)
        if not second and int(row.get("tele", 0)) >= 1:
            teleports.append({"call": call, "km": int(round(float(row.get("jump") or 0)))})
        if int(row.get("bad", 0)) >= BAD_MIN_FRAMES:
            bad.append(call)  # one broken frame is a transmission error, not the station
        if int(row.get("nofix", 0)) >= BAD_MIN_FRAMES:
            no_fix.append(call)  # 0/0 again and again: the GPS has no fix
        if int(row.get("badfmt", 0)) >= 1:
            bad_format.append(call)  # minutes of 60 or more: shown far from its real place on the maps
        programs = [int(frames) for frames in (row.get("sws") or {}).values() if int(frames) >= DEVICE_MIN_FRAMES]
        places = [place for place in (row.get("_swp") or {}).values() if place]
        apart = max((distance_km(a[0], a[1], b[0], b[1]) for i, a in enumerate(places) for b in places[i + 1:]),
                    default=0.0)
        if not second and int(row.get("swx", 0)) >= DEVICE_SWITCHES and len(programs) >= 2 and apart > DEVICE_APART_KM:
            two_devices.append(call)  # two programs with positions apart; the same position = one site
        if fixed_symbol(row.get("sym")) and row.get("stat") and not row.get("mob") \
                and float(row.get("spread") or 0) >= 2.0 and not row.get("tele"):
            moving.append(call)
        if int(row.get("wxclk", 0)) >= 1:
            clocks.append(call)
        if int(row.get("hops", 0)) >= 3:
            paths.append({"call": call, "hops": int(row["hops"])})
    for call, row in period.rows.items():
        if int(row.get("tp", 0)) >= 1 and _named(call):  # heard by our own radios: every one (2026-11-28)
            gateways.append({"call": call, "frames": int(row["tp"])})
    teleports.sort(key=lambda item: (-item["km"], item["call"]))
    paths.sort(key=lambda item: (-item["hops"], item["call"]))
    gateways.sort(key=lambda item: (-item["frames"], item["call"]))
    broken = [{"via": via, "frames": int(frames), "calls": sorted(calls)[:5]}
              for via, (frames, calls) in sorted(corrupted.items(), key=lambda item: (-item[1][0], item[0]))]
    far_position, no_callsign = _rf_misfits(period)
    return {"teleports": teleports[:TOP], "dual": dual[:5], "corrupted": broken[:TOP], "bad_positions": bad[:5],
            "bad_format": bad_format[:5], "two_devices": two_devices[:5], "no_fix": no_fix[:5],
            "far_position": far_position, "no_callsign": no_callsign,
            "fixed_moving": moving[:5],
            "clocks": clocks[:5], "long_paths": paths[:5], "long_paths_count": len(paths), "is_to_rf": gateways[:TOP],
            "is_to_rf_count": len(gateways), "is_to_rf_raw": _plain_gateways(period)[:TOP],
            "unparsed": int(period.meta.get("unparsed") or 0)}


def _devices(period: Period) -> dict[str, Any]:
    """What stations transmit with on the air (internet-only gateways and unknown devices aside)."""
    names: Counter[str] = Counter()
    lora = known = 0
    for call in period.stations():
        if not period.systems.get(call, set()) & {"2m", "lora", "uhf"}:
            continue
        row = period.row(call)
        name = str(row.get("dev") or "").strip()
        if not name or name.lower() in ("unknown", "nieznane"):
            continue
        known += 1
        names[name] += 1
        if row.get("lora"):
            lora += 1
    return {"top": [{"name": n, "stations": c} for n, c in names.most_common(TOP)],
            "lora_share": round(100 * lora / known) if known else None}


def _plain_gateways(period: Period) -> list[dict[str, Any]]:
    """Gateways heard here putting internet frames on the air WITHOUT the third-party header (TCPIP in the path):
    their frames, how many senders and the busiest of them (the user's hidden calls never named)."""
    found = []
    for call, row in period.rows.items():
        if int(row.get("tpraw", 0)) < 1 or not _named(call):
            continue
        senders = {str(s): int(n) for s, n in (row.get("isrc") or {}).items()}
        shown = [s for s, _n in sorted(senders.items(), key=lambda item: (-item[1], item[0]))
                 if not optout.is_hidden(s, _HIDDEN)]
        found.append({"call": call, "frames": int(row["tpraw"]), "senders": len(senders), "top": shown[:3]})
    found.sort(key=lambda item: (-item["frames"], item["call"]))
    return found


def _messages(period: Period) -> dict[str, Any]:
    senders = [c for c in period.area if period.row(c).get("msg")]
    # Gateways heard here passing messages from the internet on to the air in the third-party format (2026-11-28).
    gateways = sorted(({"call": call, "frames": int(row["tpm"])} for call, row in period.rows.items()
                       if int(row.get("tpm", 0)) >= 1 and _named(call)), key=lambda item: (-item["frames"], item["call"]))
    return {"count": int(sum(period.row(c).get("msg", 0) for c in period.area)), "senders": len(senders),
            "bulletins": int(sum(period.row(c).get("bln", 0) for c in period.area)),
            "gateways": gateways[:GATEWAYS_SHOWN], "gateways_count": len(gateways)}


def _people(period: Period) -> dict[str, Any]:
    days = history_days(period.key)
    current = [c for c in period.stations()]
    result: dict[str, Any] = {"history_days": days, "new": [], "returns": [], "missing": []}
    if days >= NEW_HISTORY:
        earlier = {str(r["call"]): str(r["last"]) for r in fetch_all(
            "SELECT call, MAX(period_key) AS last FROM journal_station_period WHERE period_key < ? AND in_area = 1 "
            "GROUP BY call", (period.key,))}
        result["new"] = sorted(c for c in current if c not in earlier and period.row(c).get("in_area")
                               and _named(c))[:8]
        if days >= RETURN_GAP + 1:
            limit = periods.shift(period.key, -RETURN_GAP)
            result["returns"] = sorted(c for c in current if c in earlier and earlier[c] <= limit and _named(c))[:6]
    if days >= MISSING_HISTORY:
        window_start = periods.shift(period.key, -(MISSING_SILENT + 7))
        window_end = periods.shift(period.key, -(MISSING_SILENT - 1))
        regulars = {str(r["call"]) for r in fetch_all(
            "SELECT call, COUNT(*) AS days FROM journal_station_period WHERE period_key >= ? AND period_key < ? "
            "AND in_area = 1 AND fixed = 1 GROUP BY call HAVING days >= 5", (window_start, window_end))}
        recent = {str(r["call"]) for r in fetch_all(
            "SELECT DISTINCT call FROM journal_station_period WHERE period_key >= ? AND period_key <= ? AND frames > 0",
            (window_end, period.key))}
        missing = []
        for call in sorted(c for c in regulars - recent if _named(c)):
            if is_cwop(call):
                continue
            last = fetch_one("SELECT MAX(period_key) AS last FROM journal_station_period WHERE call = ? AND frames > 0",
                             (call,))
            if last is not None and last["last"]:
                missing.append({"call": call, "days": (periods.date_of(period.key) - periods.date_of(last["last"])).days})
        missing.sort(key=lambda item: (item["days"], item["call"]))
        result["missing"] = missing[:5]
    return result


def _quiet(period: Period) -> dict[str, int]:
    result = {}
    for system, value in (period.meta.get("sil") or {}).items():
        if isinstance(value, list) and len(value) > 1 and value[1]:
            result[system] = int(round(float(value[1]) / 60.0))
    return result


def _metrics(stats: dict[str, Any]) -> dict[str, float]:
    """The numbers records are kept for."""
    totals = stats.get("totals") or {}
    weather = stats.get("weather") or {}
    km = (stats.get("km") or {}).get("top") or []
    ears = (stats.get("ears") or {}).get("igate") or []
    result: dict[str, float] = {}
    if totals.get("stations"):
        result["stations"] = float(totals["stations"])
    if totals.get("frames"):
        result["frames"] = float(totals["frames"])
    if km:
        result["km"] = float(km[0]["km"])
    if ears:
        result["ear"] = float(ears[0]["stations"])
    for system, item in (stats.get("dx") or {}).items():
        if float(item["km"]) <= DX_MAX_KM:  # an old wrong position (REPEAT, 7465 km) is no record to beat
            result[f"dx_{system}"] = float(item["km"])
    if weather.get("cold"):
        result["cold"] = float(weather["cold"]["t"])
    if weather.get("hot"):
        result["hot"] = float(weather["hot"]["t"])
    if weather.get("gust"):
        result["gust"] = float(weather["gust"]["ms"])
    return result


LOWER_IS_RECORD = {"cold"}


def _records(stats: dict[str, Any], key: str) -> list[dict[str, Any]]:
    previous = []
    for row in fetch_all("SELECT stats_json FROM journal_reports WHERE kind = 'daily' AND period_key < ?", (key,)):
        try:
            previous.append(_metrics(json.loads(row["stats_json"])))
        except ValueError:
            continue
    if len(previous) < RECORD_HISTORY:
        return []
    records = []
    for name, value in _metrics(stats).items():
        history = [item[name] for item in previous if name in item]
        if not history:
            continue
        best = min(history) if name in LOWER_IS_RECORD else max(history)
        if (value < best) if name in LOWER_IS_RECORD else (value > best):
            record: dict[str, Any] = {"what": name, "value": value, "previous": best}
            at = ((stats.get("weather") or {}).get(name) or {}).get("at") if name in ("cold", "hot", "gust") else None
            if at:
                record["at"] = at  # the hour of the reading (temperatures and gusts only)
            records.append(record)
    return records


def _compare(key: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, days in (("yesterday", 1), ("week", 7)):
        other = period_totals(periods.shift(key, -days))
        share = (other.get("coverage") or {}).get("share") if other else None
        if other and share is not None and float(share) >= COVERAGE_WARN:  # a day heard 0% is no yardstick
            result[name] = other["totals"]
    return result


TREND_PERIODS = 30


def _trend_points(key: str, current: dict[str, Any]) -> list[dict[str, Any]]:
    """Stations a day on 2 m and on LoRa over the last periods (the chart), days heard in full only (at least 90%):
    a day with a gap in the listening would look like a drop in the network."""
    points = []
    for row in fetch_all("SELECT period_key, stats_json FROM journal_reports WHERE kind = 'daily' AND period_key >= ? "
                         "AND period_key < ? ORDER BY period_key", (periods.shift(key, -(TREND_PERIODS - 1)), key)):
        try:
            data = json.loads(row["stats_json"] or "{}")
        except ValueError:
            continue
        totals = data.get("totals") or {}
        if totals and float((data.get("coverage") or {}).get("share") or 0.0) >= COVERAGE_WARN:
            points.append(_trend_point(str(row["period_key"]), totals))
    if float((current.get("coverage") or {}).get("share") or 0.0) >= COVERAGE_WARN:
        points.append(_trend_point(key, current.get("totals") or {}))
    return points


def _trend_point(day: str, totals: dict[str, Any]) -> dict[str, Any]:
    point: dict[str, Any] = {"day": day, "2m": int((totals.get("2m") or {}).get("stations") or 0),
                             "lora": int((totals.get("lora") or {}).get("stations") or 0)}
    if "uhf" in totals:  # 70 cm FM counted since 2026-12-29: the days before have no value, not a zero
        point["uhf"] = int((totals.get("uhf") or {}).get("stations") or 0)
    return point


def _hourly(period: Period) -> dict[str, Any] | None:
    """Frames of the whole network in each hour of the period (the chart; the network as a whole, never a station),
    for periods counted from their start (the collector marks them "hfull")."""
    if not period.meta.get("hfull"):
        return None
    counts_by_hour = period.meta.get("h") or {}
    start, _end = periods.bounds(period.key)
    count = int(round(period.hours))
    until = count if period.now is None else max(1, min(count, int((period.now - start) // 3600) + 1))
    labels = [time.strftime("%H", time.localtime(start + index * 3600)) for index in range(count)]
    return {"labels": labels, "counts": [int(counts_by_hour.get(str(index), 0)) for index in range(count)],
            "until": until}


def daily(key: str, *, now: float | None = None) -> dict[str, Any]:
    """Everything the daily report says, as numbers and callsigns (``now``: the period is still running)."""
    global _HIDDEN, _WATCHED
    _HIDDEN = optout.load()
    _WATCHED = optout.load_watched()
    period = Period(key, now=now)
    stats: dict[str, Any] = {
        "kind": "daily", "period": key, "label": periods.label(key), "hours": round(period.hours, 1),
        "coverage": period.coverage(), "totals": period.totals(), "compare": _compare(key),
        "people": _people(period), "talk": _talk(period), "km": _km(period), "ears": _ears(period),
        "dx": _dx(period), "battery": _battery(period), "weather": _weather(period),
        "anomalies": _anomalies(period), "devices": _devices(period), "messages": _messages(period),
        "quiet": _quiet(period),
    }
    stats["records"] = _records(stats, key)
    stats["trend"] = _trend_points(key, stats)
    stats["hourly"] = _hourly(period)
    stats["lead_recent"], stats["avg_prev"] = _before(key)
    return stats


LEAD_MEMORY = 2  # the topic of the day: the kinds of the last reports it should not repeat (the user, 2026-12-01)


def _before(key: str) -> tuple[list[dict[str, str]], float | None]:
    """The topics of the day of the last LEAD_MEMORY reports (newest first: their kind, or the text of an older report
    the writer recognises) and yesterday's mean temperature (a topic: much warmer or colder than yesterday)."""
    recent: list[dict[str, str]] = []
    avg_prev = None
    for back in range(1, LEAD_MEMORY + 1):
        row = fetch_one("SELECT stats_json FROM journal_reports WHERE kind = 'daily' AND period_key = ?",
                        (periods.shift(key, -back),))
        try:
            data = json.loads(row["stats_json"] or "{}") if row is not None else {}
        except ValueError:
            data = {}
        report = data.get("report") or {}
        sections = report.get("summary") or report.get("sections") or []
        first = sections[0] if sections else None
        text = str(first[1][0]) if first and first[1] else ""
        if report:
            recent.append({"kind": str(report.get("lead_kind") or ""), "text": text})
        if back == 1:
            avg = (data.get("weather") or {}).get("avg") or {}
            avg_prev = float(avg["t"]) if avg.get("t") is not None else None
    return recent, avg_prev


# ------------------------------------------------------------------------------------------------ one month
def monthly(month: str, *, until: str | None = None) -> dict[str, Any]:
    """The month from its daily periods (up to ``until``: the month so far)."""
    global _HIDDEN
    _HIDDEN = optout.load()
    keys = [k for k in periods.month_keys(month) if until is None or k <= until]
    keys = [k for k in keys if observed(k)]
    stats: dict[str, Any] = {"kind": "monthly", "month": month, "label": periods.month_label(month),
                             "days": len(keys), "partial": until is not None}
    if not keys:
        return stats
    distinct: dict[str, set[str]] = defaultdict(set)
    frames: Counter[str] = Counter()
    per_station: Counter[str] = Counter()
    km: Counter[str] = Counter()
    devices: dict[str, set[str]] = defaultdict(set)
    heard: dict[tuple[str, str], set[str]] = defaultdict(set)
    battery: dict[str, float] = {}
    battery_top: dict[str, float] = {}  # the highest reading of the month: which series the battery belongs to
    anomalies: Counter[str] = Counter()
    messages = bulletins = 0
    senders: set[str] = set()
    busiest = None
    daily_totals = []
    days_series = []  # the charts: the month day by day and as a calendar
    for key in keys:
        period = Period(key)
        totals = period.totals()
        daily_totals.append(totals["stations"])
        days_series.append({"day": key, "stations": totals["stations"], "primary": totals["primary"]})
        if busiest is None or totals["stations"] > busiest["stations"]:
            busiest = {"day": key, "stations": totals["stations"]}
        for call in period.stations():
            row = period.row(call)
            distinct["all"].add(call)
            for system in period.systems.get(call, set()):
                distinct[system].add(call)
            frames[period.primary.get(call, "net")] += int(row.get("n", 0))
            per_station[call] += int(row.get("n", 0))
            if row.get("dev"):
                devices[str(row["dev"])].add(call)
            if row.get("bmin") is not None:
                battery[call] = min(battery.get(call, 99.0), float(row["bmin"]))
                battery_top[call] = max(battery_top.get(call, 0.0), float(row.get("bmax", row["bmin"])))
            anomalies["teleports"] += 1 if row.get("tele") else 0
            anomalies["long_paths"] += 1 if int(row.get("hops", 0)) >= 3 else 0
            anomalies["clocks"] += 1 if row.get("wxclk") else 0
            if row.get("msg"):
                senders.add(call)
            messages += int(row.get("msg", 0))
            bulletins += int(row.get("bln", 0))
        for base, value in _mobile_km(period).items():  # per callsign: its longest route of the day
            km[base] += value
        for hearer, kind, call, _seen, _direct in period.links:
            if kind in ("igate", "digi") and hearer in period.area and not is_cwop(call):
                heard[(kind, hearer)].add(call)
    stats["totals"] = {"stations": len(distinct["all"]), "frames": int(sum(frames.values())),
                       "per_day": round(sum(daily_totals) / len(daily_totals)),
                       **{system: {"stations": len(distinct[system]), "frames": int(frames[system])} for system in SYSTEMS}}
    stats["busiest"] = busiest
    stats["days_series"] = days_series
    stats["talkers"] = [{"call": c, "frames": int(n)} for c, n in _top(list(per_station.items()), 5)]
    named_km = [(c, v) for c, v in km.items() if not optout.is_hidden_base(c, _HIDDEN)]
    stats["km"] = {"top": [{"call": c, "km": int(round(v))} for c, v in _top(named_km, 5)],
                   "total": int(round(sum(km.values())))}
    stats["ears"] = {kind: [{"call": h, "stations": int(n)} for h, n in _top(
        [(hearer, float(len(calls))) for (k, hearer), calls in heard.items() if k == kind])] for kind in ("igate", "digi")}
    stats["devices"] = [{"name": n, "stations": len(c)} for n, c in
                        sorted(devices.items(), key=lambda item: (-len(item[1]), item[0]))[:TOP]]
    stats["messages"] = {"count": messages, "senders": len(senders), "bulletins": bulletins}
    stats["anomalies"] = dict(anomalies)
    low = []
    for call, volts in battery.items():
        if not _named(call):
            continue
        kind, limit, _swing = _battery_kind(battery_top[call])  # the nominal series, as in the daily report
        if kind is not None and volts < limit:
            low.append({"call": call, "v": round(volts, 2), "kind": kind,
                        "level": round(charge_level(kind, volts), 3)})
    stats["battery_low"] = sorted(low, key=lambda item: (item["level"], item["call"]))[:TOP]
    weather: dict[str, Any] = {}
    best_dx: dict[str, dict[str, Any]] = {}
    day_means: list[float] = []  # the mean temperature of each day (the user, 2026-11-26)
    for key in keys:
        day = stored_stats("daily", key) or {}
        day_avg = (day.get("weather") or {}).get("avg") or {}
        if day_avg.get("t") is not None:
            day_means.append(float(day_avg["t"]))
        for name, better in (("cold", lambda a, b: a["t"] < b["t"]), ("hot", lambda a, b: a["t"] > b["t"]),
                             ("gust", lambda a, b: a["ms"] > b["ms"]), ("rain", lambda a, b: a["mm"] > b["mm"])):
            item = (day.get("weather") or {}).get(name)
            if item and _named(str(item.get("call") or "")) and (name not in weather or better(item, weather[name])):
                weather[name] = {**item, "day": key}
        for system, item in (day.get("dx") or {}).items():
            if not (_named(str(item.get("call") or "")) and _named(str(item.get("hearer") or ""))):
                continue
            if float(item["km"]) > DX_MAX_KM:
                continue  # a wrong position kept by an older day
            if system not in best_dx or item["km"] > best_dx[system]["km"]:
                best_dx[system] = {**item, "day": key}
    if day_means:
        weather["avg"] = {"t": round(statistics.fmean(day_means), 1), "days": len(day_means)}
    stats["weather"] = weather
    stats["dx"] = best_dx
    history = history_days(keys[0])
    first_seen = {str(r["call"]): str(r["first"]) for r in fetch_all(
        "SELECT call, MIN(period_key) AS first FROM journal_station_period WHERE in_area = 1 GROUP BY call")}
    if history >= NEW_HISTORY:
        stats["new"] = sorted(c for c in distinct["all"] if first_seen.get(c, "") >= keys[0] and _named(c))[:12]
    previous = stored_stats("monthly", periods.previous_month(month))
    if previous and previous.get("totals") and not previous.get("partial"):
        stats["previous"] = {"stations": previous["totals"].get("stations"), "frames": previous["totals"].get("frames")}
    return stats
