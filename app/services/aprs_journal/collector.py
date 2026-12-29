"""APRS journal collector: every frame counted into per-period numbers that outlive the 6 h frame retention.

The station keeps frames for 6 hours only, so every few minutes the journal reads the frames it has not seen yet
(traffic_frames, by id) and the rows of the remote receive page (remote_heard, by id) and adds them to:

  journal_station_period  one row per period and station: frames, systems, positions, kilometres, battery, ...
  journal_link_period     who heard whom: iGates (gated), digipeaters (repeated), receivers (heard directly)
  journal_period_meta     the period as a whole: frames read, listening coverage, quiet spells
  journal_telemetry_def   PARM/UNIT/EQNS of stations, to read the battery voltage out of their telemetry
  journal_station_path    the hop counts a station's frames carry when nobody has touched them (SP3-2, WIDE2-2):
                          a frame with a lower count and no digipeater's mark went through a digipeater that does
                          not sign - it is no direct reception

Only reads: nothing is sent anywhere. Positions and times stay internal (kilometres, gaps, jumps are counted from
them) and are removed once the period's report is written.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Iterable

from app.db import _set_app_setting_on_connection, fetch_all, fetch_one, get_app_setting, get_connection, utc_now
from app.services.aprs_journal import periods, uhf
from app.services.aprs_journal.area import distance_km, in_silesia, valid_position

CURSOR_FRAMES = "journal.cursor.traffic_frames"
CURSOR_REMOTE = "journal.cursor.remote_heard"
BATCH_ROWS = 2000
BATCH_PAUSE_S = 0.2
MAX_BATCHES = 40
DEDUPE_S = 30.0  # the same frame from the same station within this time is one transmission (APRS-IS uses 30 s)
FAST_REPEAT_S = 120.0  # an identical frame again within this time (after the dedupe window) is a repeat
TELEPORT_KM = 20.0
BAD_JUMP_KM = 1000.0
TELEPORT_KMH = 400.0
AIR_KMH = 1200.0
JITTER_KM = 0.05  # GPS jitter of a parked tracker is not driving
DUAL_RETURN_KM = 2.0  # after a jump, back to where it was before: two transmitters on one callsign
FIXED_SPREAD_KM = 2.0  # a "stationary" station that moved farther than this travels
BUCKET_S = 600  # listening coverage in 10 minute buckets
KM_WINDOW_S = 300  # kilometres per 5 minute window: one callsign's SSIDs at the same time are not added up
RECENT_MAX = 60_000
SENDERS_MAX = 300  # the senders kept per gateway that puts internet frames on the air in plain form
WARNINGS_MAX = 40  # weather warnings kept per period
# Weather warnings broadcast on the air as bulletins (SP9DLK-13: "BLN1WX :IMGW st.1: Intensywne opady sniegu do
# 27.11 18:00", put on LoRa by SP9DLM-2) - the snow topic of the day (the user, 2026-11-28).
WARNING_RE = re.compile(r"(?i)\bIMGW\b|ostrze[zż]|\bwarning\b|\balert\b")
MESSAGE_ID_RE = re.compile(r"\{[A-Za-z0-9}]{1,6}$")
NIGHT_HOURS = (0, 7)  # a solar battery at night (local) ...
DAY_HOURS = (10, 15)  # ... and by day: did the panel charge it (snow on the panel)

AIR_SYMBOLS = frozenset({"/^", "\\^", "/'", "/O", "\\O", "/g", "/X"})
ALIAS_RE = re.compile(r"^(?:WIDE\d?(?:-\d)?|TRACE\d?(?:-\d)?|RELAY|ECHO|GATE|NOGATE|RFONLY|TCPIP|TCPXX|LOCAL|IGATE|"
                      r"WX|TEMP\d?(?:-\d)?|qA[A-Za-z])$", re.IGNORECASE)
WIDE_RE = re.compile(r"^(?:WIDE|TRACE)(\d)(?:-(\d))?$", re.IGNORECASE)
# A path alias with a hop count: WIDE2-2, SP3-2, TRACE3-1 - letters and at most one digit before the count, so never
# a callsign (a callsign has letters after its digit: SR9NFB-1).
HOP_ALIAS_RE = re.compile(r"^([A-Z]+\d?)-([1-7])$")
# WIDEn-N and TRACEn-N digipeaters sign the frame (New-N); some stations also send WIDE2-2 and WIDE2-1 in turn
# (SP9INZ-10). The regional aliases (SP3-2) are what some digipeaters pass on without signing: SR7BKI reached SP9DLM's
# receive page as "RF" with SP3-2, SP3-1 and - the same frame 2 s later - SP3* (2026-12-21). Only those are judged.
TRACED_STEM_RE = re.compile(r"^(?:WIDE|TRACE)\d$")
# The hop counts a station sends are remembered this long (2026-12-28): far stations, the ones a distance record is
# about, are heard seldom; a station that lowers its count for good is judged by the new count after this time.
PATH_KEEP_DAYS = 90
PATH_STEMS_MAX = 6
Q_RE = re.compile(r"^qA[A-Za-z]$")
BATTERY_RE = re.compile(r"(?i)(?:\bsolar\s*)?(?:\bbat(?:t|tery|teria|terie)?|\bvbat|\bakku|\bubat|\bu\s?bat|"
                        r"\bnapi[eę]cie)\s*[:=]?\s*(\d{1,2}(?:[.,]\d{1,3})?)\s*v(?![a-z])")
SOLAR_RE = re.compile(r"(?i)solar|\bpv\b|fotowolt|s[lł]o[nń]c|panel")
LORA_HINT_RE = re.compile(r"(?i)\blora\b|433[.,]775|434[.,]855")
WX_CLOCK_RE = re.compile(r"^[@/](\d{2})(\d{2})(\d{2})z")
ACK_RE = re.compile(r"^(?:ack|rej)[A-Za-z0-9}]{0,8}$", re.IGNORECASE)
CHANNEL_RE = re.compile(r"(?i)bat|akku|akum|napi|volt|vcc|vin|zasil|^u$|^ub|^v$|^vb")
WX_KEYS = ("temperature", "wind_", "rain", "humidity", "pressure")
INTERNAL_KEYS = ("_lat", "_lon", "_ts", "_in", "_flat", "_flon", "_plat", "_plon", "_tx", "_ph", "_pt", "_dh", "_jump",
                 "_kmb", "_pend", "_pts", "_pin", "_x1", "_far", "_bt0", "_bt1", "_sw", "_swp", "_home0")
HOME_KEYS = ("_pend", "_plat", "_plon", "_pts", "_pin")

_LOCK = threading.Lock()
_RECENT: "OrderedDict[tuple[str, str], float]" = OrderedDict()


# ------------------------------------------------------------------------------------------------ small helpers
def epoch_of(value: Any) -> float | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def base_call(call: str) -> str:
    return str(call or "").upper().split("-", 1)[0]


def normalize_call(call: Any) -> str:
    """A callsign as one station: upper case, no "used" mark, and "-0" is no SSID at all (SP9TKN-0 is SP9TKN - a
    gateway that re-sends what it hears as CALL-0 must not double the station; seen in the network 2026-11-25)."""
    text = str(call or "").strip().upper().rstrip("*")
    return text[:-2] if text.endswith("-0") else text


def split_path(path: str) -> dict[str, Any]:
    """What a TNC2 path says: used digipeaters, the iGate (when gated from RF), internet origin, requested hops."""
    elements = [item.strip() for item in str(path or "").split(",") if item.strip()]
    q_construct, igate, rf = "", "", elements
    for index, element in enumerate(elements):
        if Q_RE.match(element):
            q_construct = element
            igate = normalize_call(elements[index + 1]) if index + 1 < len(elements) else ""
            rf = elements[:index]
            break
    gated = q_construct in ("qAR", "qAO", "qAo")
    # Who put a frame heard on the air into the network: the iGate, or a gateway injecting it (qAS).
    relay = igate if q_construct in ("qAR", "qAO", "qAo", "qAS") else ""
    internet = not gated and (bool(q_construct) or any(e.upper().rstrip("*") in ("TCPIP", "TCPXX") for e in rf))
    last_used = max((i for i, e in enumerate(rf) if e.endswith("*")), default=-1)
    used = [normalize_call(e) for e in rf[: last_used + 1] if not ALIAS_RE.match(e.rstrip("*"))]
    remaining = 0
    for element in rf:
        match = WIDE_RE.match(element.rstrip("*"))
        if match and match.group(2) is not None and not element.endswith("*"):
            remaining += int(match.group(2))
    return {"used": used, "igate": igate if gated else "", "gated": gated, "internet": internet,
            "direct": last_used < 0, "hops": 0 if internet else len(used) + remaining, "relay": relay,
            "rf": rf}


def _hop_alias(element: str) -> tuple[str, int] | None:
    match = HOP_ALIAS_RE.match(str(element or "").strip().upper())
    if not match or TRACED_STEM_RE.match(match.group(1)):
        return None
    return match.group(1), int(match.group(2))


def hop_counts(elements: Iterable[str]) -> dict[str, int]:
    """The regional hop counts still in a path, per alias: "SP3-2" -> {"SP3": 2}; used elements (with "*") and the
    signing WIDE/TRACE aliases do not count."""
    counts: dict[str, int] = {}
    for element in elements:
        if str(element or "").strip().endswith("*"):
            continue
        alias = _hop_alias(element)
        if alias:
            counts[alias[0]] = max(counts.get(alias[0], 0), alias[1])
    return counts


def first_hop(elements: Iterable[str]) -> tuple[str, int] | None:
    """The regional alias a digipeater would take next - the first element not used yet (a digipeater always works
    on that one, so only it can have lost a hop unsigned): "SP3-1" -> ("SP3", 1); "WIDE1-1,SP3-1" -> None."""
    for element in elements:
        text = str(element or "").strip()
        if text and not text.endswith("*"):
            return _hop_alias(text)
    return None


def _path_fresh_from(period: str) -> str:
    return periods.shift(period, -PATH_KEEP_DAYS)


def hidden_hop(memory: dict[str, Any], first: tuple[str, int] | None, period: str) -> bool:
    """A frame with no digipeater's mark whose next regional alias has a lower hop count than the station sends
    when nobody has touched its frames: a digipeater passed it on without signing (2026-12-28: SR5NWR sends SP3-2,
    SP9DLM's receive page showed it once as "RF" with SP3-1 - it would have been a false 334 km direct reception)."""
    if first is None:
        return False
    stem, count = first
    since = _path_fresh_from(period)
    sent = [int(value) for value, seen in (memory.get(stem) or {}).items() if str(seen) >= since]
    return bool(sent) and count < max(sent)


def learn_path(memory: dict[str, Any], counts: dict[str, int], period: str) -> bool:
    """Remember the hop counts of a frame nobody signed (per alias: count -> the last period it was seen).
    Returns whether anything changed."""
    changed = False
    since = _path_fresh_from(period)
    for stem, count in counts.items():
        if stem not in memory and len(memory) >= PATH_STEMS_MAX:
            continue
        seen = memory.setdefault(stem, {})
        if str(seen.get(str(count), "")) < period:
            seen[str(count)] = period
            changed = True
        for value in [value for value, last in seen.items() if str(last) < since]:
            seen.pop(value)
            changed = True
    return changed


def injected_by(path: str) -> str | None:
    """Who put an internet frame on the air in plain form, without the third-party header: a frame heard on the radio
    whose path still says TCPIP (or carries a q construct). The gateway is the first used callsign after that mark;
    "" when it left no trace; None for a frame that is not one. SP9UOB-15, 2026-11-26: "TCPIP*,SP9UOB-15*" - 356
    frames of 103 senders from all over the world, which looked like stations heard on 2 m."""
    elements = [item.strip() for item in str(path or "").split(",") if item.strip()]
    for index, element in enumerate(elements):
        if element.rstrip("*").upper() in ("TCPIP", "TCPXX") or Q_RE.match(element):
            for later in elements[index + 1:]:
                bare = later.rstrip("*")
                if later.endswith("*") and not ALIAS_RE.match(bare):
                    return normalize_call(bare)
            return ""
    return None


def battery_from_comment(text: str) -> float | None:
    match = BATTERY_RE.search(str(text or ""))
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    return value if 2.5 <= value <= 60.0 else None


def parse_telemetry_values(text: str) -> list[float] | None:
    body = str(text or "")
    if not body.startswith("T#"):
        return None
    parts = body[2:].split(",")
    values: list[float] = []
    for part in parts[1:6]:
        try:
            values.append(float(part))
        except ValueError:
            values.append(float("nan"))
    return values or None


def telemetry_battery(defs: dict[str, Any], values: list[float]) -> float | None:
    """The battery voltage out of T# values with the station's PARM/UNIT/EQNS (None without a voltage channel)."""
    names = list(defs.get("parm") or [])
    units = list(defs.get("unit") or [])
    eqns = list(defs.get("eqns") or [])
    for index, raw in enumerate(values[:5]):
        name = str(names[index]).strip() if index < len(names) else ""
        unit = str(units[index]).strip().lower() if index < len(units) else ""
        if not name or not CHANNEL_RE.search(name):
            continue
        if unit and not unit.startswith("v"):
            continue
        a, b, c = 0.0, 1.0, 0.0
        if len(eqns) >= index * 3 + 3:
            try:
                a, b, c = (float(eqns[index * 3]), float(eqns[index * 3 + 1]), float(eqns[index * 3 + 2]))
            except ValueError:
                pass
        if raw != raw:  # NaN
            continue
        value = a * raw * raw + b * raw + c
        if 2.5 <= value <= 60.0:
            return round(value, 2)
    return None


def wx_clock_bad(info: str, received: float) -> bool:
    """A weather (or any timestamped) frame whose zulu time is zero or far from now: the station's clock is off."""
    match = WX_CLOCK_RE.match(str(info or ""))
    if not match:
        return False
    day, hour, minute = (int(part) for part in match.groups())
    if day == 0 and hour == 0 and minute == 0:
        return True
    if not (1 <= day <= 31 and hour < 24 and minute < 60):
        return True
    now = datetime.fromtimestamp(received, tz=timezone.utc)
    best = None
    for month_shift in (0, -1, 1):
        year, month = now.year, now.month + month_shift
        if month == 0:
            year, month = year - 1, 12
        elif month == 13:
            year, month = year + 1, 1
        try:
            stamp = datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if best is None or abs(stamp - received) < abs(best - received):
            best = stamp
    if best is None:
        return True
    return best - received > 45 * 60 or received - best > 26 * 3600


def is_weather(aprs: dict[str, Any]) -> bool:
    data = aprs.get("data")
    if isinstance(data, dict) and any(str(key).startswith(WX_KEYS) for key in data):
        return True
    return str(aprs.get("symbol") or "").endswith("_") and aprs.get("packet_group") == "position"


def _dedupe(call: str, info: str, moment: float) -> bool:
    """True when this frame repeats one already counted within DEDUPE_S (a digipeated or gated copy)."""
    key = (call, hashlib.sha1(info.encode("utf-8", "replace")).hexdigest()[:16])
    last = _RECENT.get(key)
    _RECENT[key] = moment
    _RECENT.move_to_end(key)
    while len(_RECENT) > RECENT_MAX:
        _RECENT.popitem(last=False)
    return last is not None and abs(moment - last) <= DEDUPE_S


def own_call() -> str:
    try:
        from app.services.content import get_station_settings

        station = get_station_settings(include_tx_runtime=False)
    except Exception:  # noqa: BLE001 - no settings: no own station
        return ""
    callsign = str(station.get("callsign") or "").strip().upper()
    ssid = str(station.get("ssid") or "").strip()
    return f"{callsign}-{ssid}" if callsign and ssid and ssid != "0" else callsign


# ------------------------------------------------------------------------------------------------ the batch
class _Batch:
    """The rows touched by one batch of frames, loaded once and written back together."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.links: dict[tuple[str, str, str, str], list[int]] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self.telemetry: dict[str, dict[str, Any]] = {}
        self.telemetry_dirty: set[str] = set()
        self.paths: dict[str, dict[str, Any]] = {}
        self.paths_dirty: set[str] = set()
        # 70 cm FM gateways and their 2 m digipeaters (bramki-70cm.txt, 2026-12-29).
        listed = uhf.load()
        self.uhf_gateways, self.crossband = listed.gateways, listed.crossband
        self.dirty: set[tuple[str, str]] = set()
        self.fresh: set[str] = set()  # periods with no meta yet: their hourly counts may start at the beginning

    # loading
    def prefetch(self, keys: Iterable[tuple[str, str]]) -> None:
        wanted: dict[str, set[str]] = {}
        for period, call in keys:
            if (period, call) not in self.rows:
                wanted.setdefault(period, set()).add(call)
        for period, calls in wanted.items():
            ordered = sorted(calls)
            for start in range(0, len(ordered), 400):
                chunk = ordered[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for row in fetch_all(f"SELECT call, frames, data_json FROM journal_station_period "
                                     f"WHERE period_key = ? AND call IN ({marks})", (period, *chunk)):
                    try:
                        data = json.loads(row["data_json"] or "{}")
                    except ValueError:
                        data = {}
                    data["n"] = int(row["frames"] or 0)
                    self.rows[(period, str(row["call"]))] = data
            for call in ordered:
                self.rows.setdefault((period, call), {"n": 0})

    def row(self, period: str, call: str) -> dict[str, Any]:
        key = (period, call)
        if key not in self.rows:
            self.prefetch([key])
        self.dirty.add(key)
        return self.rows[key]

    def peek(self, period: str, call: str) -> dict[str, Any] | None:
        return self.rows.get((period, call))

    def period_meta(self, period: str) -> dict[str, Any]:
        if period not in self.meta:
            row = fetch_one("SELECT data_json FROM journal_period_meta WHERE period_key = ?", (period,))
            if row is None:
                self.fresh.add(period)
            try:
                self.meta[period] = json.loads(row["data_json"]) if row is not None else {}
            except ValueError:
                self.meta[period] = {}
        return self.meta[period]

    def telemetry_defs(self, call: str) -> dict[str, Any]:
        if call not in self.telemetry:
            row = fetch_one("SELECT data_json FROM journal_telemetry_def WHERE call = ?", (call,))
            try:
                self.telemetry[call] = json.loads(row["data_json"]) if row is not None else {}
            except ValueError:
                self.telemetry[call] = {}
        return self.telemetry[call]

    def station_paths(self, call: str) -> dict[str, Any]:
        if call not in self.paths:
            row = fetch_one("SELECT data_json FROM journal_station_path WHERE call = ?", (call,))
            try:
                self.paths[call] = json.loads(row["data_json"]) if row is not None else {}
            except ValueError:
                self.paths[call] = {}
        return self.paths[call]

    def direct(self, period: str, call: str, signed: bool, elements: Iterable[str]) -> bool:
        """Heard straight from the station: no digipeater signed the frame and its next regional alias has no lower
        hop count than the station sends. A frame nobody signed teaches the station's counts (after it was judged)."""
        if signed:
            return False
        elements = list(elements)
        counts = hop_counts(elements)
        if not counts:
            return True
        memory = self.station_paths(call)
        hidden = hidden_hop(memory, first_hop(elements), period)
        if learn_path(memory, counts, period):
            self.paths_dirty.add(call)
        return not hidden

    def link(self, period: str, hearer: str, kind: str, call: str, *, direct: bool = False) -> None:
        if not hearer or not call or hearer == call:
            return
        counts = self.links.setdefault((period, hearer, kind, call), [0, 0])
        counts[0] += 1
        if direct:
            counts[1] += 1

    # writing
    def write(self, cursor_key: str, cursor_value: int) -> None:
        now = utc_now()
        with get_connection() as connection:
            for key in self.dirty:
                data = self.rows[key]
                spread = float(data.get("spread") or 0.0)
                mobile = 1 if (data.get("mob") or spread >= FIXED_SPREAD_KM) else 0
                fixed = 1 if (data.get("stat") and not mobile and data.get("pin")) else 0
                stored = {name: value for name, value in data.items() if name != "n"}
                connection.execute(
                    "INSERT INTO journal_station_period(period_key, call, frames, in_area, fixed, mobile, data_json, "
                    "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(period_key, call) DO UPDATE SET "
                    "frames = excluded.frames, in_area = excluded.in_area, fixed = excluded.fixed, "
                    "mobile = excluded.mobile, data_json = excluded.data_json, updated_at = excluded.updated_at",
                    (key[0], key[1], int(data.get("n") or 0), 1 if data.get("pin") else 0, fixed, mobile,
                     json.dumps(stored, separators=(",", ":"), sort_keys=True), now))
            for (period, hearer, kind, call), (seen, direct) in self.links.items():
                connection.execute(
                    "INSERT INTO journal_link_period(period_key, hearer, kind, call, seen, direct) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(period_key, hearer, kind, call) DO UPDATE SET "
                    "seen = seen + excluded.seen, direct = direct + excluded.direct",
                    (period, hearer, kind, call, seen, direct))
            for period, data in self.meta.items():
                connection.execute(
                    "INSERT INTO journal_period_meta(period_key, data_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(period_key) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at",
                    (period, json.dumps(data, separators=(",", ":"), sort_keys=True), now))
            for call in self.telemetry_dirty:
                connection.execute(
                    "INSERT INTO journal_telemetry_def(call, data_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(call) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at",
                    (call, json.dumps(self.telemetry[call], separators=(",", ":"), sort_keys=True), now))
            for call in self.paths_dirty:
                connection.execute(
                    "INSERT INTO journal_station_path(call, data_json, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(call) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at",
                    (call, json.dumps(self.paths[call], separators=(",", ":"), sort_keys=True), now))
            _set_app_setting_on_connection(connection, cursor_key, str(cursor_value))
        self.links.clear()
        self.dirty.clear()
        self.telemetry_dirty.clear()
        self.paths_dirty.clear()


# ------------------------------------------------------------------------------------------------ per frame
def _bump(data: dict[str, Any], name: str, amount: float = 1) -> None:
    data[name] = data.get(name, 0) + amount


HOURLY_START_S = 900  # a period whose first frame came this soon after its start has its hourly counts from the start


def _hour(batch: _Batch, period: str, moment: float) -> None:
    """Transmissions of the whole network in each hour of the period (the chart "traffic through the day")."""
    hours = batch.period_meta(period).setdefault("h", {})
    index = str(max(0, int((moment - _period_start(period)) // 3600)))
    hours[index] = int(hours.get(index, 0)) + 1


def _coverage(batch: _Batch, period: str, moment: float) -> None:
    meta = batch.period_meta(period)
    if period in batch.fresh:
        batch.fresh.discard(period)
        if moment - _period_start(period) < HOURLY_START_S:
            meta["hfull"] = 1  # counted from the start: the hourly chart may show this period
    start, _end = periods.bounds(period)
    bucket = int((moment - start) // BUCKET_S)
    buckets = meta.setdefault("b", [])
    if bucket >= 0 and bucket not in buckets:
        buckets.append(bucket)
        buckets.sort()
    meta["frames"] = int(meta.get("frames") or 0) + 1


def _quiet(batch: _Batch, period: str, system: str, moment: float) -> None:
    """The longest spell without a frame on a system, as heard by receivers in the area."""
    meta = batch.period_meta(period)
    spells = meta.setdefault("sil", {})
    last, longest = spells.get(system, [None, 0])
    if last is None:
        spells[system] = [moment, longest]  # the wait for the first frame is no quiet spell (nothing listened yet)
        return
    if moment > last:
        longest = max(longest, moment - last)
        spells[system] = [moment, longest]


def _km_windows(data: dict[str, Any], since: float, moment: float, km: float, start: float) -> None:
    """The kilometres of one step spread over the 5 minute windows it took (internal, dropped when the period closes).
    Per window the longest SSID of a callsign counts: driving one after another adds up, at the same time it does not."""
    windows = data.setdefault("_kmb", {})
    since = max(float(since), start)
    if moment <= since:
        index = str(max(0, int((moment - start) // KM_WINDOW_S)))
        windows[index] = round(float(windows.get(index, 0.0)) + km, 4)
        return
    span = moment - since
    cursor = since
    while cursor < moment:
        number = int((cursor - start) // KM_WINDOW_S)
        edge = min(moment, start + (number + 1) * KM_WINDOW_S)
        index = str(number)
        windows[index] = round(float(windows.get(index, 0.0)) + km * (edge - cursor) / span, 4)
        cursor = edge


def callsign_km(rows: Iterable[tuple[str, dict[str, Any]]]) -> dict[str, float]:
    """Kilometres per callsign (the user, 2026-11-25): its SSIDs one after another add up, at the same time they do not
    (two trackers in one car) - per 5 minute window the longest of them counts. Kilometres without windows (collected
    before the windows existed) count by the longest SSID. Mobile stations only."""
    windows: dict[str, dict[str, float]] = {}
    loose: dict[str, float] = {}
    for call, data in rows:
        km = float(data.get("km") or 0.0)
        if not data.get("mobile") or km <= 0:
            continue
        base = base_call(call)
        mine = data.get("_kmb") or {}
        merged = windows.setdefault(base, {})
        for index, value in mine.items():
            merged[index] = max(merged.get(index, 0.0), float(value))
        rest = km - sum(float(value) for value in mine.values())
        if rest > 0.01:
            loose[base] = max(loose.get(base, 0.0), rest)
    return {base: round(sum(windows.get(base, {}).values()) + loose.get(base, 0.0), 3)
            for base in set(windows) | set(loose)}


def _excursion_back(data: dict[str, Any], pending: dict[str, Any]) -> None:
    """Far away and back at once: a corrupted copy of the position (counted for the iGate or receiver that passed it)
    or - again and again to the same other spot - a second transmitter on the callsign (2026-11-25: SP9DLM 71 km
    away for one frame, the longitude 019 instead of 018, gated by one iGate)."""
    _bump(data, "dual")
    via = str(pending.get("via") or "")
    passed = data.setdefault("gvia", {})
    passed[via] = int(passed.get(via, 0)) + 1
    spot = pending.get("x") or []
    if len(spot) != 2:
        return
    first = data.get("_x1")
    if first is None:
        data["_x1"] = spot
    elif distance_km(first[0], first[1], spot[0], spot[1]) <= DUAL_RETURN_KM:
        _bump(data, "xsame")  # the same other place again: a second transmitter rather than broken frames


def _spread(data: dict[str, Any], lat: float, lon: float) -> None:
    """How far the station got from its first position. One frame far away does not count yet (a corrupted copy
    must not turn a fixed station into a mobile one); two in a row do, by the nearer of the two."""
    if "_flat" not in data:
        data["_flat"], data["_flon"] = lat, lon
        return
    away = distance_km(data["_flat"], data["_flon"], lat, lon)
    if away < FIXED_SPREAD_KM:
        data.pop("_far", None)
        data["spread"] = round(max(float(data.get("spread") or 0.0), away), 3)
        return
    if data.get("_far") is not None:
        data["spread"] = round(max(float(data.get("spread") or 0.0), min(away, float(data["_far"]))), 3)
    data["_far"] = away


def _position(data: dict[str, Any], lat: float, lon: float, moment: float, symbol: str,
              start: float | None = None, via: str = "") -> None:
    if abs(lat) < 1e-4 and abs(lon) < 1e-4:
        _bump(data, "nofix")  # 0/0: a GPS without a fix yet, not a place (2026-11-26)
        return
    if not valid_position(lat, lon):
        _bump(data, "bad")
        return
    if data.get("_lat") is not None and distance_km(data["_lat"], data["_lon"], lat, lon) > BAD_JUMP_KM:
        _bump(data, "bad")  # half a continent away: a broken position (or a decoding error), not a journey
        return
    inside = in_silesia(lat, lon)
    last_lat, last_lon, last_ts, last_in = data.get("_lat"), data.get("_lon"), data.get("_ts"), data.get("_in")
    pending = data.get("_pend")
    if last_lat is not None and last_lon is not None and last_ts is not None:
        step = distance_km(last_lat, last_lon, lat, lon)
        elapsed = moment - float(last_ts)
        limit = AIR_KMH if symbol in AIR_SYMBOLS else TELEPORT_KMH
        returned = bool(pending) and data.get("_plat") is not None and \
            distance_km(data["_plat"], data["_plon"], lat, lon) <= DUAL_RETURN_KM
        if returned:
            # Back home with the next frame, however long that took - a station beaconing every 10 minutes "drives"
            # 57 km back at 340 km/h, below the teleport speed (SR9WXJ, 2026-11-27): the frames far away were a
            # corrupted copy or a second transmitter. On from the last good position, as if they never came.
            _excursion_back(data, pending)
            last_lat, last_lon, last_in = data["_plat"], data["_plon"], data.get("_pin")
            last_ts = data.get("_pts") if data.get("_pts") is not None else last_ts
            for key in HOME_KEYS:
                data.pop(key, None)
        elif step > TELEPORT_KM and (elapsed <= 0 or step / (elapsed / 3600.0) > limit):
            # Too far too fast: the next frame decides - back home is a corrupted copy (or a second transmitter),
            # staying there is a teleport. Until then this position counts for nothing.
            if not pending:
                data["_plat"], data["_plon"], data["_pts"], data["_pin"] = last_lat, last_lon, last_ts, last_in
            before = pending or {}
            data["_pend"] = {"km": round(max(step, float(before.get("km") or 0.0)), 1),
                             "via": str(before.get("via") or via or ""),
                             "x": before.get("x") or [round(lat, 4), round(lon, 4)]}
            data["_lat"], data["_lon"], data["_ts"], data["_in"] = lat, lon, moment, 1 if inside else 0
            return
        elif pending:
            _bump(data, "tele")  # it stayed there: a real jump
            data["jump"] = round(max(float(data.get("jump") or 0.0), float(pending.get("km") or 0.0)), 1)
            for key in HOME_KEYS:
                data.pop(key, None)
    _bump(data, "pos")
    _bump(data, "pin" if inside else "pout")
    data["rlat"], data["rlon"] = round(lat, 5), round(lon, 5)
    _spread(data, lat, lon)
    if last_lat is not None and last_lon is not None and last_ts is not None:
        step = distance_km(last_lat, last_lon, lat, lon)
        if step >= JITTER_KM:
            data["kmall"] = round(float(data.get("kmall") or 0.0) + step, 3)
            if inside and last_in:
                data["km"] = round(float(data.get("km") or 0.0) + step, 3)
                if start is not None:
                    _km_windows(data, float(last_ts), moment, step, start)
    data["_lat"], data["_lon"], data["_ts"], data["_in"] = lat, lon, moment, 1 if inside else 0


def _device(data: dict[str, Any], destination: str, info: str) -> None:
    if data.get("dev"):
        return
    try:
        from app.services.aprs_device_identification import lookup_aprs_device_identification

        found = lookup_aprs_device_identification(destination=destination, info=info) or {}
    except Exception:  # noqa: BLE001 - no device database: no device names
        found = {}
    name = str(found.get("short_name") or found.get("identified_as") or "").strip()
    if name:
        data["dev"] = name[:60]
        if found.get("class_code"):
            data["devc"] = str(found["class_code"])[:20]
        if "lora" in name.lower():
            data["lora"] = 1


@functools.lru_cache(maxsize=16)
def _period_start(period: str) -> float:
    return periods.bounds(period)[0]


# A position with 60 or more minutes ("4967.87N"): degrees with decimals written into the minutes field. Read as it
# stands it lands far away - SR9SMR-5's weather station 50 km north, in Tychy instead of Szczyrk, which made "two
# places" of one (the user, 2026-11-26: skip that position and report it).
BAD_MINUTES_RE = re.compile(r"(?<![\d.])\d{2}(\d{2})\.\d{2}[NS].\d{3}(\d{2})\.\d{2}[EW]")
SOFTWARE_KINDS = 4  # the programs remembered per station and period


def bad_minutes(info: str) -> bool:
    match = BAD_MINUTES_RE.search(str(info or ""))
    return bool(match) and (int(match.group(1)) >= 60 or int(match.group(2)) >= 60)


def _software(data: dict[str, Any], destination: str, lat: float | None = None, lon: float | None = None) -> None:
    """The program that sent a position beacon (its destination, the "tocall") and the position it gave: two programs
    taking turns under one callsign with positions apart are two devices on one SSID (SR9SMR-5: a weather station and
    an aprx FANET gateway, 2026-11-26); the same position from both is one site (SR9NRA, SR9WXM)."""
    tocall = destination.split("-")[0].strip().upper()[:9]
    if not tocall:
        return
    previous = data.get("_sw")
    if previous and previous != tocall:
        _bump(data, "swx")
    data["_sw"] = tocall
    programs = data.setdefault("sws", {})
    if tocall in programs or len(programs) < SOFTWARE_KINDS:
        programs[tocall] = int(programs.get(tocall, 0)) + 1
        if lat is not None and lon is not None and not (abs(lat) < 1e-4 and abs(lon) < 1e-4):
            data.setdefault("_swp", {})[tocall] = [round(lat, 4), round(lon, 4)]  # also a badly written one


def _seed_home(data: dict[str, Any], call: str, period: str, moment: float) -> None:
    """The first position of a fixed station in a period starts from where it stood the day before: a broken first
    frame far away is then a corrupted copy (back home with the next frame), not a jump back home. SR9WXJ, 26.11:
    one bad position as the first frame of the day became "a jump of 57 km" (2026-11-27). Mobiles start fresh."""
    data["_home0"] = 1
    row = fetch_one("SELECT data_json, fixed, mobile FROM journal_station_period WHERE call = ? AND period_key < ? "
                    "ORDER BY period_key DESC LIMIT 1", (call, period))
    if row is None or not row["fixed"] or row["mobile"]:
        return
    try:
        before = json.loads(row["data_json"] or "{}")
    except ValueError:
        return
    if before.get("rlat") is None or before.get("rlon") is None:
        return
    lat, lon = float(before["rlat"]), float(before["rlon"])
    data["_lat"], data["_lon"], data["_ts"], data["_in"] = lat, lon, moment, 1 if in_silesia(lat, lon) else 0


def _station_frame(batch: _Batch, period: str, call: str, parsed: dict[str, Any], moment: float, *,
                   counted: bool, via: str = "") -> dict[str, Any]:
    """What one frame says about the station that sent it."""
    aprs = parsed.get("aprs_data") or {}
    data = batch.row(period, call)
    info = str(parsed.get("logical_info") or "")
    if counted:
        _bump(data, "n")
        _hour(batch, period, moment)
        last_tx = data.get("_tx")
        if last_tx is not None and moment > float(last_tx):
            gap = moment - float(last_tx)
            data["gap"] = round(min(float(data.get("gap") or gap), gap), 1)
        digest = hashlib.sha1(info.encode("utf-8", "replace")).hexdigest()[:16]
        if data.get("_ph") == digest and data.get("_pt") is not None and moment - float(data["_pt"]) <= FAST_REPEAT_S:
            _bump(data, "rep")
        data["_tx"], data["_ph"], data["_pt"] = moment, digest, moment
    _device(data, str(parsed.get("logical_destination") or ""), info)
    group = str(aprs.get("packet_group") or "")
    kind = str(aprs.get("packet_type_code") or "")
    comment = str(aprs.get("comment") or "")
    if group in ("position", "status") and comment:
        if LORA_HINT_RE.search(comment):
            data["lora"] = 1
        volts = battery_from_comment(comment)
        if volts is not None:
            _battery(data, volts, "c", moment if counted else None)
        if SOLAR_RE.search(comment):
            data["solar"] = 1
    if not counted:
        return data
    if group == "position":
        # The program of the station's own position beacons only: objects, telemetry and status frames of a second
        # program at the same site (SR9KFZ-2: aprx objects + a telemetry script) make no second device (2026-11-26).
        symbol = str(aprs.get("symbol") or "")
        if symbol:
            data["sym"] = symbol
        entity = str(aprs.get("entity_class") or "")
        if entity == "mobile":
            _bump(data, "mob")
        elif entity == "stationary":
            _bump(data, "stat")
        try:
            lat, lon = float(aprs.get("latitude")), float(aprs.get("longitude"))
        except (TypeError, ValueError):
            lat = lon = None  # type: ignore[assignment]
        # A Mic-E destination is the latitude, not a program.
        if "mic" not in kind.lower():
            _software(data, str(parsed.get("logical_destination") or ""), lat, lon)
        if lat is not None and lon is not None:
            if bad_minutes(info):
                _bump(data, "badfmt")  # read as it stands it lands far away: no place, no km, no jumps
            else:
                if data.get("_lat") is None and not data.get("_home0"):
                    _seed_home(data, call, period, moment)
                _position(data, lat, lon, moment, symbol, _period_start(period), via)
        if is_weather(aprs):
            _bump(data, "wx")
        if kind.endswith("timestamped") and wx_clock_bad(info, moment):
            _bump(data, "wxclk")
    elif group == "status":
        _bump(data, "st")
    elif group in ("object", "item"):
        _bump(data, "obj")
    elif kind == "telemetry":
        _bump(data, "tel")
        values = parse_telemetry_values(comment or info)
        defs = batch.telemetry_defs(call)
        if values and defs:
            volts = telemetry_battery(defs, values)
            if volts is not None:
                _battery(data, volts, "t", moment)
    elif kind == "telemetry_definition":
        _telemetry_definition(batch, str(aprs.get("addressee") or call), comment)
    elif kind == "message":
        if not ACK_RE.match(comment.strip()):
            _bump(data, "msg")
    elif kind in ("bulletin", "group_bulletin", "announcement"):
        _bump(data, "bln")
    return data


def _battery(data: dict[str, Any], volts: float, source: str, moment: float | None = None) -> None:
    data["bmin"] = round(min(float(data.get("bmin", volts)), volts), 2)
    data["bmax"] = round(max(float(data.get("bmax", volts)), volts), 2)
    data["blast"] = round(volts, 2)
    data["bsrc"] = source
    if moment is not None:  # a transmission of its own (not a copy): the readings and their span, for "stuck"
        _bump(data, "bn")
        data["_bt0"] = min(float(data.get("_bt0", moment)), moment)
        data["_bt1"] = max(float(data.get("_bt1", moment)), moment)
        hour = datetime.fromtimestamp(moment).hour
        if NIGHT_HOURS[0] <= hour < NIGHT_HOURS[1]:
            data["bnt"] = round(min(float(data.get("bnt", volts)), volts), 2)
        elif DAY_HOURS[0] <= hour < DAY_HOURS[1]:
            data["bdy"] = round(max(float(data.get("bdy", volts)), volts), 2)


def _warning(batch: _Batch, period: str, sender: str, gateway: str, parsed: dict[str, Any], moment: float) -> None:
    """A weather warning heard on the air as a bulletin: its text, who issued it, which gateway put it on the air
    and how many times (one transmission once)."""
    aprs = parsed.get("aprs_data") or {}
    kind = str(aprs.get("packet_type_code") or "")
    addressee = str(aprs.get("addressee") or "").strip().upper()
    if kind not in ("bulletin", "group_bulletin", "announcement") and not addressee.startswith("BLN"):
        return
    text = MESSAGE_ID_RE.sub("", str(aprs.get("comment") or "")).strip()
    if not text or not WARNING_RE.search(text):
        return
    warnings = batch.period_meta(period).setdefault("warn", {})
    key = f"{sender}|{text}"[:200]
    entry = warnings.get(key)
    if entry is None:
        if len(warnings) >= WARNINGS_MAX:
            return
        entry = warnings[key] = {"from": sender, "via": gateway, "text": text[:120], "n": 0}
    entry["n"] = int(entry.get("n") or 0) + 1
    entry["last"] = round(moment)
    if gateway and not entry.get("via"):
        entry["via"] = gateway


def _telemetry_definition(batch: _Batch, addressee: str, text: str) -> None:
    call = normalize_call(addressee)
    head, _sep, rest = str(text or "").partition(".")
    field = {"PARM": "parm", "UNIT": "unit", "EQNS": "eqns"}.get(head.strip().upper())
    if not call or not field:
        return
    defs = batch.telemetry_defs(call)
    defs[field] = [part.strip() for part in rest.split(",")][:15]
    batch.telemetry_dirty.add(call)


# ------------------------------------------------------------------------------------------------ frames
def _band_of(row: Any) -> str:
    band = str(row["band"] or "").lower()
    if band == "2m":
        return "2m"
    if band in ("70cm", "lora"):
        return "lora"
    return ""


def _process_frame(batch: _Batch, row: Any, own: str) -> None:
    from app.services.content import parse_tnc2_frame

    moment = epoch_of(row["created_at"])
    if moment is None:
        return
    period = periods.key_at(moment)
    _coverage(batch, period, moment)
    try:
        parsed = parse_tnc2_frame(str(row["line"] or ""))
    except Exception:  # noqa: BLE001 - a frame the parser chokes on counts as unreadable
        parsed = None
    if not parsed:
        meta = batch.period_meta(period)
        meta["unparsed"] = int(meta.get("unparsed") or 0) + 1
        return
    direction = str(row["direction"] or "")
    source_kind = str(row["source_kind"] or "")
    band = _band_of(row)
    call = normalize_call(parsed.get("logical_source_key"))
    if not call:
        return
    path = split_path(str(parsed.get("logical_path") or ""))
    if parsed.get("is_third_party"):
        # Internet traffic put on the air by a gateway and heard by our own radios: counted for the gateway only (not
        # as RF traffic of the station inside), one transmission once. Messages are what an iGate passes on ("tpm");
        # anything else is worth a look ("tp"). Every gateway heard here (the user, 2026-11-28).
        gateway = normalize_call(parsed.get("source"))
        inner_group = str((parsed.get("aprs_data") or {}).get("packet_group") or "")
        if gateway and source_kind == "rf" and not _dedupe(gateway, str(parsed.get("info") or ""), moment):
            _bump(batch.row(period, gateway), "tpm" if inner_group in ("message", "query") else "tp")
            _warning(batch, period, call, gateway, parsed, moment)
        return
    info = str(parsed.get("logical_info") or "")
    if source_kind == "rf":
        gateway = injected_by(str(parsed.get("path") or ""))
        if gateway is not None:
            # Internet traffic on the air WITHOUT the third-party header: it is not the sender heard on the radio, nor
            # a digipeat - only the gateway's ("tpraw" + its senders). Still traffic on the channel.
            if band:
                _quiet(batch, period, band, moment)
            if gateway and not _dedupe(gateway, f"{call}>{info}", moment):
                data = batch.row(period, gateway)
                _bump(data, "tpraw")
                senders = data.setdefault("isrc", {})
                if call in senders or len(senders) < SENDERS_MAX:
                    senders[call] = int(senders.get(call, 0)) + 1
                _warning(batch, period, call, gateway, parsed, moment)
            return
    if direction == "tx":
        if call != own:
            # The station's own digipeats and gating: the station as a digipeater and an iGate.
            if source_kind == "rf":
                batch.link(period, own, "digi", call)
            else:
                batch.link(period, own, "igate", call,
                           direct=batch.direct(period, call, not path["direct"], path["rf"]))
            return
        counted = not _dedupe(call, info, moment)
        data = _station_frame(batch, period, call, parsed, moment, counted=counted, via=own)
        if source_kind == "rf" and band:
            _bump(data, "rf2m" if band == "2m" else "rflora")
            _quiet(batch, period, band, moment)
        else:
            _bump(data, "net")
        return
    counted = not _dedupe(call, info, moment)
    if counted and source_kind == "rf":
        _warning(batch, period, call, "", parsed, moment)
    # Who passed this copy on: the iGate (or injecting gateway), the station's own receiver, or nobody (internet).
    via = path["relay"] or (own if source_kind == "rf" else "")
    data = _station_frame(batch, period, call, parsed, moment, counted=counted, via=via)
    for digi in path["used"]:
        batch.link(period, digi, "digi", call)
    # The first digipeater is the 2 m side of a 70 cm gateway: maybe a copy of a 70 cm frame (2026-12-29). Counted
    # here, the numbers decide later - it leaves 2 m only for a station that 70 cm gateway heard in the period.
    crossband = bool(path["used"]) and path["used"][0] in batch.crossband
    if source_kind == "rf" and band:
        _bump(data, "rf2m" if band == "2m" else "rflora")
        if band == "lora":
            data["lora"] = 1
        if band == "2m" and crossband:
            _bump(data, "x70")
        if batch.direct(period, call, not path["direct"], path["rf"]):
            _bump(data, "odir")
            batch.link(period, own, "rxd", call, direct=True)
        _quiet(batch, period, band, moment)
    elif path["gated"]:
        _bump(data, "isrf")
        if crossband:
            _bump(data, "x70")
        batch.link(period, path["igate"], "igate", call,
                   direct=batch.direct(period, call, not path["direct"], path["rf"]))
        igate_row = batch.peek(period, path["igate"])
        if igate_row is not None and igate_row.get("rlat") is not None and \
                in_silesia(igate_row["rlat"], igate_row["rlon"]):
            if path["igate"] in batch.uhf_gateways:
                system = "uhf"
            else:
                system = "lora" if (data.get("lora") or "lora" in str(igate_row.get("dev") or "").lower()) else "2m"
            _quiet(batch, period, system, moment)
    elif row["interface_id"] is None and "cwop" in str(row["source"] or "").lower():
        _bump(data, "cwop")
    else:
        _bump(data, "net")
    if counted and path["hops"] > int(data.get("hops") or 0):
        data["hops"] = path["hops"]


def _collect_frames(own: str, max_batches: int) -> int:
    stored = get_app_setting(CURSOR_FRAMES)
    if stored is None or not str(stored).strip().lstrip("-").isdigit():
        start, _end = periods.bounds(periods.key_at(datetime.now().timestamp()))
        since = datetime.fromtimestamp(start, tz=timezone.utc).isoformat(timespec="seconds")
        first = fetch_one("SELECT min(id) AS id FROM traffic_frames WHERE created_at >= ?", (since,))
        cursor = int(first["id"]) - 1 if first is not None and first["id"] is not None else 0
    else:
        cursor = int(stored)
    total = 0
    for _ in range(max_batches):
        rows = fetch_all("SELECT id, direction, source, source_kind, interface_id, band, line, created_at "
                         "FROM traffic_frames WHERE id > ? ORDER BY id LIMIT ?", (cursor, BATCH_ROWS))
        if not rows:
            break
        batch = _Batch()
        keys: set[tuple[str, str]] = set()
        for row in rows:
            moment = epoch_of(row["created_at"])
            if moment is None:
                continue
            period = periods.key_at(moment)
            head = normalize_call(str(row["line"] or "").split(">", 1)[0])
            if head:
                keys.add((period, head))
            if ",qA" in str(row["line"] or ""):
                igate = str(row["line"]).split(",qA", 1)[1][2:].split(":", 1)[0].lstrip(",").split(",")[0]
                if igate:
                    keys.add((period, normalize_call(igate)))
        batch.prefetch(keys)
        for row in rows:
            _process_frame(batch, row, own)
        cursor = int(rows[-1]["id"])
        batch.write(CURSOR_FRAMES, cursor)
        total += len(rows)
        if len(rows) < BATCH_ROWS:
            break
        time.sleep(BATCH_PAUSE_S)  # a backlog (after a start) in small bites: the window stays responsive
    return total


# ------------------------------------------------------------------------------------------------ remote page
def _observed(period_keys: Iterable[str]) -> set[str]:
    """The periods in which the journal read frames itself: only those take rows of the remote page. Its rows are not
    in time order (a station heard hours ago can come in late), and a period the station never listened to must not
    appear out of a few late rows (2026-11-25: an empty report for the day before the journal started)."""
    wanted = sorted(set(period_keys))
    found: set[str] = set()
    if not wanted:
        return found
    marks = ",".join("?" for _ in wanted)
    for row in fetch_all(f"SELECT period_key, data_json FROM journal_period_meta WHERE period_key IN ({marks})",
                         tuple(wanted)):
        try:
            frames = int((json.loads(row["data_json"] or "{}") or {}).get("frames") or 0)
        except (TypeError, ValueError, AttributeError):
            frames = 0
        if frames > 0:
            found.add(str(row["period_key"]))
    return found


def _collect_remote(max_batches: int) -> int:
    stored = get_app_setting(CURSOR_REMOTE)
    if stored is None or not str(stored).strip().lstrip("-").isdigit():
        start, _end = periods.bounds(periods.key_at(datetime.now().timestamp()))
        since = datetime.fromtimestamp(start, tz=timezone.utc).isoformat(timespec="seconds")
        first = fetch_one("SELECT min(id) AS id FROM remote_heard WHERE heard_at >= ?", (since,))
        cursor = int(first["id"]) - 1 if first is not None and first["id"] is not None else 0
    else:
        cursor = int(stored)
    total = 0
    for _ in range(max_batches):
        rows = fetch_all("SELECT id, receiver, channel, heard_at, call, via, wide, device FROM remote_heard "
                         "WHERE id > ? ORDER BY id LIMIT ?", (cursor, BATCH_ROWS))
        if not rows:
            break
        batch = _Batch()
        stamped = [(row, epoch_of(row["heard_at"])) for row in rows]
        observed = _observed(periods.key_at(moment) for _row, moment in stamped if moment is not None)
        observed.add(periods.key_at(time.time()))  # the running period, even before its first own frame
        batch.prefetch({(periods.key_at(moment), normalize_call(row["call"])) for row, moment in stamped
                        if moment is not None and periods.key_at(moment) in observed})
        for row, moment in stamped:
            call = normalize_call(row["call"])
            if moment is None or not call:
                continue
            period = periods.key_at(moment)
            if period not in observed:
                continue  # a late row of a period the journal never listened to (before it started): no such day
            system = "lora" if str(row["channel"] or "").lower() == "lora" else "2m"
            data = batch.row(period, call)
            _bump(data, "dlm2m" if system == "2m" else "dlmlora")
            if system == "lora":
                data["lora"] = 1
            heard = str(row["heard_at"])
            if data.get("_dh") != heard:
                _bump(data, "dlmn")
                data["_dh"] = heard
            via = str(row["via"] or "").strip().upper()
            receiver = normalize_call(row["receiver"])
            if via in ("", "RF"):
                # "RF" means no digipeater signed. The rest of the path still tells about one that did not sign: a
                # used alias (SP3*) or a hop count lower than the station sends (SP3-1 from SR5NWR, 2026-12-28).
                rest = [part.strip() for part in str(row["wide"] or "").split(",") if part.strip()]
                if batch.direct(period, call, any(part.endswith("*") for part in rest), rest):
                    _bump(data, "rdir")
                    batch.link(period, receiver, "rxd", call, direct=True)
            else:
                digis = [normalize_call(part) for part in via.split(",")]
                if system == "2m" and digis and digis[0] in batch.crossband:
                    _bump(data, "x70")  # maybe a 70 cm frame sent on 2 m (2026-12-29)
                for digi in digis:
                    if digi and not ALIAS_RE.match(digi):
                        batch.link(period, digi, "digi", call)
            device = str(row["device"] or "").strip()
            if device and not data.get("dev") and device not in ("—", "-"):
                data["dev"] = device[:60]
                if "lora" in device.lower():
                    data["lora"] = 1
            _quiet(batch, period, system, moment)
        cursor = int(rows[-1]["id"])
        batch.write(CURSOR_REMOTE, cursor)
        total += len(rows)
        if len(rows) < BATCH_ROWS:
            break
        time.sleep(BATCH_PAUSE_S)  # a backlog (after a start) in small bites: the window stays responsive
    return total


# ------------------------------------------------------------------------------------------------ public
def collect(*, max_batches: int = MAX_BATCHES) -> dict[str, int]:
    """Read everything new; safe to call from any thread (one collection at a time)."""
    with _LOCK:
        own = own_call()
        frames = _collect_frames(own, max_batches)
        remote = _collect_remote(max_batches)
    return {"frames": frames, "remote": remote}


def close_period(period: str) -> None:
    """After the period's report: drop the internal positions and times (mobile stations: every position)."""
    with _LOCK:
        rows = fetch_all("SELECT call, mobile, data_json FROM journal_station_period WHERE period_key = ?", (period,))
        parsed = []
        for row in rows:
            try:
                parsed.append((row, json.loads(row["data_json"] or "{}")))
            except ValueError:
                continue
        meta_row = fetch_one("SELECT data_json FROM journal_period_meta WHERE period_key = ?", (period,))
        try:
            meta = json.loads(meta_row["data_json"] or "{}") if meta_row is not None else {}
        except ValueError:
            meta = {}
        if "kmc" not in meta:
            # Kilometres per callsign, kept before the windows (times) go: the month and the records use them.
            meta["kmc"] = callsign_km((str(row["call"]), {**data, "mobile": int(row["mobile"] or 0)})
                                      for row, data in parsed)
        with get_connection() as connection:
            for row, data in parsed:
                changed = False
                for key in INTERNAL_KEYS:
                    if key in data:
                        data.pop(key)
                        changed = True
                if row["mobile"] and ("rlat" in data or "rlon" in data):
                    data.pop("rlat", None)
                    data.pop("rlon", None)
                    changed = True
                if changed:
                    connection.execute("UPDATE journal_station_period SET data_json = ? WHERE period_key = ? AND call = ?",
                                       (json.dumps(data, separators=(",", ":"), sort_keys=True), period, row["call"]))
            for system, value in list((meta.get("sil") or {}).items()):
                meta["sil"][system] = [None, value[1] if isinstance(value, list) and len(value) > 1 else 0]
            connection.execute(
                "INSERT INTO journal_period_meta(period_key, data_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(period_key) DO UPDATE SET data_json = excluded.data_json, updated_at = excluded.updated_at",
                (period, json.dumps(meta, separators=(",", ":"), sort_keys=True), utc_now()))


def prune(keep_station_days: int = 400, keep_link_days: int = 62) -> None:
    today = periods.key_at(datetime.now().timestamp())
    with get_connection() as connection:
        connection.execute("DELETE FROM journal_station_period WHERE period_key < ?",
                           (periods.shift(today, -keep_station_days),))
        connection.execute("DELETE FROM journal_period_meta WHERE period_key < ?",
                           (periods.shift(today, -keep_station_days),))
        connection.execute("DELETE FROM journal_link_period WHERE period_key < ?", (periods.shift(today, -keep_link_days),))
        connection.execute("DELETE FROM journal_phrase_use WHERE period_key < ?", (periods.shift(today, -60),))


def reset_memory() -> None:
    """Tests: forget the frames seen (the dedupe window)."""
    _RECENT.clear()


__all__ = ["collect", "close_period", "prune", "split_path", "battery_from_comment", "telemetry_battery",
           "wx_clock_bad", "epoch_of", "base_call", "normalize_call", "callsign_km", "own_call", "FIXED_SPREAD_KM",
           "hop_counts", "first_hop", "hidden_hop", "learn_path"]
