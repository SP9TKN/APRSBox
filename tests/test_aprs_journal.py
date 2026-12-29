"""Dziennik APRS (2026-11-25): the area, the periods, the collector, the numbers, the writer and the service."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.db import execute, fetch_all, fetch_one, init_db

OWN = "SP9TST"


@contextlib.contextmanager
def journal_db():
    from app.services.aprs_journal import collector

    with tempfile.TemporaryDirectory() as temp_dir:
        saved = {key: os.environ.get(key) for key in ("APRSBOX_DB_PATH", "APRSBOX_LOG_DIR")}
        os.environ["APRSBOX_DB_PATH"] = str(Path(temp_dir) / "aprsbox-test.db")
        os.environ["APRSBOX_LOG_DIR"] = str(Path(temp_dir) / "logs")
        collector.reset_memory()
        try:
            init_db()
            import desktop_support

            desktop_support.seed_station_settings(callsign=OWN)
            yield Path(temp_dir)
        finally:
            collector.reset_memory()
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def pos(lat: float, lon: float) -> str:
    """APRS uncompressed position text: 5016.00N/01901.00E (the symbol table '/' in the middle)."""
    def part(value: float, width: int, hemispheres: str) -> str:
        hemisphere = hemispheres[0] if value >= 0 else hemispheres[1]
        value = abs(value)
        degrees = int(value)
        minutes = (value - degrees) * 60
        return f"{degrees:0{width}d}{minutes:05.2f}{hemisphere}"

    return f"{part(lat, 2, 'NS')}/{part(lon, 3, 'EW')}"


def frame(moment: float, line: str, *, direction: str = "rx", kind: str = "rf", band: str = "2m") -> None:
    created = datetime.fromtimestamp(moment, tz=timezone.utc).replace(microsecond=0).isoformat()
    if kind == "cwop":
        source, source_kind, interface, band = "CWOP · cwop.aprs.net", "aprsis", None, ""
    elif kind == "aprsis":
        source, source_kind, interface, band = "APRS-IS · APRS-IS", "aprsis", 1, ""
    else:
        source, source_kind, interface = ("LORA 70CM", "rf", 2) if band == "70cm" else ("APRS 2M", "rf", 3)
    execute("INSERT INTO traffic_frames(source, source_kind, interface_id, direction, band, format, line, port, command, "
            "length, hex, created_at) VALUES (?, ?, ?, ?, ?, 'TNC2', ?, '0', ?, 10, '', ?)",
            (source, source_kind, interface, direction, band, line, "TX" if direction == "tx" else "RX", created))


def zulu(moment: float) -> str:
    return datetime.fromtimestamp(moment, tz=timezone.utc).strftime("%d%H%M")


def seed_period(key: str) -> float:
    """A day of synthetic traffic inside the period ``key``; returns its start."""
    from app.services.aprs_journal import periods

    start, _end = periods.bounds(key)
    t0 = start + 3600
    # A fixed digipeater in Katowice heard directly on 2 m, and the same frame again from APRS-IS (one transmission).
    digi = f"SP9AAA>APMI03,WIDE2-1:!{pos(50.26, 19.02)}#Digi test Bat:12.6V"
    frame(t0, digi)
    frame(t0 + 5, digi.replace("WIDE2-1:", "WIDE2-1,qAR,SR9IGT:"), kind="aprsis")
    # The station's own beacon on the air and a digipeat of SP9AAA.
    frame(t0 + 60, f"{OWN}>APBOX0,WIDE2-1:={pos(50.3100, 18.9500)}&Test", direction="tx")
    frame(t0 + 70, f"SP9AAA>APMI03,{OWN}*,WIDE2-1:!{pos(50.26, 19.02)}#Digi test Bat:12.6V", direction="tx")
    # A 2 m iGate and a station it gates; a LoRa iGate and a LoRa tracker it gates.
    frame(t0 + 100, f"SR9IGT>APDW16,TCPIP*,qAC,T2POL:!{pos(50.35, 18.93)}&Igate", kind="aprsis")
    frame(t0 + 110, f"SP9AAB>APRS,WIDE2-1,qAR,SR9IGT:!{pos(50.33, 18.91)}-Home", kind="aprsis")
    frame(t0 + 120, f"SP9IGL-10>APLRG1,TCPIP*,qAC,T2POL:!{pos(50.30, 18.65)}L LoRa iGate", kind="aprsis")
    frame(t0 + 130, f"SQ9LOR-7>APLRT1,WIDE1-1,qAR,SP9IGL-10:!{pos(50.28, 18.66)}>LoRa tracker Batt=3.95V", kind="aprsis")
    frame(t0 + 140, f"SQ9LOR-8>APLRT1,WIDE1-1:!{pos(50.28, 18.67)}>LoRa tracker", band="70cm")
    # A car driving east through Silesia, ~1 km a minute.
    for step in range(30):
        frame(t0 + 600 + step * 60, f"SP9MOB-9>APRS,WIDE1-1,WIDE2-1,qAR,SR9IGT:!{pos(50.30, 18.70 + step * 0.014)}>"
                                    f"090/032Mobile", kind="aprsis")
    # A position that jumps 65 km in a minute and stays there.
    frame(t0 + 3000, f"SP9JMP>APRS,qAR,SR9IGT:!{pos(50.29, 18.67)}-Jump", kind="aprsis")
    frame(t0 + 3060, f"SP9JMP>APRS,qAR,SR9IGT:!{pos(50.81, 19.12)}-Jump", kind="aprsis")
    frame(t0 + 3120, f"SP9JMP>APRS,qAR,SR9IGT:!{pos(50.811, 19.121)}-Jump there", kind="aprsis")
    # Two transmitters on one callsign (Katowice and Bielsko in turn).
    for step in range(8):
        place = (50.26, 19.02) if step % 2 == 0 else (49.82, 19.05)
        frame(t0 + 3600 + step * 60, f"SR9DUA>APRS,qAR,SR9IGT:!{pos(*place)}#Dual {step}", kind="aprsis")
    # A broken position far away.
    frame(t0 + 4000, f"SQ9BAD>APRS,qAR,SR9IGT:!{pos(50.26, 19.02)}-Bad", kind="aprsis")
    frame(t0 + 4060, f"SQ9BAD>APRS,qAR,SR9IGT:!{pos(59.98, -111.67)}-Bad", kind="aprsis")
    # A "house" moving slowly (5 km), a long path, one beacon only.
    for step in range(10):
        frame(t0 + 5000 + step * 600, f"SP9HOM>APRS,qAR,SR9IGT:!{pos(50.40, 18.80 + step * 0.007)}-Home {step}", kind="aprsis")
    frame(t0 + 5100, f"SP9LNG-9>APRS,WIDE1-1,WIDE2-2,qAR,SR9IGT:!{pos(50.31, 18.85)}>Long", kind="aprsis")
    frame(t0 + 5200, f"SP9RAR>APRS,qAR,SR9IGT:!{pos(50.32, 18.86)}-Rare", kind="aprsis")
    # A fixed beacon every 2 minutes for 6 hours, a station repeating its status every 45 s.
    for step in range(180):
        frame(t0 + 7200 + step * 120, f"SR9BCN>APMI06,WIDE2-1:!{pos(50.20, 19.10)}#Beacon {step % 7}")
    for step in range(12):
        frame(t0 + 7300 + step * 45, "SR9REP>APMI06,WIDE2-1:>Status the same")
    # Telemetry with its definitions: 105 * 0.1 = 10.5 V.
    frame(t0 + 8000, f"SP9TEL>APRS,qAR,SR9IGT:!{pos(50.27, 18.98)}#Telemetry site", kind="aprsis")
    frame(t0 + 8010, "SP9TEL>APRS,qAR,SR9IGT::SP9TEL   :PARM.Vbat,Temp", kind="aprsis")
    frame(t0 + 8020, "SP9TEL>APRS,qAR,SR9IGT::SP9TEL   :UNIT.V,C", kind="aprsis")
    frame(t0 + 8030, "SP9TEL>APRS,qAR,SR9IGT::SP9TEL   :EQNS.0,0.1,0,0,1,0", kind="aprsis")
    frame(t0 + 8040, "SP9TEL>APRS,qAR,SR9IGT:T#001,105,020,000,000,000,00000000", kind="aprsis")
    # Messages: one real, one acknowledgement; internet traffic put on the air by a gateway.
    frame(t0 + 9000, "SP9AAA>APRS,WIDE2-1::SP9BBB   :Hello{12")
    frame(t0 + 9010, "SP9BBB>APRS,WIDE2-1::SP9AAA   :ack12")
    frame(t0 + 9100, f"SP9GAT>APRS,SP9AAA*:}}SQ5XYZ>APRS,TCPIP,SP9GAT*:!{pos(52.0, 21.0)}-Far")
    frame(t0 + 9150, f"SP9GAT>APRS,WIDE2-1:!{pos(50.25, 18.90)}&Gate", kind="rf")
    # CWOP: one weather station with a good clock, one with a zero clock.
    frame(t0 + 9200, f"FW1234>APRS,TCPXX*,qAX,CWOP-4:@{zulu(t0 + 9200)}z{pos(50.275, 19.03)}_090/005g012t030r000p000P000h80b10150",
          kind="cwop")
    frame(t0 + 9300, f"GW9999>APRS,TCPIP*,qAC,CWOP-4:@000000z{pos(50.276, 19.035)}_090/005g012t030r000p000P000h80b10150",
          kind="cwop")
    # The receive page: DLM in the area (from APRS-IS), and a LoRa station only it heard, directly.
    frame(t0 + 9400, f"SP9XDG>APRS,TCPIP*,qAC,T2POL:!{pos(50.31, 18.83)}#DLM", kind="aprsis")
    heard = datetime.fromtimestamp(t0 + 9500, tz=timezone.utc).replace(microsecond=0).isoformat()
    execute("INSERT INTO remote_heard(receiver, channel, heard_at, call, via, wide, device, created_at) "
            "VALUES ('SP9XDG', 'lora', ?, 'SQ9NOP-1', 'RF', '', 'LoRa Tracker', ?)", (heard, heard))
    # Weather readings of a station in the area.
    frame(t0 + 9600, f"SR9WXT>APRS,qAR,SR9IGT:!{pos(50.36, 19.10)}_WX", kind="aprsis")
    for step in range(30):
        observed = datetime.fromtimestamp(t0 + step * 600, tz=timezone.utc).replace(microsecond=0).isoformat()
        execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                "humidity_percent, wind_gust_ms, rain_24h_mm) VALUES ('SR9WXT', ?, ?, 'aprsis', ?, 80, ?, ?)",
                (observed, observed[:16], -3.0 + step * 0.3, 4.0 + step * 0.3, 0.2 * step))
    return start


def _collect():
    from app.services.aprs_journal import collector

    return collector.collect()


# ------------------------------------------------------------------------------------------------ pure helpers
def test_silesia_outline_and_positions() -> None:
    from app.services.aprs_journal.area import in_silesia, valid_position

    inside = [(50.26, 19.02), (50.29, 18.67), (49.82, 19.05), (50.81, 19.12), (49.69, 19.19), (50.09, 18.22),
              (50.29, 19.10), (50.20, 19.27), (49.75, 18.63)]
    outside = [(50.06, 19.94), (50.67, 17.93), (49.83, 18.28), (50.04, 19.22), (50.28, 19.56), (49.745, 18.615), (52.23, 21.0)]
    assert all(in_silesia(lat, lon) for lat, lon in inside)
    assert not any(in_silesia(lat, lon) for lat, lon in outside)
    assert valid_position(50.0, 19.0) and not valid_position(0.0, 0.0) and not valid_position(95.0, 10.0)


def test_paths_batteries_telemetry_and_clocks() -> None:
    from app.services.aprs_journal.collector import (battery_from_comment, split_path, telemetry_battery,
                                                     wx_clock_bad)

    gated = split_path("SR9KFZ*,WIDE2-1,qAR,SR9WXP-10")
    assert gated["used"] == ["SR9KFZ"] and gated["igate"] == "SR9WXP-10" and gated["hops"] == 2 and not gated["direct"]
    direct = split_path("WIDE1-1,WIDE2-2,qAO,SP9XDG")
    assert direct["direct"] and direct["hops"] == 3 and direct["igate"] == "SP9XDG"
    assert split_path("TCPIP*,qAC,T2POLAND")["internet"] and split_path("SR9KFZ*,OK0XBD-1*")["used"] == ["SR9KFZ", "OK0XBD-1"]
    assert split_path("WIDE1*,WIDE2-1")["used"] == [] and not split_path("WIDE1*,WIDE2-1")["direct"]
    # "-0" is no SSID: a gateway re-sending what it hears as CALL-0 must not make a second station.
    zero = split_path("SR9KFZ-0*,SP9XDG*,WIDE2-1,qAR,SP9JZ-0")
    assert zero["used"] == ["SR9KFZ", "SP9XDG"] and zero["igate"] == "SP9JZ"
    from app.services.aprs_journal.collector import normalize_call

    assert [normalize_call(c) for c in ("sp9tkn-0", "SP9TKN-10", "SR9KFZ-0*", "SP9TKN")] == \
        ["SP9TKN", "SP9TKN-10", "SR9KFZ", "SP9TKN"]
    assert battery_from_comment("WX de SP9TKN Bat:4.07V") == 4.07
    assert battery_from_comment("Solar bat=12.7V") == 12.7 and battery_from_comment("Batt=3,89V Ext=0.00V") == 3.89
    assert battery_from_comment("144.800 MHz") is None and battery_from_comment("Bat: 99V") is None
    defs = {"parm": ["Vbat", "Temp"], "unit": ["V", "C"], "eqns": ["0", "0.1", "0", "0", "1", "0"]}
    assert telemetry_battery(defs, [126.0, 20.0, 0, 0, 0]) == 12.6
    assert telemetry_battery({"parm": ["Temp"], "unit": ["C"]}, [21.0]) is None
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc).timestamp()
    assert wx_clock_bad("@000000z5016.00N/01901.00E_", now)
    assert wx_clock_bad("@251300z5016.00N/01901.00E_", now)  # local time sent as zulu: an hour ahead
    assert not wx_clock_bad("@251158z5016.00N/01901.00E_", now)


def test_periods_run_from_19_to_19() -> None:
    from app.services.aprs_journal import periods

    start, end = periods.bounds("2026-11-25")
    assert datetime.fromtimestamp(start).strftime("%d %H:%M") == "24 19:00"
    assert datetime.fromtimestamp(end).strftime("%d %H:%M") == "25 19:00"
    assert periods.key_at(end - 1) == "2026-11-25" and periods.key_at(end) == "2026-11-26"
    assert periods.last_closed_key(end + 5) == "2026-11-25" and periods.last_closed_key(end - 5) == "2026-11-24"
    assert periods.is_month_end("2026-11-30") and not periods.is_month_end("2026-11-29")
    assert periods.label("2026-11-25") == "24.11 19:00 – 25.11 19:00" and periods.month_label("2026-11") == "listopad 2026"
    winter, summer = datetime(2026, 1, 15).astimezone().utcoffset(), datetime(2026, 7, 15).astimezone().utcoffset()
    if winter is not None and summer is not None and winter.total_seconds() == 3600 and summer.total_seconds() == 7200:
        assert periods.hours("2026-10-25") == 25.0 and periods.hours("2027-03-28") == 23.0  # Polish clock changes


def test_periods_run_from_21_to_21_after_the_switch() -> None:
    """The user, 2026-11-26: the report at 21:00, when the evening traffic has calmed down. The first 21:00 period
    starts where the last 19:00 one ended (25.11 19:00 - 26.11 21:00, 26 hours, once)."""
    from app.services.aprs_journal import periods

    def at(key: str) -> tuple[str, str]:
        start, end = periods.bounds(key)
        return datetime.fromtimestamp(start).strftime("%d %H:%M"), datetime.fromtimestamp(end).strftime("%d %H:%M")

    assert at("2026-11-26") == ("25 19:00", "26 21:00") and periods.hours("2026-11-26") == 26.0
    assert at("2026-11-27") == ("26 21:00", "27 21:00") and periods.hours("2026-11-27") == 24.0
    assert periods.label("2026-11-26") == "25.11 19:00 – 26.11 21:00"
    assert periods.label("2026-11-27") == "26.11 21:00 – 27.11 21:00"
    _start, end = periods.bounds("2026-11-26")
    assert periods.key_at(end - 1) == "2026-11-26" and periods.key_at(end) == "2026-11-27"
    assert periods.key_at(datetime(2026, 11, 25, 20, 0).timestamp()) == "2026-11-26"  # after 19:00, before 21:00
    assert periods.last_closed_key(end + 5) == "2026-11-26" and periods.last_closed_key(end - 5) == "2026-11-25"
    assert periods.REPORT_HOUR == 21 and periods.end_hour("2026-11-25") == 19 and periods.end_hour("2026-12-01") == 21
    # The report of the switch says why its day is 26 hours long - no clock change that day.
    from app.services.aprs_journal import writer

    report = writer.compose_daily({"period": "2026-11-26", "hours": 26.0, "totals": {}}, writer.Picker("switch"))
    assert report["subtitle"] == "Doba 25.11 19:00 – 26.11 21:00 (26 h – raport przesunięty na 21:00)"


def test_polish_numbers_and_privacy() -> None:
    from app.services.aprs_journal import writer

    forms = [writer.count(n, "ramka") for n in (1, 2, 5, 12, 22, 1842, 1140, 18420)]
    assert forms == ["1 ramka", "2 ramki", "5 ramek", "12 ramek", "22 ramki", "1842 ramki", "1140 ramek", "18 420 ramek"]
    assert writer.count(3, "igate") == "3 iGate'y" and writer.count(1, "stacja") == "1 stacja"
    assert writer.temperature(-7.44) == "−7,4°C" and writer.volts(11.6) == "11,6 V" and writer.volts(3.89) == "3,89 V"
    assert writer.percent_change(106, 100) == "+6%" and writer.percent_change(88, 100) == "−12%"
    for text in ("Widziany o 14:30 pod mostem", "Pozycja 50.3100 18.9500", "Lokator JO90NH", "o godzinie 7",
                 "Stoi na 5016.00N/01901.00E", "50°17' N"):
        assert writer.privacy_problem(text), text
    for text in ("Najzimniej: SR9WXP, −7,4°C", "2 m – LoRa 21 : 15", "Do jutra o 21:00!", "SP9TKN: 11,6 V",
                 "Do usłyszenia na 144,800 i LoRa", "3,89 V"):
        assert writer.privacy_problem(text) is None, text


def test_phrase_bank_formats_is_neutral_and_has_regionalisms() -> None:
    from app.services.aprs_journal import writer
    from app.services.aprs_journal.phrases import BANNED_STEMS, PHRASES, PLACEHOLDERS

    regional = 0
    for slot, templates in PHRASES.items():
        names = PLACEHOLDERS.get(slot, ())
        assert len(set(templates)) == len(templates), slot
        for template in templates:
            regional += template.startswith("~")
            text = template.lstrip("~").format(**{name: "X" for name in names})
            assert "{" not in text and "}" not in text, (slot, template)
            assert not any(stem in text.lower() for stem in BANNED_STEMS), (slot, template)
            assert writer.privacy_problem(text) is None, (slot, template)
    assert regional >= 25
    assert writer.validate_user_line("close", "Do jutra!") and writer.validate_user_line("talker", "Gaduła: {call}")
    assert not writer.validate_user_line("talker", "Gaduła: {where}") and not writer.validate_user_line("nope", "x")


def test_picker_takes_fresh_phrases_first() -> None:
    from app.services.aprs_journal import writer
    from app.services.aprs_journal.phrases import PHRASES

    templates = PHRASES["close"]
    keep = templates[3]
    recent = {writer.phrase_id("close", t) for t in templates if t != keep}
    picker = writer.Picker("seed", recent, regional_budget=5)
    assert picker.pick("close") == keep.lstrip("~")
    first = writer.Picker("2026-11-25").pick("open")
    assert first == writer.Picker("2026-11-25").pick("open")  # the same day gives the same report
    for seed in range(40):  # one Silesian word once per report
        picker = writer.Picker(f"seed-{seed}")
        picker.regional_words.add("pierońsk")
        assert "pierońsko" not in picker.pick("c_cold")


# ------------------------------------------------------------------------------------------------ collector + stats
def test_collector_counts_the_network_into_the_period(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import collector, periods, stats

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        seed_period(key)
        assert _collect()["frames"] > 250
        rows = {str(r["call"]): (int(r["frames"]), json.loads(r["data_json"]), int(r["in_area"]), int(r["mobile"]))
                for r in fetch_all("SELECT call, frames, data_json, in_area, mobile FROM journal_station_period "
                                   "WHERE period_key = ?", (key,))}
        frames, data, in_area, _mobile = rows["SP9AAA"]
        # The beacon heard on RF and again from APRS-IS is one transmission; the message is the second one.
        assert frames == 2 and in_area and data["rf2m"] >= 1 and data["odir"] >= 1
        assert data["bmin"] == 12.6 and data["msg"] == 1
        assert rows[OWN][0] == 1 and rows[OWN][1]["rf2m"] == 1
        assert fetch_one("SELECT seen FROM journal_link_period WHERE hearer = ? AND kind = 'digi' AND call = 'SP9AAA'",
                         (OWN,))["seen"] >= 1
        _n, mobile, _area, is_mobile = rows["SP9MOB-9"]
        assert is_mobile and 25 <= mobile["km"] <= 32 and not mobile.get("tele")
        assert rows["SP9JMP"][1]["tele"] == 1 and 60 <= rows["SP9JMP"][1]["jump"] <= 70
        assert rows["SR9DUA"][1]["dual"] >= 3 and rows["SR9DUA"][1]["xsame"] >= 2 and not rows["SR9DUA"][1].get("tele")
        assert rows["SQ9BAD"][1]["bad"] == 1 and not rows["SQ9BAD"][1].get("tele")
        assert rows["SP9LNG-9"][1]["hops"] == 3
        assert rows["SR9REP"][1]["rep"] >= 10
        assert rows["SP9TEL"][1]["bmin"] == 10.5 and rows["SP9TEL"][1]["bsrc"] == "t"
        assert rows["SP9GAT"][1]["tp"] == 1 and "SQ5XYZ" not in rows
        assert rows["FW1234"][1]["cwop"] == 1 and not rows["FW1234"][1].get("wxclk")
        assert rows["GW9999"][1]["wxclk"] == 1
        assert rows["SQ9NOP-1"][1]["dlmlora"] == 1 and rows["SQ9NOP-1"][1]["lora"] == 1
        assert rows["SQ9LOR-8"][1]["rflora"] == 1
        # Run again: nothing is counted twice (the cursors).
        assert _collect() == {"frames": 0, "remote": 0}

        period = stats.Period(key)
        assert "SQ9NOP-1" in period.area  # no position, but heard directly by a receiver in the area
        assert "lora" in period.systems["SQ9LOR-7"] and "2m" in period.systems["SP9AAB"]
        assert "SQ5XYZ" not in period.area and "FW1234" not in period.stations()  # CWOP: weather only
        data = stats.daily(key)
        totals = data["totals"]
        assert totals["2m"]["stations"] >= 5 and totals["lora"]["stations"] >= 3 and totals["wx"] >= 2
        talk = data["talk"]
        assert {item["call"] for item in talk["too_much"]} >= {"SR9BCN", "SR9REP"}
        assert talk["rare"]["count"] >= 5 and len(talk["rare"]["calls"]) <= 6  # SP9RAR and others with 1-2 frames
        assert 1 <= period.row("SP9RAR")["n"] <= 2
        assert data["km"]["top"][0]["call"] == "SP9MOB"  # kilometres per callsign (its longest SSID route)
        anomalies = data["anomalies"]
        assert anomalies["teleports"][0]["call"] == "SP9JMP" and anomalies["dual"] == ["SR9DUA"]
        # One broken position is a transmission error - named from 3 on (2026-11-26); the row still counts it.
        assert "SQ9BAD" not in anomalies["bad_positions"] and "SP9HOM" in anomalies["fixed_moving"]
        assert "GW9999" in anomalies["clocks"] and anomalies["is_to_rf"][0]["call"] == "SP9GAT"
        assert any(item["call"] == "SP9LNG-9" for item in anomalies["long_paths"])
        cold = data["weather"]["cold"]
        assert (cold["call"], cold["t"]) == ("SR9WXT", -3.0) and cold["at"]  # with the time of the reading
        assert data["weather"]["gust"]["call"] == "SR9WXT" and data["weather"]["gust"]["at"]
        assert data["messages"]["count"] == 1 and data["people"]["history_days"] == 0
        assert data["ears"]["igate"][0]["call"] == "SR9IGT"
        text = json.dumps(data, ensure_ascii=False)
        assert "rlat" not in text and "_lat" not in text  # numbers and callsigns only


def test_daily_report_is_bullets_private_and_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import periods, service, writer

    with journal_db() as root:
        key = periods.last_closed_key(datetime.now().timestamp())
        seed_period(key)
        _collect()
        result = service.generate_daily(key)
        lines = result["text"].splitlines()
        assert lines[0] == "Dziennik APRS · Śląsk" and lines[1].startswith("Doba ")
        bullets = [line for line in lines if line.startswith("- ")]
        assert len(bullets) >= 15
        prose = [line for line in lines[3:] if line and not line.startswith("- ")]
        assert all(len(line) < 80 for line in prose)  # headings and the closing line only, no long text
        for line in bullets:
            assert writer.privacy_problem(line) is None, line
            assert not writer.banned(line), line
        body = "\n".join(lines[2:]).replace("19:00", "").replace("21:00", "")
        # The only clock times: right after a temperature or a gust (the user, 2026-11-25).
        assert re.search(r"(?:°C|km/h\)) o \d{1,2}:\d{2}\b", body)
        assert not re.search(r"\b\d{1,2}:\d{2}\b", writer.WEATHER_TIME_RE.sub(r"\1", body))
        stored = service.report("daily", key)
        assert stored is not None and stored["report"]["sections"] and "<ul" in stored["html"]
        folder = root / "dziennik"
        assert (folder / f"dzien-{key}.json").exists() and (folder / f"dzien-{key}.html").exists()
        assert (folder / "frazy-wlasne.txt").read_text(encoding="utf-8").startswith("#")
        # The period closed: positions and times of the stations are gone; mobile ones keep no position at all.
        row = fetch_one("SELECT data_json FROM journal_station_period WHERE period_key = ? AND call = 'SP9MOB-9'", (key,))
        data = json.loads(row["data_json"])
        assert not any(name.startswith("_") for name in data) and "rlat" not in data and data["km"] > 20
        fixed = json.loads(fetch_one("SELECT data_json FROM journal_station_period WHERE period_key = ? AND call = 'SP9AAA'",
                                     (key,))["data_json"])
        assert "rlat" in fixed and "_lat" not in fixed
        assert fetch_all("SELECT phrase_id FROM journal_phrase_use WHERE period_key = ?", (key,))


def test_due_reports_and_the_monthly_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import periods, service

    with journal_db() as root:
        key = periods.last_closed_key(datetime.now().timestamp())
        seed_period(key)
        _collect()
        _start, end = periods.bounds(key)
        assert service.due(end + 10) == []  # the last frames before 19:00 get their minute
        jobs = service.due(end + 120)
        assert ("daily", key) in jobs
        done = service.run_due(end + 120)
        assert f"daily:{key}" in done and service.due(end + 120) == []
        month = periods.month_of(key)
        result = service.generate_monthly(month)
        assert result["stats"]["days"] == 1 and result["stats"]["totals"]["stations"] >= 10
        assert result["text"].startswith("Dziennik APRS · Śląsk · podsumowanie miesiąca")
        assert (root / "dziennik" / f"miesiac-{month}.html").exists()
        assert any(line.startswith("- ") for line in result["text"].splitlines())


def test_ssid_zero_late_remote_rows_and_km_per_callsign(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import collector, periods, service, stats

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        # A digipeater heard on the air and the same frame again as SR9ZER-0 from a gateway (one station, one frame),
        # a station only that gateway passes on, and a digipeat through "SR9ZER-0".
        frame(t0, f"SR9ZER>APMI06,WIDE2-1:!{pos(50.21, 19.05)}#Digi zero")
        frame(t0 + 5, f"SR9ZER-0>APMI06,WIDE2-1,qAS,SP9JZ-10:!{pos(50.21, 19.05)}#Digi zero", kind="aprsis")
        frame(t0 + 10, f"SQ9ONE-0>APRS,WIDE2-1,qAS,SP9JZ-10:!{pos(50.23, 19.01)}-Home", kind="aprsis")
        frame(t0 + 20, f"SP9XYZ>APRS,SR9ZER-0*,WIDE2-1:!{pos(50.22, 19.06)}-Home")
        # One car, two trackers side by side: SQ9TWO-8 (~11 km) and SQ9TWO-14 (~9 km); another car, SP9CAR-9 (~5 km).
        for step in range(12):
            frame(t0 + 600 + step * 60, f"SQ9TWO-8>APRS,WIDE1-1,qAR,SR9IGT:!{pos(50.30, 18.70 + step * 0.014)}>090/032Car",
                  kind="aprsis")
        for step in range(10):
            frame(t0 + 610 + step * 60, f"SQ9TWO-14>APLRT1,WIDE1-1,qAR,SR9IGT:!{pos(50.302, 18.70 + step * 0.014)}>"
                                        f"090/032Car", kind="aprsis")
        for step in range(6):
            frame(t0 + 900 + step * 60, f"SP9CAR-9>APRS,WIDE1-1,qAR,SR9IGT:!{pos(50.25, 18.95 + step * 0.014)}>090/030Car",
                  kind="aprsis")
        # One callsign one after another: SQ9SEQ-6 first (~5 km), SQ9SEQ-8 an hour later (~5 km) - that adds up.
        for step in range(6):
            frame(t0 + 2000 + step * 60, f"SQ9SEQ-6>APRS,WIDE1-1,qAR,SR9IGT:!{pos(50.20, 18.80 + step * 0.014)}>090/030Car",
                  kind="aprsis")
        for step in range(6):
            frame(t0 + 6000 + step * 60, f"SQ9SEQ-8>APRS,WIDE1-1,qAR,SR9IGT:!{pos(50.35, 18.80 + step * 0.014)}>090/030Car",
                  kind="aprsis")
        # A late row of the receive page from two days before, when the journal did not listen yet: no such day.
        early = periods.shift(key, -2)
        heard = datetime.fromtimestamp(periods.bounds(early)[0] + 7200, tz=timezone.utc).replace(microsecond=0).isoformat()
        execute("INSERT INTO remote_heard(receiver, channel, heard_at, call, via, wide, device, created_at) "
                "VALUES ('SP9XDG', 'wx', ?, 'SP9LATE-9', 'RF', '', '', ?)", (heard, heard))
        _collect()
        rows = {str(r["call"]): int(r["frames"]) for r in fetch_all(
            "SELECT call, frames FROM journal_station_period WHERE period_key = ?", (key,))}
        assert rows["SR9ZER"] == 1 and "SR9ZER-0" not in rows
        assert rows["SQ9ONE"] == 1 and "SQ9ONE-0" not in rows
        assert fetch_one("SELECT seen FROM journal_link_period WHERE period_key = ? AND hearer = 'SR9ZER' AND kind = 'digi' "
                         "AND call = 'SP9XYZ'", (key,)) is not None
        assert fetch_one("SELECT COUNT(*) AS n FROM journal_station_period WHERE period_key = ?", (early,))["n"] == 0
        assert fetch_one("SELECT COUNT(*) AS n FROM journal_period_meta WHERE period_key = ?", (early,))["n"] == 0
        # Kilometres per callsign: SSIDs at the same time count once (one car, two trackers), one after another add up.
        km = stats.daily(key)["km"]
        top = {item["call"]: item["km"] for item in km["top"]}
        assert set(top) == {"SQ9TWO", "SQ9SEQ", "SP9CAR"} and 10 <= top["SQ9TWO"] <= 12 and 4 <= top["SP9CAR"] <= 6
        assert 9 <= top["SQ9SEQ"] <= 11
        assert km["stations"] == 3 and abs(km["total"] - sum(top.values())) <= 1
        assert {item["call"] for item in stats.monthly(periods.month_of(key))["km"]["top"]} == set(top)
        # Partly at the same time: the shared window once, the rest adds up; kilometres without windows: the longest.
        assert collector.callsign_km([
            ("SQ9PAR-6", {"mobile": 1, "km": 6.0, "_kmb": {"1": 2.0, "2": 2.0, "3": 2.0}}),
            ("SQ9PAR-8", {"mobile": 1, "km": 6.0, "_kmb": {"3": 3.0, "4": 3.0}}),
            ("SQ9OLD-6", {"mobile": 1, "km": 4.0}), ("SQ9OLD-8", {"mobile": 1, "km": 7.0}),
            ("SQ9FIX", {"mobile": 0, "km": 3.0})]) == {"SQ9PAR": 10.0, "SQ9OLD": 7.0}
        # Closing the period keeps the kilometres per callsign and drops the time windows.
        collector.close_period(key)
        assert stats.daily(key)["km"]["top"] == km["top"]
        assert not any("_kmb" in json.loads(r["data_json"]) for r in fetch_all(
            "SELECT data_json FROM journal_station_period WHERE period_key = ?", (key,)))
        # A period with late rows of the remote page only (no frame of its own) is no day: no report, no history.
        execute("INSERT INTO journal_station_period(period_key, call, frames, in_area, fixed, mobile, data_json, updated_at) "
                "VALUES (?, 'SP9LATE-9', 0, 0, 0, 0, '{\"dlm2m\":1}', '')", (early,))
        _s, early_end = periods.bounds(early)
        assert service.due(early_end + 120) == [] and stats.history_days(key) == 0 and not stats.observed(early)
        # A "yesterday" heard 0% of the time is no yardstick; one heard in full is.
        yesterday = periods.shift(key, -1)
        for share, expected in ((0.0, False), (0.95, True)):
            execute("DELETE FROM journal_reports WHERE kind = 'daily' AND period_key = ?", (yesterday,))
            execute("INSERT INTO journal_reports(kind, period_key, created_at, stats_json, text, html) "
                    "VALUES ('daily', ?, '', ?, '', '')",
                    (yesterday, json.dumps({"totals": {"stations": 3, "frames": 10}, "coverage": {"share": share}})))
            assert ("yesterday" in stats._compare(key)) is expected


def test_corrupted_frame_is_no_teleport(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import periods, service, stats

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        # A fixed digipeater every 5 minutes; one copy via SR9BAD has the longitude one degree off (~71 km) and the
        # next beacon is back home (2026-11-25: SP9XDG via SR9WXP): a corrupted frame - no teleport, still fixed.
        for step in range(8):
            igate, lon = ("SR9BAD", 20.00) if step == 3 else ("SR9IGT", 19.00)
            frame(t0 + step * 300, f"SP9GLT>APMI06,WIDE2-1,qAR,{igate}:!{pos(50.30, lon)}#Digi {step}", kind="aprsis")
        # Three corrupted copies to scattered places: still corrupted frames, not a second transmitter.
        for step in range(9):
            shift = {2: 0.9, 5: -0.8, 7: 0.6}.get(step, 0.0)
            igate = "SR9BAD" if shift else "SR9IGT"
            frame(t0 + 4000 + step * 300, f"SP9GLS>APMI06,WIDE2-1,qAR,{igate}:!{pos(50.25, 19.00 + shift)}#Digi {step}",
                  kind="aprsis")
        _collect()
        rows = {str(r["call"]): (json.loads(r["data_json"]), int(r["fixed"]), int(r["mobile"])) for r in fetch_all(
            "SELECT call, data_json, fixed, mobile FROM journal_station_period WHERE period_key = ?", (key,))}
        data, fixed, mobile = rows["SP9GLT"]
        assert not data.get("tele") and data["dual"] == 1 and data["gvia"] == {"SR9BAD": 1} and data["pos"] == 7
        assert fixed == 1 and mobile == 0 and float(data.get("spread") or 0.0) < 1.0 and abs(data["rlon"] - 19.0) < 0.01
        assert rows["SP9GLS"][0]["dual"] == 3 and not rows["SP9GLS"][0].get("xsame") and rows["SP9GLS"][1] == 1
        anomalies = stats.daily(key)["anomalies"]
        assert anomalies["teleports"] == [] and anomalies["dual"] == [] and anomalies["fixed_moving"] == []
        assert anomalies["corrupted"] == [{"via": "SR9BAD", "frames": 4, "calls": ["SP9GLS", "SP9GLT"]}]
        text = service.generate_daily(key)["text"]
        assert "SP9GLS, SP9GLT (przez SR9BAD)" in text and "Teleport" not in text


def test_topic_indoor_thermometer_and_battery_trend(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import periods, stats, writer
    from app.services.aprs_journal.phrases import PHRASES

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        # Five weather stations around Katowice: four outdoors (around 0 °C, the day moves 5 degrees), one in a room.
        places = {"SQ9WXA": (50.26, 19.02), "SQ9WXB": (50.30, 18.95), "SQ9WXC": (50.22, 19.10), "SQ9WXD": (50.33, 19.05),
                  "SQ9IND": (50.27, 19.00)}
        for call, place in places.items():
            frame(t0, f"{call}>APRS,qAR,SR9IGT:!{pos(*place)}_WX", kind="aprsis")
        for step in range(20):
            observed = datetime.fromtimestamp(t0 + step * 3600, tz=timezone.utc).replace(microsecond=0).isoformat()
            outside = -2.0 + 0.5 * (step if step < 10 else 20 - step)
            for call in places:
                temperature = 22.0 + 0.2 * (step % 3) if call == "SQ9IND" else outside + (0.5 if call == "SQ9WXB" else 0.0)
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                        "humidity_percent, wind_gust_ms, rain_24h_mm) VALUES (?, ?, ?, 'aprsis', ?, ?, 2.0, 0)",
                        (call, observed, observed[:16], temperature, 40.0 if call == "SQ9IND" else 90.0))
        # A solar digipeater whose daily minimum falls 0.1 V a day for a week (frost around it today).
        frame(t0 + 100, f"SR9SOL>APMI06,WIDE2-1:!{pos(50.28, 19.03)}#Digi Bat:12.0V")
        frame(t0 + 200, f"SP9USR>APRS,SR9SOL*,WIDE2-1:!{pos(50.29, 19.04)}-Home")
        for days in range(1, 7):
            volts = round(12.0 + 0.1 * days, 2)
            execute("INSERT INTO journal_station_period(period_key, call, frames, in_area, fixed, mobile, data_json, "
                    "updated_at) VALUES (?, 'SR9SOL', 10, 1, 1, 0, ?, '')",
                    (periods.shift(key, -days), json.dumps({"bmin": volts, "bmax": volts + 0.4})))
        _collect()
        data = stats.daily(key)
        indoor = data["weather"]["indoor"]
        assert [item["call"] for item in indoor] == ["SQ9IND"] and 18 <= indoor[0]["diff"] <= 25
        assert indoor[0]["rh"] == 40 and indoor[0]["rh_around"] == 90
        assert data["weather"]["hot"]["call"] == "SQ9WXB" and data["weather"]["cold"]["call"] != "SQ9IND"
        assert data["battery"]["trend"] == [{"call": "SR9SOL", "role": "digi", "first": 12.6, "last": 12.0, "days": 7,
                                             "eta": 2, "limit": 11.8, "frost": True}]
        report = writer.compose_daily(data, writer.Picker("topic"))
        title, lines = report["sections"][0]
        assert title in PHRASES["t_lead"] and len(lines) == 1 and "SR9SOL (digi)" in lines[0]
        assert report["lead_kind"] == "battery"
        text = "\n".join(line for _title, section in report["sections"] for line in section)
        assert "zejdzie poniżej 11,8 V (mróz, odczyt może być zaniżony)" in text
        assert "SQ9IND (o " in text and "°C cieplej niż sąsiedzi, wilgotność 40% przy 90%)" in text
        # The other topics: a big change, LoRa ahead of 2 m, a calm day.
        up = writer._lead({"totals": {"stations": 130, "frames": 1000},
                           "compare": {"yesterday": {"stations": 100, "frames": 990}}}, writer.Picker("up"))[0][0]
        assert "130 stacji" in up and "+30%" in up and "względem wczoraj" in up
        ahead = writer._lead({"totals": {"lora": {"stations": 41}, "2m": {"stations": 38}},
                              "compare": {"yesterday": {"lora": {"stations": 36}, "2m": {"stations": 51}}}},
                             writer.Picker("ahead"))[0][0]
        assert "41 : 38" in ahead
        assert writer._lead({}, writer.Picker("calm"))[0][0] in {t.lstrip("~") for t in PHRASES["lead_calm"]}


def test_temperatures_and_gust_with_the_hour_of_the_reading() -> None:
    """The user, 2026-11-25: temperatures and the strongest gust with the time of the reading ("o 6:55") - the one
    exception to "no clock times"; any other time still drops the line."""
    from app.services.aprs_journal import periods, stats, writer

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        frame(t0, f"SQ9WXA>APRS,qAR,SR9IGT:!{pos(50.26, 19.02)}_WX", kind="aprsis")
        # (hours after t0, temperature, gust): the lowest and the strongest come twice - the first reading counts.
        for hours, temperature, gust_ms in ((0, 1.0, 3.0), (2, -3.5, 4.0), (3, -3.5, 9.5), (5, 6.0, 9.5), (6, 6.0, 2.0)):
            observed = datetime.fromtimestamp(t0 + hours * 3600 + 300, tz=timezone.utc).replace(microsecond=0).isoformat()
            execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                    "humidity_percent, wind_gust_ms, rain_24h_mm) VALUES ('SQ9WXA', ?, ?, 'aprsis', ?, 80.0, ?, 0)",
                    (observed, observed[:16], temperature, gust_ms))
        _collect()

        def clock(hours: int) -> str:
            moment = datetime.fromtimestamp(t0 + hours * 3600 + 300).astimezone()
            return f"o {moment.hour}:{moment.minute:02d}"

        data = stats.daily(key)
        weather = data["weather"]
        assert weather["cold"]["t"] == -3.5 and writer.timed("x", weather["cold"]["at"]) == f"x {clock(2)}"
        assert weather["hot"]["t"] == 6.0 and writer.timed("x", weather["hot"]["at"]) == f"x {clock(5)}"
        assert weather["gust"]["ms"] == 9.5 and writer.timed("x", weather["gust"]["at"]) == f"x {clock(3)}"
        report = writer.compose_daily(data, writer.Picker("hours"))
        text = "\n".join(line for _title, section in report["sections"] for line in section)
        assert f"−3,5°C {clock(2)}" in text and f"6,0°C {clock(5)}" in text and f"(34 km/h) {clock(3)}" in text
        record = {"what": "cold", "value": -3.5, "previous": -2.0, "at": weather["cold"]["at"]}
        assert writer._record_values(record) == (f"−3,5°C {clock(2)}", "−2,0°C")
    # Only right after a temperature, a gust or the monthly day label; any other clock time still drops the line.
    assert writer.privacy_problem("Najzimniej: SQ9WXA, −3,5°C o 6:55") is None
    assert writer.privacy_problem("Najsilniejszy poryw: SQ9WXA, 9,5 m/s (34 km/h) o 15:20") is None
    assert writer.privacy_problem("Najzimniej: SQ9WXA, −8,2°C (24 listopada 2026 o 23:40)") is None
    assert writer.privacy_problem("SP9ABC w Gliwicach o 14:20") == "time"
    assert writer.privacy_problem("Rano o 6:55 było −3,5°C") == "time"
    late = datetime(2026, 11, 24, 23, 40).astimezone()  # a reading after 19:00 belongs to the next period
    assert writer.reading_day(late.astimezone(timezone.utc).isoformat(), "2026-11-25") == "24 listopada 2026 o 23:40"
    assert writer.reading_day(None, "2026-11-25") == "25 listopada 2026"


def test_battery_series_stuck_solar_and_own_station() -> None:
    """The user's electrician friend (2026-11-25): the kind of battery comes from the nominal series - 3 V is a 3,7 V
    cell, 7 V a 7,4 V pack, 11 V a 12-14 V battery. The user's own solar station SP9ABC-2 is always in the report."""
    from app.services.aprs_journal import periods, stats, writer

    assert [stats.battery_series(v) for v in (3.0, 4.4, 4.9, 7.1, 11.0, 14.4, 24.5, 1.2, 17.0)] == \
        ["liion", "liion", "usb", "2s", "12v", "12v", "24v", None, None]
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        places = iter([(50.20 + 0.01 * index, 19.00 + 0.01 * index) for index in range(10)])

        def station(call: str, readings: list[float], comment: str = "", hours: float = 1.0) -> None:
            place = next(places)
            for index, value in enumerate(readings):
                frame(t0 + index * hours * 3600, f"{call}>APRS,WIDE1-1:!{pos(*place)}#{comment} Bat:{value:.2f}V")

        station("SQ9LIO", [3.9, 3.4])                  # a 3,7 V cell at 3,4 V: low
        station("SR9DUZ", [12.4, 11.6])                # a 12 V battery at 11,6 V: low, and more discharged
        station("SQ9PAK", [7.6, 7.3])                  # a 7,4 V pack: fine
        station("SQ9USB", [5.1, 4.9])                  # USB power: never judged
        station("SR9SOL", [12.5, 14.2], "Solar")       # solar charging by day: no swing line
        station("SR9NET", [12.6, 13.6])                # a swing at a station that is not solar: a swing line
        station("SR9STK", [10.0] * 7, hours=2.0)       # the same 10,0 V for 12 hours: stuck, not "low"
        station("SP9ABC-2", [3.78, 3.81], "Solar LoRa Digi")
        from app.services.aprs_journal import optout

        assert optout.load_watched() == () and optout.watched_path().exists()  # created empty on the first read
        optout.watched_path().write_text(optout.WATCHED_HEADER + "sp9abc-2   # the solar digi\nSP9ABC-2\n",
                                         encoding="utf-8")
        assert optout.load_watched() == ("SP9ABC-2",)
        _collect()
        data = stats.daily(key)
        battery = data["battery"]
        assert [item["call"] for item in battery["low"]] == ["SR9DUZ", "SQ9LIO"]  # most discharged for its kind
        assert [item["call"] for item in battery["stuck"]] == ["SR9STK"]
        assert [item["call"] for item in battery["drops"]] == ["SR9NET", "SR9DUZ"]  # not SR9SOL: solar charging
        assert battery["count"] == 7  # SQ9USB is no battery
        assert battery["watched"] == [{"call": "SP9ABC-2", "vmin": 3.78, "vmax": 3.81, "kind": "liion", "state": "ok"}]
        lines = writer._power(data, writer.Picker("power"))
        assert lines[0] == "SP9ABC-2: 3,78–3,81 V (ogniwo 3,7 V, solar – w normie)"  # the layout of the others
        text = "\n".join(lines)
        assert "(akumulator 12 V – niski)" in text and "(ogniwo 3,7 V – niski)" in text
        assert text.index("SR9DUZ") < text.index("SQ9LIO")
        assert "SR9STK: cały czas 10,0 V (akumulator 12 V) – stały odczyt, czujnik?" in text
        assert "SR9SOL" not in text and "SQ9USB" not in text and "SR9NET" in text
        assert all(writer.privacy_problem(item) is None for item in lines)
    # Nothing from the own station in a period: the report says so.
    assert writer._power({"battery": {"watched": [{"call": "SP9ABC-2", "state": "none"}]}}, writer.Picker("none")) == \
        ["SP9ABC-2: brak odczytu napięcia w tej dobie (solar)"]


def test_same_callsign_in_several_systems_and_mean_temperature() -> None:
    """The user, 2026-11-26: the same callsign (without SSID) in several systems - each SSID by its main system - and
    the mean temperature of the day (the mean of the stations' own means, broken sensors and rooms left out), and of
    the month (the mean of the days)."""
    from app.services.aprs_journal import periods, stats, writer

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        # SP9MUL: a digi on 2 m and a tracker on LoRa; SQ9ONE-7: only 2 m (one SSID, one system).
        frame(t0, f"SP9MUL>APRS,WIDE2-1:!{pos(50.26, 19.02)}#Digi")
        frame(t0 + 60, f"SP9MUL-12>APLRT1,WIDE1-1:!{pos(50.27, 19.03)}>LoRa tracker", band="70cm",
              direction="rx")
        frame(t0 + 120, f"SQ9ONE-7>APRS,WIDE1-1:!{pos(50.28, 19.04)}>")
        # Four weather stations for 14 hours: 1, 2 and 3 °C, plus a broken one at -30 °C (left out as an outlier).
        places = {"SQ9WXA": (50.20, 19.00), "SQ9WXB": (50.21, 19.01), "SQ9WXC": (50.22, 19.02), "SQ9BAD": (50.23, 19.03)}
        level = {"SQ9WXA": 1.0, "SQ9WXB": 2.0, "SQ9WXC": 3.0, "SQ9BAD": -30.0}
        for call, place in places.items():
            frame(t0, f"{call}>APRS,qAR,SR9IGT:!{pos(*place)}_WX", kind="aprsis")
            for step in range(14):
                observed = datetime.fromtimestamp(t0 + step * 3600, tz=timezone.utc).replace(microsecond=0).isoformat()
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                        "humidity_percent, wind_gust_ms, rain_24h_mm) VALUES (?, ?, ?, 'aprsis', ?, 80.0, 1.0, 0)",
                        (call, observed, observed[:16], level[call] + (0.5 if step % 2 else -0.5)))
        _collect()
        data = stats.daily(key)
        multi = data["totals"]["multi"]
        assert multi["count"] == 1 and multi["examples"] == [{"call": "SP9MUL", "systems": ["2m", "lora"]}]
        assert data["weather"]["avg"] == {"t": 2.0, "stations": 3}
        report = writer.compose_daily(data, writer.Picker("multi"))
        text = "\n".join(line for _title, section in report["sections"] for line in section)
        assert "(2 m + LoRa: 1), np. SP9MUL (2 m, LoRa)" in text
        assert "2,0°C (3 stacje)" in text
    # The month: the mean of the days' means.
    month = writer.compose_monthly({"kind": "monthly", "month": "2026-11", "label": "listopad 2026", "days": 2,
                                    "totals": {"stations": 10, "frames": 100, "per_day": 5,
                                               "2m": {"stations": 10, "frames": 100}},
                                    "weather": {"avg": {"t": 1.5, "days": 2}}}, writer.Picker("month"))
    month_text = "\n".join(line for _title, section in month["sections"] for line in section)
    assert "Średnia temperatura miesiąca: 1,5°C (2 dni)" in month_text


def test_bad_coordinates_and_two_devices_on_one_callsign() -> None:
    """The user, 2026-11-26 (SR9SMR-5): a weather station writes "4967.87N" (degrees with decimals in the minutes
    field) and lands 50 km away, an aprx FANET gateway in the same place sends the right position under the same
    callsign. The bad position is skipped and reported; the two programs taking turns are two devices - no "two
    places", no teleport."""
    from app.services.aprs_journal import collector, periods, stats, writer

    assert collector.bad_minutes("=4967.87N/01902.01E_000/000g000t018") and not collector.bad_minutes(
        "!4940.72N/01901.22E&FANET") and not collector.bad_minutes("@261234z4940.72N/01901.22E_")
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        for step in range(8):  # the gateway, then the weather station, in turns (7 changes of program)
            if step % 2:
                frame(t0 + step * 120, "SQ9TWO-5>AKLPRZ,TCPIP*,qAC,T2RADOM:=4967.87N/01902.01E_000/000g000t018",
                      kind="aprsis")
                # One site, two programs, the same position (SR9NRA, SR9WXM): nothing to report.
                frame(t0 + step * 120 + 30, "SQ9SAM>AKLPRZ,TCPIP*,qAC,T2RADOM:=4931.35N/01907.50E_000/000g000t030",
                      kind="aprsis")
            else:
                frame(t0 + step * 120, "SQ9TWO-5>APRX29,TCPIP*,qAC,T2RADOM:!4940.72N/01901.22E&WX FANET",
                      kind="aprsis")
                frame(t0 + step * 120 + 30, "SQ9SAM>APRX29,TCPIP*,qAC,T2RADOM:!4931.35N/01907.50E&aprx", kind="aprsis")
        _collect()
        data = stats.daily(key)
        row = stats.Period(key).row("SQ9TWO-5")
        assert row["badfmt"] == 4 and not row.get("dual") and not row.get("tele") and row["swx"] == 7
        anomalies = data["anomalies"]
        assert anomalies["bad_format"] == ["SQ9TWO-5"] and anomalies["two_devices"] == ["SQ9TWO-5"]  # not SQ9SAM
        assert "SQ9TWO-5" not in anomalies["dual"] and not anomalies["teleports"]
        text = "\n".join(writer._anomalies(data, writer.Picker("format")))
        assert "Zły zapis współrzędnych: SQ9TWO-5 – na mapach pokazuje się daleko od prawdziwego miejsca" in text
        assert "Dwa urządzenia na jednym znaku: SQ9TWO-5" in text and "dwóch miejscach" not in text


def test_traps_spikes_strays_programs_copies_and_single_bad_positions() -> None:
    """The user, 2026-11-26: no more false anomalies. A single temperature glitch (SQ9IWE-13: −1,1 / −13,3 / −1,1)
    and a thermometer far off its neighbours are no coldest station; aprx objects + a telemetry script under one
    callsign (SR9KFZ-2) are no two devices; LSQ9MLW-9 next to SQ9MLW-9 is no station; one broken position is no
    "Pozycje z kosmosu"; 0/0 is a GPS without a fix."""
    from app.services.aprs_journal import periods, stats

    assert stats.temperature_spikes([-1.1, -1.1, -13.3, -1.1, -1.1]) == {2}
    assert stats.temperature_spikes([0.0, 1.0, 8.0, 9.0, 10.0]) == set()  # a real change stays
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        places = {"SQ9WXA": (50.20, 19.00), "SQ9WXB": (50.21, 19.01), "SQ9WXC": (50.22, 19.02),
                  "SQ9SPK": (50.23, 19.03), "SQ9CEL": (50.24, 19.04)}
        for call, place in places.items():
            frame(t0, f"{call}>APRS,qAR,SR9IGT:!{pos(*place)}_WX", kind="aprsis")
            for step in range(12):
                observed = datetime.fromtimestamp(t0 + step * 3600, tz=timezone.utc).replace(microsecond=0).isoformat()
                value = {"SQ9WXA": 1.0 + (0.5 if step % 2 else -0.5), "SQ9WXB": 2.0, "SQ9WXC": 3.0,
                         "SQ9SPK": -13.3 if step == 6 else 1.0, "SQ9CEL": -16.0}[call]
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                        "humidity_percent, wind_gust_ms, rain_24h_mm) VALUES (?, ?, ?, 'aprsis', ?, 80.0, 1.0, 0)",
                        (call, observed, observed[:16], value))
        # aprx objects and a telemetry script in turns under one callsign: two programs, one site.
        frame(t0, f"SQ9OBJ-2>APRX29,TCPIP*,qAS,SQ9OBJ:!{pos(50.80, 19.10)}#aprx", kind="aprsis")
        for step in range(8):
            if step % 2:
                frame(t0 + 60 + step * 60, f"SQ9OBJ-2>APN001,TCPIP*,qAS,SQ9OBJ:T#{step:03d},526,290,000,000,000,00000000",
                      kind="aprsis")
            else:
                frame(t0 + 60 + step * 60, f"SQ9OBJ-2>APRX29,TCPIP*,qAS,SQ9OBJ:;SR9XYZ-B *111111z{pos(50.84, 19.13)}r"
                      f"Przemiennik {step}", kind="aprsis")
        # A corrupted copy of a callsign, a single broken position, repeated broken positions, 0/0 three times.
        for step in range(6):
            frame(t0 + step * 600, f"SQ9MLW-9>APRS,WIDE1-1:!{pos(50.30, 19.20)}>Jade {step}")
            frame(t0 + step * 600 + 5, f"SQ9BAD-3>APRS,WIDE1-1:!{pos(50.31, 19.21)}>A {step}")
            frame(t0 + step * 600 + 10, f"SQ9NOF-9>APRS,WIDE1-1:!{pos(50.32, 19.22)}>B {step}")
            frame(t0 + step * 600 + 15, f"SQ9BAD-1>APRS,WIDE1-1:!{pos(50.33, 19.23)}>C {step}")
        frame(t0 + 900, f"LSQ9MLW-9>APRS,WIDE1-1:!{pos(50.30, 19.20)}>Jade")
        frame(t0 + 920, f"SQ9BAD-1>APRS,WIDE1-1:!{pos(-23.0, -46.0)}>far")
        for step in range(3):
            frame(t0 + 950 + step * 600, f"SQ9BAD-3>APRS,WIDE1-1:!{pos(-23.0, -46.0)}>far {step}")
            frame(t0 + 960 + step * 600, f"SQ9NOF-9>APRS,WIDE1-1:!{pos(0.0, 0.0)}>nofix {step}")
        _collect()
        data = stats.daily(key)
        cold = data["weather"]["cold"]
        assert (cold["call"], cold["t"]) == ("SQ9WXA", 0.5)  # not SQ9SPK's glitch, not SQ9CEL far off the others
        anomalies = data["anomalies"]
        assert "SQ9OBJ-2" not in anomalies["two_devices"]
        period = stats.Period(key)
        assert "LSQ9MLW-9" in period.copies and "LSQ9MLW-9" not in period.rows and "SQ9MLW-9" in period.rows
        assert anomalies["bad_positions"] == ["SQ9BAD-3"] and anomalies["no_fix"] == ["SQ9NOF-9"]


def test_far_positions_and_sources_without_a_callsign_make_no_dx() -> None:
    """The user, 2026-11-27: "DX doby na 2 m: REPEAT usłyszany bez pośredników przez SR9WXP z 7465 km - to
    niemożliwe". REPEAT transmitted in Silesia with a position in Virginia. A direct reception from farther than
    1500 km is a wrong position (an anomaly, no DX, no record); a source without a proper callsign is named only in
    the anomalies."""
    from app.services.aprs_journal import periods, stats, writer

    assert stats.proper_callsign("SP9ABC-2") and stats.proper_callsign("HF100PZK") and stats.proper_callsign("SO9E-1")
    assert not stats.proper_callsign("REPEAT") and not stats.proper_callsign("N0CALL")
    assert not stats.proper_callsign("NOCALL-9") and not stats.proper_callsign("ER-SR9PS")
    assert not stats.proper_callsign("WIDE1") and not stats.proper_callsign("TRACE2-2")
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        frame(t0, f"SR9IGT>APRX29,TCPIP*,qAC,T2POLAND:!{pos(50.20, 19.00)}&iGate", kind="aprsis")
        for step in range(3):
            # REPEAT: an APRS-IS service (a position in Virginia), put on the air by some gateway - no misfit.
            frame(t0 + 60 + step * 300, f"REPEAT>APZ100,TCPIP*,qAC,T2USA:!3721.84N/07850.40WB{step}", kind="aprsis")
            frame(t0 + 90 + step * 300, f"REPEAT>APZ100,WIDE2-1,qAR,SR9IGT:!3721.84N/07850.40WB{step}", kind="aprsis")
            # On the air, again and again: a far position and a sender without a callsign.
            frame(t0 + 120 + step * 300, f"SP9FAR>APRS,WIDE2-1,qAR,SR9IGT:!{pos(-23.0, -46.0)}#{step}", kind="aprsis")
            frame(t0 + 150 + step * 300, f"FLOODO-7>APRS,WIDE1-1,qAR,SR9IGT:!{pos(50.10, 19.10)}>{step}",
                  kind="aprsis")
        frame(t0 + 1000, f"WIDE1>APRS,qAR,SR9IGT:!{pos(10.0, 100.0)}-", kind="aprsis")  # one broken frame
        frame(t0 + 180, f"SR9NEA>APRS,WIDE2-1,qAR,SR9IGT:!{pos(51.20, 19.50)}#digi", kind="aprsis")
        _collect()
        data = stats.daily(key)
        assert data["dx"]["2m"]["call"] == "SR9NEA" and data["dx"]["2m"]["km"] < 200
        anomalies = data["anomalies"]
        assert [item["call"] for item in anomalies["far_position"]] == ["SP9FAR"]  # not REPEAT, not WIDE1
        assert anomalies["no_callsign"] == ["FLOODO-7"]
        text = "\n".join(writer._anomalies(data, writer.Picker("far")))
        assert "Nadaje bez właściwego znaku: FLOODO-7" in text and "REPEAT" not in text and "WIDE1" not in text
        assert "Pozycja nie pasuje do odbioru: SP9FAR – słyszany bezpośrednio, a podaje pozycję" in text
    # An old day that kept such a "DX" is no record to beat.
    assert "dx_2m" not in stats._metrics({"dx": {"2m": {"call": "REPEAT", "hearer": "SR9WXP", "km": 7465}}})


def test_frame_passed_on_by_a_digipeater_that_does_not_sign_is_no_direct_reception() -> None:
    """The user, 2026-12-28 ("zrób poprawkę"): SR5NWR sends SP3-2, SP9XDG's receive page showed it once as "RF" with
    SP3-1 - a digipeater passed it on without signing; that would have been a false 334 km direct reception. A frame
    nobody signed whose hop count is lower than the station sends is no direct reception: on the own radio, at an
    iGate and on the receive page. A used alias nobody signed (SP3*) on the receive page is none either."""
    from app.services.aprs_journal import collector, periods, stats

    # Only the regional aliases count (WIDE/TRACE digipeaters sign), and only the next one a digipeater would take.
    assert collector.hop_counts(["SP3-2", "WIDE1*", "SR9NFB-1", "WIDE2-1", "SP2-1"]) == {"SP3": 2, "SP2": 1}
    assert collector.split_path("SR9NFB*,SP3-1")["rf"] == ["SR9NFB*", "SP3-1"]
    assert collector.first_hop(["SP3-1"]) == ("SP3", 1) and collector.first_hop(["SR9NFB*", "SP3-1"]) == ("SP3", 1)
    assert collector.first_hop(["WIDE1-1", "SP3-1"]) is None and collector.first_hop(["WIDE2-1"]) is None
    memory: dict = {}
    assert collector.learn_path(memory, {"SP3": 2}, "2026-12-27") and memory == {"SP3": {"2": "2026-12-27"}}
    assert collector.hidden_hop(memory, ("SP3", 1), "2026-12-28")
    assert not collector.hidden_hop(memory, ("SP3", 2), "2026-12-28")
    assert not collector.hidden_hop(memory, ("SP2", 1), "2026-12-28")  # another alias: nothing known about it
    later = periods.shift("2026-12-27", collector.PATH_KEEP_DAYS + 1)
    assert not collector.hidden_hop(memory, ("SP3", 1), later)  # a count not seen for that long is forgotten

    def remote(moment: float, call: str, wide: str) -> None:
        heard = datetime.fromtimestamp(moment, tz=timezone.utc).replace(microsecond=0).isoformat()
        execute("INSERT INTO remote_heard(receiver, channel, heard_at, call, via, wide, device, created_at) "
                "VALUES ('SP9XDG', 'wx', ?, ?, 'RF', ?, 'TNC-X', ?)", (heard, call, wide, heard))

    def links(call: str) -> dict:
        return {(row["hearer"], row["kind"]): (row["seen"], row["direct"]) for row in
                fetch_all("SELECT hearer, kind, seen, direct FROM journal_link_period WHERE call = ?", (call,))}

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        frame(t0, f"{OWN}>APBOX0,WIDE2-1:={pos(50.3100, 18.9500)}&Own", direction="tx")
        frame(t0 + 10, f"SP9XDG>APRS,TCPIP*,qAC,T2POL:!{pos(50.31, 18.83)}#DLM", kind="aprsis")
        frame(t0 + 20, f"SR9IGT>APRX29,TCPIP*,qAC,T2POL:!{pos(50.20, 19.00)}&iGate", kind="aprsis")
        far = pos(52.8827, 21.4027)
        frame(t0 + 60, f"SQ5FAR>APNX03,SP3-2:!{far}#Digi untouched")  # straight to the own radio
        frame(t0 + 400, f"SQ5FAR>APNX03,SP3-1:!{far}#Digi passed on unsigned")  # one hop nobody signed
        frame(t0 + 700, f"SQ5FAR>APNX03,SP3-1,qAR,SR9IGT:!{far}#Digi at an iGate", kind="aprsis")
        remote(t0 + 900, "SQ5FAR", "SP3-1")  # SP9XDG: "RF", one hop nobody signed
        remote(t0 + 960, "SQ5OTH", "SP3*")  # SP9XDG: "RF", a used alias nobody signed
        remote(t0 + 1020, "SQ5NEW", "SP3-1")  # SP9XDG: "RF", nothing known about it - direct
        # SP9INZ-10 sends WIDE1-1,WIDE2-2 and WIDE1-1,WIDE2-1 in turn: both heard directly (2026-12-28).
        frame(t0 + 1100, f"SQ9ALT-10>APLRG1,WIDE1-1,WIDE2-2:!{pos(50.40, 18.90)}#Alt 1")
        frame(t0 + 1200, f"SQ9ALT-10>APLRG1,WIDE1-1,WIDE2-1:!{pos(50.40, 18.90)}#Alt 2")
        remote(t0 + 1300, "SQ9ALT-10", "WIDE1-1, WIDE2-1")
        _collect()
        assert links("SQ5FAR") == {(OWN, "rxd"): (1, 1), ("SR9IGT", "igate"): (1, 0)}
        assert links("SQ5OTH") == {} and links("SQ5NEW") == {("SP9XDG", "rxd"): (1, 1)}
        assert links("SQ9ALT-10") == {(OWN, "rxd"): (2, 2), ("SP9XDG", "rxd"): (1, 1)}
        assert fetch_one("SELECT 1 FROM journal_station_path WHERE call = 'SQ9ALT-10'") is None  # WIDE: nothing kept
        stored = fetch_one("SELECT data_json FROM journal_station_path WHERE call = 'SQ5FAR'")
        assert json.loads(stored["data_json"])["SP3"]["2"] == key
        data = stats.daily(key)
        assert data["dx"]["2m"]["call"] == "SQ5FAR" and data["dx"]["2m"]["hearer"] == OWN


def test_70_cm_fm_gateway_is_a_system_and_its_2_m_copies_do_not_count_on_2_m() -> None:
    """SQ9KFZ, 2026-12-29: their 70 cm gateway SR9KFZ-2 (432,500 MHz FM) in the statistics; the user: "dodaj 70 cm i
    zrob tak zeby nie podbijały 2m". Stations a gateway of bramki-70cm.txt put into the network are on 70 cm FM; what
    the gateway's 2 m digipeater (SR9KFZ) sends of them on 2 m counts no 2 m transmission - on the own radio, at a 2 m
    iGate and on the receive page. A station on both bands keeps 2 m; a 2 m station that SR9KFZ only digipeats too."""
    from app.services.aprs_journal import charts, periods, stats, uhf, writer

    with journal_db():
        assert uhf.load() == uhf.Gateways(frozenset({"SR9KFZ-2"}), frozenset({"SR9KFZ"}),
                                          frozenset({"SP9WPN-11", "SP9ARL", "SP9SKP-10"}))  # the file, created
        assert uhf.file_path().read_text(encoding="utf-8").startswith("# Bramki APRS na 70 cm")
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        frame(t0, f"{OWN}>APBOX0,WIDE2-1:={pos(50.3100, 18.9500)}&Own", direction="tx")
        frame(t0 + 10, f"SR9IGT>APRX29,TCPIP*,qAC,T2POL:!{pos(50.20, 19.00)}&iGate", kind="aprsis")
        frame(t0 + 20, f"SR9KFZ-2>APVP01,TCPIP*,qAS,SR9KFZ:!{pos(50.33, 19.05)}#VP-Digi UHF", kind="aprsis")
        frame(t0 + 30, f"SR9KFZ>APVP01,WIDE2-1:!{pos(50.33, 19.05)}#VP-Digi VHF")
        uhf_pos, both_pos, two_pos = pos(50.30, 18.95), pos(50.25, 18.85), pos(50.35, 18.80)
        for step in range(3):
            moment = t0 + 600 + step * 600
            frame(moment, f"SQ9UHF-9>APLRT1,WIDE1-1,qAR,SR9KFZ-2:!{uhf_pos}>70 cm", kind="aprsis")
            frame(moment + 2, f"SQ9UHF-9>APLRT1,SR9KFZ*,WIDE1*,WIDE2-1:!{uhf_pos}>70 cm")  # sent on 2 m by SR9KFZ
        frame(t0 + 610, f"SQ9UHF-9>APLRT1,SR9KFZ*,WIDE1*,qAR,SR9IGT:!{uhf_pos}>70 cm", kind="aprsis")
        heard = datetime.fromtimestamp(t0 + 620, tz=timezone.utc).replace(microsecond=0).isoformat()
        execute("INSERT INTO remote_heard(receiver, channel, heard_at, call, via, wide, device, created_at) "
                "VALUES ('SP9XDG', 'wx', ?, 'SQ9UHF-9', 'SR9KFZ', 'WIDE1*, WIDE2-1', '', ?)", (heard, heard))
        for step in range(2):
            moment = t0 + 3000 + step * 600
            frame(moment, f"SQ9BOTH-9>APLRT1,WIDE1-1,qAR,SR9KFZ-2:!{both_pos}>both", kind="aprsis")
            frame(moment + 2, f"SQ9BOTH-9>APLRT1,SR9KFZ*,WIDE1*,WIDE2-1:!{both_pos}>both")
            frame(moment + 300, f"SQ9BOTH-9>APLRT1,SP9XDG*,WIDE2-1:!{both_pos}>both on 2 m")  # its own 2 m radio
            frame(moment + 400, f"SQ9TWO>APRS,SR9KFZ*,WIDE2-1:!{two_pos}#2 m only")  # SR9KFZ digipeats a 2 m one
        _collect()
        period = stats.Period(key)
        assert period.systems["SQ9UHF-9"] == {"uhf"} and period.primary["SQ9UHF-9"] == "uhf"
        assert period.systems["SR9KFZ-2"] == {"uhf"} and period.systems["SR9KFZ"] == {"2m"}
        assert period.systems["SQ9BOTH-9"] == {"2m", "uhf"}
        assert period.systems["SQ9TWO"] == {"2m"}
        data = stats.daily(key)
        totals = data["totals"]
        assert totals["uhf"]["stations"] == 3 and totals["primary"]["uhf"] >= 2
        assert data["trend"] == [] or "uhf" in data["trend"][-1]
        picker = writer.Picker("uhf")
        text = "\n".join(writer._traffic(data, picker))
        assert "70 cm FM" in text and "3 stacje" in text
        assert writer.SYSTEM_NAMES["uhf"][0] == "70 cm FM (432,500)" and not writer.COORD_RE.search("70 cm FM (432,500)")
        report = writer.compose_daily(data, writer.Picker("uhf2"))
        assert "70 cm FM" in json.dumps(report, ensure_ascii=False)
        assert writer._multi_parts({"2m+uhf": 1, "2m+lora": 2, "2m+lora+net": 1}) == \
            "2 m + LoRa: 2, 2 m + 70 cm FM: 1, 2 m + LoRa + internet: 1"
        # The charts: 70 cm FM is drawn only from the day it was counted; four labels wrap to a second line.
        th = charts.theme(True)
        svg = charts.trend_svg([{"day": periods.shift(key, -2), "2m": 40, "lora": 30},
                                {"day": periods.shift(key, -1), "2m": 41, "lora": 31},
                                {"day": key, "2m": 38, "lora": 32, "uhf": 12}], th)
        assert "70 cm FM 12" in svg and svg.count("<polyline") == 2
        share = charts.share_svg({"2m": 150, "lora": 70, "uhf": 20, "net": 10}, th)
        assert 'height="74"' in share and "70 cm FM: 20 (8%)" in share
        share = charts.share_svg({"2m": 1500, "lora": 700, "uhf": 200, "net": 100}, th)
        assert 'height="92"' in share and "70 cm FM: 200 (8%)" in share


def test_mixed_70_cm_gateways_count_on_70_cm_only_for_a_station_on_70_cm_alone() -> None:
    """The user, 2026-12-29 ("tak, to będzie chyba najbardziej rzeczywiste odniesienie?"): SQ9ONP is on 70 cm alone -
    never heard on 2 m in 82 days, heard by SR9KFZ-2 - yet SP9ARL, SP9SKP-10 and SP9WPN-11,
    gateways with 70 cm and 2 m under one callsign, made it a 2 m station. A station a 70 cm gateway heard in the last
    30 days that no other ear heard directly is on 70 cm alone: the mixed gateways' frames count on 70 cm FM for it,
    also on a day the 70 cm gateway did not hear it. A station also heard directly elsewhere keeps them on 2 m."""
    from app.services.aprs_journal import periods, stats, uhf

    listed = uhf.parse(["SR9KFZ-2 SR9KFZ", "mieszana SP9ARL sp9wpn-11  # two in one line", "Mixed SP9SKP-10", "# x"])
    assert listed == uhf.Gateways(frozenset({"SR9KFZ-2"}), frozenset({"SR9KFZ"}),
                                  frozenset({"SP9ARL", "SP9WPN-11", "SP9SKP-10"}))
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        before, long_ago = periods.shift(key, -3), periods.shift(key, -(stats.UHF_MEMORY_DAYS + 2))

        def link(period: str, hearer: str, call: str) -> None:
            execute("INSERT INTO journal_link_period(period_key, hearer, kind, call, seen, direct) "
                    "VALUES (?, ?, 'igate', ?, 3, 3)", (period, hearer, call))

        link(before, "SR9KFZ-2", "SQ9ONE")  # on 70 cm alone: only the 70 cm gateway and a mixed one heard it
        link(before, "SP9ARL", "SQ9ONE")
        link(before, "SR9KFZ-2", "SQ9DUO")  # also elsewhere: SR9IGT heard it directly
        link(before, "SR9IGT", "SQ9DUO")
        link(long_ago, "SR9KFZ-2", "SQ9OLD")  # the 70 cm gateway heard it too long ago
        t0 = start + 3600
        frame(t0, f"{OWN}>APBOX0,WIDE2-1:={pos(50.3100, 18.9500)}&Own", direction="tx")
        frame(t0 + 10, f"SP9ARL>APRS,TCPIP*,qAC,T2POL:!{pos(50.43, 18.84)}&SDR", kind="aprsis")
        frame(t0 + 20, f"SR9IGT>APRX29,TCPIP*,qAC,T2POL:!{pos(50.20, 19.00)}&iGate", kind="aprsis")
        for step in range(3):  # today the 70 cm gateway heard none of them, only the mixed SP9ARL
            moment = t0 + 600 + step * 600
            frame(moment, f"SQ9ONE>APY400,WIDE1-1,qAR,SP9ARL:!{pos(50.28, 18.95)}-home", kind="aprsis")
            frame(moment + 5, f"SQ9DUO>APY400,WIDE1-1,qAR,SP9ARL:!{pos(50.30, 18.75)}-home", kind="aprsis")
            frame(moment + 10, f"SQ9OLD>APY400,WIDE1-1,qAR,SP9ARL:!{pos(50.32, 18.72)}-home", kind="aprsis")
            frame(moment + 15, f"SQ9TWO>APRS,WIDE1-1,qAR,SP9ARL:!{pos(50.35, 18.80)}#2 m", kind="aprsis")
        _collect()
        period = stats.Period(key)
        assert period.uhf_only == {"SQ9ONE"}
        assert period.systems["SQ9ONE"] == {"uhf"} and period.primary["SQ9ONE"] == "uhf"
        assert period.systems["SQ9DUO"] == {"2m"} and period.systems["SQ9OLD"] == {"2m"}
        assert period.systems["SQ9TWO"] == {"2m"}
        data = stats.daily(key)
        assert data["totals"]["uhf"]["stations"] == 1
        assert data["dx"]["uhf"]["call"] == "SQ9ONE" and data["dx"]["uhf"]["hearer"] == "SP9ARL"
        assert data["dx"]["2m"]["call"] != "SQ9ONE"


def test_gateways_putting_internet_frames_on_the_air() -> None:
    """The user, 2026-11-28: "w dzienniku APRS uwzględnij stacje które nadają ramki is to rf". Every gateway heard by
    our radios: messages in the third-party format under Korespondencja (one transmission once, not per digi copy),
    anything else and plain frames without the third-party header (SP9UOB-15: "TCPIP*,SP9UOB-15*", 2026-11-26) under
    the anomalies. Plain internet frames are the gateway's only: no RF station, no digipeat, no messages."""
    from app.services.aprs_journal import collector, periods, stats, writer

    assert collector.injected_by("TCPIP*,SP9UOB-15*") == "SP9UOB-15"
    assert collector.injected_by("TCPIP*,qAC,T2POLAND,SP9XGW*,WIDE2*") == "SP9XGW"
    assert collector.injected_by("TCPIP*") == "" and collector.injected_by("SR9NSK-1*,WIDE2-1") is None
    assert collector.injected_by("WIDE1-1,WIDE2-1") is None
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        message = "}SR3DPX>APE32I,TCPIP,SP9XDG*::SQ6OXF-9 :Witamy w Poznaniu{002"
        for step in range(3):
            frame(t0 + step * 600, f"SP9XDG>APMI06,WIDE2-1:{message}{step}")
            frame(t0 + step * 600 + 2, f"SP9XDG>APMI06,SR9NSK-1*:{message}{step}")  # a digi copy: the same one
        frame(t0 + 50, "SP9XDG-2>APLRG1:}SR3DPX>APE32I,TCPIP,SP9XDG-2*::SQ6OXF-9 :ack1", band="70cm")
        frame(t0 + 60, f"OK2JIB-14>APDW16,SR9WXP*,WIDE1*:}}OK1PTR-9>UP0P24,TCPIP,OK2JIB-14*:!{pos(50.0, 16.0)}>")
        frame(t0 + 70, f"SR9WXP>APRS,WIDE2-1:!{pos(50.30, 18.70)}#digi")
        for step, (sender, text) in enumerate((("TI2TO-5", ":WO8E-2   :N:HOTG checking in"),
                                               ("ANSRVR", ":OK2BOZ   :N:HOTG 192 Messages Sent"),
                                               ("WTSAPP", ":OK4ME-7  :Status: reached{1"),
                                               ("WTSAPP", ":OK4ME-7  :Status: seen{2"))):
            frame(t0 + 100 + step * 60, f"{sender}>APWW11,TCPIP*,SP9UOB-15*:{text}")
            frame(t0 + 101 + step * 60, f"{sender}>APWW11,TCPIP*,SP9UOB-15*,SR9NSK-1*,WIDE2*:{text}")  # a copy
        frame(t0 + 400, f"SP9UOB-15>APRS,WIDE2-1:!{pos(49.80, 19.00)}#digi")
        _collect()
        rows = stats.Period(key).rows
        assert rows["SP9XDG"].get("tpm") == 3 and rows["SP9XDG-2"].get("tpm") == 1
        assert rows["OK2JIB-14"].get("tp") == 1 and rows["SP9UOB-15"].get("tpraw") == 4
        assert "TI2TO-5" not in rows and "WTSAPP" not in rows and "ANSRVR" not in rows
        period = stats.Period(key)
        assert not any(hearer == "SP9UOB-15" for hearer, *_rest in period.links)  # no digipeats of the internet
        data = stats.daily(key)
        assert [g["call"] for g in data["messages"]["gateways"]] == ["SP9XDG", "SP9XDG-2"]
        assert data["anomalies"]["is_to_rf"] == [{"call": "OK2JIB-14", "frames": 1}]
        raw = data["anomalies"]["is_to_rf_raw"]
        assert raw == [{"call": "SP9UOB-15", "frames": 4, "senders": 3, "top": ["WTSAPP", "ANSRVR", "TI2TO-5"]}]
        picker = writer.Picker("gw")
        text = "\n".join(writer._messages(data, picker) + writer._anomalies(data, picker))
        assert "(wiadomości i biuletyny): SP9XDG (3 ramki), SP9XDG-2 (1 ramka)" in text or             "radio puszczały: SP9XDG (3 ramki), SP9XDG-2 (1 ramka)" in text
        assert "SP9UOB-15 (4 ramki od 3 nadawców, m.in. WTSAPP, ANSRVR, TI2TO-5)" in text
        assert "nie tylko wiadomości: OK2JIB-14 (1 ramka)" in text


def test_snow_on_the_air_gauges_frozen_anemometers_and_solars() -> None:
    """The user, 2026-11-28: "a mozesz rozpoznawac czy spadl snieg? teraz to powinien byc temat dnia, tylko jak
    odniesc to do aprs?". An IMGW warning about snow heard on the air (SP9DLK-13 via SP9XDG-2) and most WX stations
    in frost at 90%+ humidity for hours: the topic of the day; the rain gauges stay dry, an anemometer that measured
    wind before is on zero in the frost, a solar battery that charged before does not by day."""
    from app.services.aprs_journal import periods, stats, writer

    assert stats.fixed_symbol("/-") and stats.fixed_symbol("L#") and stats.fixed_symbol("/_")
    assert not stats.fixed_symbol("/>") and not stats.fixed_symbol("/[") and not stats.fixed_symbol(None)
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 1800
        calls = [f"SQ9W{chr(65 + i)}" for i in range(12)]
        for index, call in enumerate(calls):
            frame(t0, f"{call}>APRS,qAR,SR9IGT:!{pos(50.10 + index * 0.02, 18.90)}_WX", kind="aprsis")
        for hour in range(8):
            observed = datetime.fromtimestamp(t0 + hour * 3600, tz=timezone.utc).replace(microsecond=0).isoformat()
            for index, call in enumerate(calls):
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                        "humidity_percent, rain_24h_mm) VALUES (?, ?, ?, 'aprsis', ?, ?, 0.0)",
                        (call, observed, observed[:16], -3.0 - hour * 0.1, 94.0 + (index + hour) % 3))
        # An anemometer that measured wind in the days before, on zero the whole day in frost.
        frame(t0, f"SR9WXF>APRS,qAR,SR9IGT:!{pos(50.30, 18.70)}_WX", kind="aprsis")
        for step in range(5):
            observed = datetime.fromtimestamp(start - 86400 * 2 + step * 600, tz=timezone.utc).isoformat()
            execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                    "wind_speed_ms, wind_gust_ms) VALUES ('SR9WXF', ?, ?, 'aprsis', -4.0, 3.0, 5.0)",
                    (observed, observed[:16]))
        for step in range(60):
            observed = datetime.fromtimestamp(t0 + step * 600, tz=timezone.utc).isoformat()
            execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                    "wind_speed_ms, wind_gust_ms) VALUES ('SR9WXF', ?, ?, 'aprsis', -6.0, 0.0, 0.0)",
                    (observed, observed[:16]))
        # The warning on the air, three times (and a digi copy of one of them).
        bulletin = "}SP9DLK-13>APZGWX,TCPIP,SP9XDG-2*::BLN1WX   :IMGW st.1: Intensywne opady sniegu do 27.11 18:00"
        for step in range(3):
            frame(t0 + 100 + step * 900, f"SP9XDG-2>APRS:{bulletin}{{A{step}", band="70cm")
        frame(t0 + 102, f"SP9XDG-2>APRS,SP9XBF-2*:{bulletin}{{A0", band="70cm")
        # A solar station: charged by day in the days before, not today.
        for back in (1, 2, 3, 4):
            execute("INSERT INTO journal_station_period(period_key, call, frames, data_json, updated_at) "
                    "VALUES (?, 'SP9SOL-1', 1, ?, '2026-11-01T00:00:00+00:00')",
                    (periods.shift(key, -back), json.dumps({"solar": 1, "bnt": 12.3, "bdy": 13.4})))
        night = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0).timestamp() + 86400 + 3 * 3600
        for moment, volts in ((night, 12.30), (night + 9 * 3600, 12.34)):
            frame(moment, f"SP9SOL-1>APRS,WIDE1-1:!{pos(50.25, 19.00)}#Solar digi Bat={volts:.2f}V")
        # Trackers with a car symbol "standing" (no course) yet moving: no "fixed station on the move".
        for step in range(4):
            frame(t0 + 200 + step * 600, f"SP9CAR-9>APRS,WIDE1-1:!{pos(50.20 + step * 0.03, 19.10)}>LoRa")
        _collect()
        data = stats.daily(key)
        snow = data["weather"]["snow"]
        assert snow["conditions"] and snow["hours"] >= 6 and snow["fell"]
        assert snow["warning"]["n"] == 3 and snow["warning"]["from"] == ["SP9DLK-13"]
        assert snow["warning"]["via"] == ["SP9XDG-2"]
        assert snow["gauges"] == {"stations": 12, "dry": 12}
        assert [item["call"] for item in snow["frozen"]] == ["SR9WXF"]
        assert [item["call"] for item in snow["solar"]] == ["SP9SOL-1"]
        assert "SP9CAR-9" not in data["anomalies"]["fixed_moving"]
        picker = writer.Picker("snow")
        lead = writer._lead(data, picker)[0][0]
        assert "śnieg" in lead.lower() and "IMGW" in lead
        lines = writer._weather(data, writer.Picker("snow"))
        text = "\n".join(lines)
        assert "„IMGW st.1: Intensywne opady sniegu do 27.11 18:00”" in text and "SP9DLK-13 przez SP9XDG-2" in text
        assert "3 razy" in text and "12 z 12" in text and "SR9WXF (od " in text
        assert "SP9SOL-1 (w dzień +0,04 V, zwykle +1,10 V)" in text
        assert all(writer.privacy_problem(item) is None for item in lines)
        assert writer.privacy_problem("SP9ABC był o 18:00 w domu") == "time"  # the exception is the warning only


def test_other_warnings_on_the_air_and_single_wind_spikes() -> None:
    """The user, 2026-11-29: every IMGW warning heard on the air in the weather section ("IMGW st.1: Silny mroz do
    30.11 08:00", 9 times via SP9XDG-2), and single mean-wind readings like SR9WXY's 0 -> 52 m/s -> 0 dropped."""
    from app.services.aprs_journal import periods, stats, writer

    assert stats.wind_spikes([0.0, 52.3, 0.0, 4.0, 1.8]) == {1}
    assert stats.wind_spikes([18.0, 25.0, 20.0]) == set() and stats.wind_spikes([1.0, 15.0, 1.0]) == set()
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 1800
        frost = "}SP9DLK-13>APZGWX,TCPIP,SP9XDG-2*::BLN1WX   :IMGW st.1: Silny mroz do 30.11 08:00"
        for step in range(2):
            frame(t0 + step * 1800, f"SP9XDG-2>APRS:{frost}{{B{step}", band="70cm")
        frame(t0, f"SR9WXG>APRS,qAR,SR9IGT:!{pos(50.30, 18.70)}_WX", kind="aprsis")
        for step, (mean, gust) in enumerate(((1.0, 3.0), (1.2, 4.0), (52.3, 78.2), (0.0, 0.0), (6.0, 9.5))):
            observed = datetime.fromtimestamp(t0 + step * 600, tz=timezone.utc).isoformat()
            execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                    "wind_speed_ms, wind_gust_ms) VALUES ('SR9WXG', ?, ?, 'aprsis', -3.0, ?, ?)",
                    (observed, observed[:16], mean, gust))
        _collect()
        data = stats.daily(key)
        weather = data["weather"]
        assert weather["warnings"] == [{"text": "IMGW st.1: Silny mroz do 30.11 08:00", "n": 2, "from": ["SP9DLK-13"],
                                        "via": ["SP9XDG-2"]}]
        assert weather["snow"]["warning"] is None
        assert weather["gust"]["call"] == "SR9WXG" and weather["gust"]["ms"] == 9.5  # not the 78,2 of the glitch
        lines = writer._weather(data, writer.Picker("warn"))
        text = "\n".join(lines)
        assert "„IMGW st.1: Silny mroz do 30.11 08:00”" in text and "SP9DLK-13 przez SP9XDG-2" in text
        assert "2 razy" in text and all(writer.privacy_problem(item) is None for item in lines)


def test_topic_changes() -> None:
    """The user, 2026-12-01: "Temat dnia niech się zmienia, znów jest taki sam" (wind four days of five) - a kind used
    in one of the last 2 reports gives way to the next topic (a record, snow and a serious IMGW warning always win)."""
    from app.services.aprs_journal import writer

    windy = {"weather": {"gust": {"call": "SR9GOR", "ms": 17.0}, "cold": {"call": "SR9ZIM", "t": -14.4},
                         "warnings": [{"text": "IMGW st.1: Silny mroz do 02.12 09:00", "n": 9}],
                         "avg": {"t": -5.6, "stations": 30}},
             "avg_prev": -0.2, "dx": {"2m": {"call": "OK0DAL-1", "hearer": "SR9WXM", "km": 170}},
             "km": {"top": [{"call": "SQ9JAZ", "km": 230}], "total": 900, "stations": 20},
             "talk": {"talkers": [{"call": "SR9GAD", "frames": 3228}], "too_much": []}}
    picks: list[str] = []
    for day in range(6):  # day after day: the last 2 topics (newest first) block their kinds
        lines, kind = writer._lead({**windy, "lead_recent": [{"kind": k, "text": ""} for k in picks[::-1][:2]]},
                                   writer.Picker(f"rot-{day}"))
        picks.append(kind)
    assert picks == ["wind", "frost", "imgw", "wind", "frost", "imgw"]  # never the same twice in 3 days
    # Without the weather topics the others take their turn: temperature, DX, the route, the talker.
    calm = {**windy, "weather": {"avg": {"t": -5.6}}}
    picks = []
    for day in range(4):
        _lines, kind = writer._lead({**calm, "lead_recent": [{"kind": k} for k in picks[::-1][:2]]},
                                    writer.Picker(f"calm-{day}"))
        picks.append(kind)
    assert picks == ["temp", "dx", "route", "temp"]
    _lines, kind = writer._lead({**calm, "lead_recent": [{"kind": "temp"}, {"kind": "dx"}], "km": {}},
                                writer.Picker("talk"))
    assert kind == "talker"
    # Every topic writes its own values (a later candidate's data never leaks into an earlier one - live 2026-12-01).
    busy = {**windy, "battery": {"trend": [{"call": "SR9SOL", "role": "digi", "first": 12.6, "last": 12.0, "days": 7}]},
            "anomalies": {"corrupted": [{"via": "SR9IGT", "frames": 5}]},
            "talk": {"talkers": [{"call": "SR9GAD", "frames": 3228}],
                     "too_much": [{"call": "SR9REP", "frames": 900, "repeats": 235}]}}
    lines, kind = writer._lead({**busy, "lead_recent": []}, writer.Picker("busy"))
    assert kind == "battery" and "SR9SOL (digi)" in lines[0] and "12,6" in lines[0]
    lines, kind = writer._lead({**busy, "lead_recent": [{"kind": "battery"}, {"kind": "corrupt"}],
                                "weather": {}, "dx": {}, "km": {}}, writer.Picker("rep"))
    assert kind == "talker" and "SR9REP" in lines[0] and "235" in lines[0]
    # Older reports have no kind: recognised by their phrase ("Wichura w sieci: ..." is wind).
    assert writer.lead_kind_of("Wichura w sieci: 16,5 m/s (59 km/h) o 19:48 u SQ9CIE-4") == "wind"
    lines, kind = writer._lead({**windy, "lead_recent": [{"kind": "", "text": "Wieje! Poryw 17,9 m/s u SR9WXZ"}]},
                               writer.Picker("old"))
    assert kind == "frost" and "SR9ZIM" in lines[0]
    serious = {**windy, "weather": {**windy["weather"], "warnings": [{"text": "IMGW st.2: Silny wiatr do 03.12 06:00"}]}}
    lines, kind = writer._lead({**serious, "lead_recent": [{"kind": "imgw"}, {"kind": "imgw"}]}, writer.Picker("st2"))
    assert kind == "imgw" and "st.2" in lines[0]  # a serious warning is never skipped
    temp_lines, kind = writer._lead({**windy, "lead_recent": [{"kind": "wind"}, {"kind": "frost"}],
                                     "weather": {**windy["weather"], "warnings": []}}, writer.Picker("t"))
    assert kind == "temp" and "5,4°C" in temp_lines[0] and "−5,6°C" in temp_lines[0]


def test_hourly_chart_lines_every_250_numbers_every_500() -> None:
    """The user, 2026-12-05: "Ruch w ciągu doby" finer - lines every 250, numbers every 500, the chart at most 1/3
    taller. The other charts keep their grid."""
    from app.services.aprs_journal import charts

    ticks, label_step = charts.fine_ticks(3069, 212)
    assert ticks[1] == 250 and label_step == 500 and ticks[-1] == 3500
    counts = [2500] * 11 + [3069] + [2900] * 12
    svg = charts.hourly_svg({"labels": [f"{(21 + i) % 24:02d}" for i in range(24)], "counts": counts},
                            charts.theme(True))
    assert svg.count("<line") == 15  # 0, 250 ... 3500
    assert ">500<" in svg and ">3500<" in svg and ">250<" not in svg and ">4000<" not in svg
    assert charts.chart_size({"id": "hourly"}) == (charts.WIDTH, 260) and 260 <= 200 * 4 / 3
    assert charts.nice_ticks(3069) == [0, 1000, 2000, 3000, 4000]  # trend and month charts unchanged


def test_topic_record_counts_as_its_subject_and_wind_needs_several_stations() -> None:
    """The user, 2026-12-04: "znowu tematem dnia jest wiatr?" - 02.12 a gust record, 03.12 wind again, both from one
    mountain station (SR9SMR: wind there all the time). A record counts as its subject in the rotation, and wind is the
    topic only when 3 stations or more had gusts of 15 m/s."""
    from app.services.aprs_journal import writer

    weather = {"gust": {"call": "SR9GOR", "ms": 16.1}, "windy": ["SR9GOR"], "cold": {"call": "SR9ZIM", "t": -12.8}}
    # One windy station: no wind topic - the frost takes it.
    lines, kind = writer._lead({"weather": weather, "lead_recent": []}, writer.Picker("one"))
    assert kind == "frost" and "SR9ZIM" in lines[0]
    # Three of them: wind it is.
    lines, kind = writer._lead({"weather": {**weather, "windy": ["SR9GOR", "SR9WXA", "SR9WXB"]}, "lead_recent": []},
                               writer.Picker("three"))
    assert kind == "wind" and "SR9GOR" in lines[0]
    # A gust record always wins, written as the record, and counts as wind for the next days.
    record = {"weather": {**weather, "gust": {"call": "SR9GOR", "ms": 24.6}},
              "records": [{"what": "gust", "value": 24.6, "previous": 20.1}], "lead_recent": []}
    lines, kind = writer._lead(record, writer.Picker("rec"))
    assert kind == "wind" and "najsilniejszy poryw" in lines[0] and "24,6" in lines[0]  # the record's phrase
    windy_day = {"weather": {**weather, "windy": ["SR9GOR", "SR9WXA", "SR9WXB"]}}
    _lines, kind = writer._lead({**windy_day, "lead_recent": [{"kind": "wind"}]}, writer.Picker("after"))
    assert kind == "frost"
    # An older report stored the record as "record": its text says what about.
    text = "Rekord dziennika! najsilniejszy poryw: 24,6 m/s (89 km/h) o 12:15 (dotąd 20,1 m/s (72 km/h))"
    assert writer.record_kind_of(text) == "wind"
    _lines, kind = writer._lead({**windy_day, "lead_recent": [{"kind": "record", "text": text}]}, writer.Picker("old"))
    assert kind == "frost"


def test_sun_heated_sensor_is_no_warmest_station() -> None:
    """The user, 2026-12-01 (SP9UVG-13 "najcieplej 13,9°C" at 10:32 while the stations around had -2°C): readings 8°C
    or more above the median of the stations within 40 km don't count (warmest, mean); a station with such readings
    is no warmest station that day; an anomaly line names it - "in the sun" for daytime readings only. A thermometer
    warm all day long stays the indoor rule's."""
    from app.services.aprs_journal import periods, stats, writer

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 1800
        calls = ["SQ9WXA", "SQ9WXB", "SQ9WXC", "SQ9WXD", "SQ9SUN", "SQ9DOM", "SQ9RAZ"]
        for index, call in enumerate(calls):
            frame(t0, f"{call}>APRS,qAR,SR9IGT:!{pos(50.20 + index * 0.01, 19.00)}_WX", kind="aprsis")
        noon = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0).timestamp() + 86400 + 11 * 3600
        for hour in range(20):  # 20 hours of the period, every 30 minutes
            for half in (0, 1800):
                moment = start + 3600 + hour * 3600 + half
                local = datetime.fromtimestamp(moment).hour
                observed = datetime.fromtimestamp(moment, tz=timezone.utc).replace(microsecond=0).isoformat()
                for call in calls[:4]:
                    temp = -5.0
                    if call == "SQ9DOM":
                        temp = 21.0
                    execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, "
                            "temperature_c) VALUES (?, ?, ?, 'aprsis', ?)", (call, observed, observed[:16], temp))
                sun = 9.0 if 10 <= local < 13 else -6.0  # in the sun at noon, a bit colder at night
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c) "
                        "VALUES ('SQ9SUN', ?, ?, 'aprsis', ?)", (observed, observed[:16], sun))
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c) "
                        "VALUES ('SQ9DOM', ?, ?, 'aprsis', 21.5)", (observed, observed[:16]))
        # One reading only, far warmer than around, after the day hours (17:15, the others still reading).
        evening = datetime.fromtimestamp(noon + 6 * 3600 + 900, tz=timezone.utc).isoformat()
        execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c) "
                "VALUES ('SQ9RAZ', ?, ?, 'aprsis', 16.7)", (evening, evening[:16]))
        _collect()
        weather = stats.daily(key)["weather"]
        assert weather["hot"]["call"] not in ("SQ9SUN", "SQ9DOM", "SQ9RAZ") and weather["hot"]["t"] == -5.0
        sunny = {item["call"]: item for item in weather["sunny"]}
        assert set(sunny) == {"SQ9SUN", "SQ9RAZ"} and sunny["SQ9SUN"]["sun"] and not sunny["SQ9RAZ"]["sun"]
        assert sunny["SQ9SUN"]["excess"] == 14.0
        assert "SQ9DOM" in [item["call"] for item in weather["indoor"]]  # warm all day: the indoor rule
        assert weather["avg"]["t"] < -4.9  # the hot noon readings are out of the mean
        lines = writer._anomalies({"weather": weather, "anomalies": {}}, writer.Picker("sun"))
        text = "\n".join(lines)
        assert "SQ9SUN (do 14,0°C cieplej niż sąsiedzi)" in text and "w słońcu: SQ9SUN" in text.replace("Termometr w słońcu", "w słońcu")
        assert "SQ9RAZ (do 21,7°C cieplej niż sąsiedzi)" in text and "słońcu: SQ9RAZ" not in text


def test_section_headings_white_bold_bigger_links_blue() -> None:
    """The user, 2026-12-02: "nagłówki zrób białe pogrubione większą czcionką, tylko linki mają być niebieskie"."""
    from app.services.aprs_journal import writer

    report = {"title": "Dziennik APRS · Śląsk", "subtitle": "x", "sections": [("Eter w liczbach", ["SP9ABC nadaje"])]}
    dark = writer.render_html(report, page=False, dark=True, accent="#58a6ff", links=True)
    assert "<h3 style='color:#ffffff;font-weight:700;font-size:1.15em;" in dark
    assert "color:#58a6ff;text-decoration:none'>SP9ABC</a>" in dark and dark.count("#58a6ff") == 1  # the link only
    light = writer.render_html(report, page=False, dark=False, ink="#171717", links=writer.APRS_FI_LINK)
    assert "<h3 style='color:#171717;font-weight:700;" in light
    assert "font-size:11.5pt" in writer.render_html(report, page=False, dark=True, heading_size="11.5pt")


def test_implausible_gusts_and_a_broken_first_frame_of_the_day() -> None:
    """The user, 2026-11-27 (report of 26.11): SR9WXZ "45,2 m/s" with a mean wind of 6 m/s was the topic of the day,
    SR9WXJ's broken first frame of the day became "a jump of 57 km". A gust more than 4x the mean wind (and over
    15 m/s) is the sensor; a fixed station starts the day where it stood the day before."""
    from app.services.aprs_journal import periods, stats

    assert not stats.gust_plausible(45.2, 6.3) and stats.gust_plausible(44.7, 19.7)
    assert stats.gust_plausible(12.0, 1.0) and stats.gust_plausible(30.0, None)
    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        t0 = start + 3600
        for call, place in (("SQ9GLI", (50.20, 19.00)), ("SQ9HAL", (50.25, 19.05))):
            frame(t0, f"{call}>APRS,qAR,SR9IGT:!{pos(*place)}_WX", kind="aprsis")
        for step, (speed, glitch, gale) in enumerate(((4.5, 32.2, 15.0), (6.3, 45.2, 44.7), (4.0, 4.9, 31.0))):
            observed = datetime.fromtimestamp(t0 + step * 600, tz=timezone.utc).replace(microsecond=0).isoformat()
            for call, mean, gust in (("SQ9GLI", speed, glitch), ("SQ9HAL", 19.7, gale)):
                execute("INSERT INTO weather_observations(station_key, observed_at, minute, source_kind, temperature_c, "
                        "wind_speed_ms, wind_gust_ms) VALUES (?, ?, ?, 'aprsis', 0.0, ?, ?)",
                        (call, observed, observed[:16], mean, gust))
        # A fixed station that stood here yesterday; today's first frame is a broken one 57 km away, then home.
        home = (49.7642, 19.2240)
        execute("INSERT INTO journal_station_period(period_key, call, frames, in_area, fixed, mobile, data_json, "
                "updated_at) VALUES (?, 'SR9FIX', 50, 1, 1, 0, ?, '')",
                (periods.shift(key, -1), json.dumps({"rlat": home[0], "rlon": home[1]})))
        frame(t0, f"SR9FIX>AKLPRZ,TCPIP*,qAC,T2RADOM:={pos(49.6532, 19.9922)}_000/000g000t030", kind="aprsis")
        for step in range(1, 4):
            frame(t0 + step * 600, f"SR9FIX>AKLPRZ,TCPIP*,qAC,T2RADOM:={pos(*home)}_000/000g000t03{step}", kind="aprsis")
        _collect()
        data = stats.daily(key)
        gust = data["weather"]["gust"]
        assert (gust["call"], gust["ms"]) == ("SQ9HAL", 44.7)  # the gale, not SQ9GLI's sensor
        assert not any(item["call"] == "SR9FIX" for item in data["anomalies"]["teleports"])
        row = stats.Period(key).row("SR9FIX")
        assert not row.get("tele") and row.get("dual") == 1  # a corrupted copy, back home at once


def test_charts_of_the_daily_and_monthly_report(monkeypatch: pytest.MonkeyPatch) -> None:
    import xml.etree.ElementTree as ElementTree

    from app.services.aprs_journal import charts, periods, stats, writer

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        start, _end = periods.bounds(key)
        # Frames from the first minutes of the period on (the hourly counts start with it): 2 m, LoRa and internet.
        frame(start + 60, f"SP9AAA>APMI06,WIDE2-1:!{pos(50.26, 19.02)}#Digi")
        frame(start + 120, f"SQ9LOR-8>APLRT1,WIDE1-1:!{pos(50.28, 18.67)}>LoRa tracker", band="70cm")
        for step in range(6):
            frame(start + 3600 * step + 300, f"SP9NET>APRS,TCPIP*,qAC,T2POL:!{pos(50.30, 18.90)}-Home {step}",
                  kind="aprsis")
        # Three earlier days heard in full: the 30-day line chart has its points.
        for days, (two, lora) in zip((3, 2, 1), ((50, 30), (52, 33), (49, 36))):
            data = {"totals": {"stations": two + lora, "2m": {"stations": two}, "lora": {"stations": lora}},
                    "coverage": {"share": 1.0}}
            execute("INSERT INTO journal_reports(kind, period_key, created_at, stats_json, text, html) "
                    "VALUES ('daily', ?, '', ?, '', '')", (periods.shift(key, -days), json.dumps(data)))
        _collect()
        data = stats.daily(key)
        assert sum(data["totals"]["primary"].values()) == data["totals"]["stations"] >= 3
        first_hour = datetime.fromtimestamp(start).strftime("%H")  # 19 before the switch, 21 after (2026-11-26)
        assert data["hourly"]["labels"][0] == first_hour and sum(data["hourly"]["counts"]) >= 8
        assert [point["day"] for point in data["trend"]] == [periods.shift(key, -d) for d in (3, 2, 1)]
        report = writer.compose_daily(data, writer.Picker("charts"))
        assert [chart["id"] for chart in report["charts"]] == ["trend", "share", "hourly"]
        assert report["charts_after"] in [title for title, _lines in report["sections"]]
        page = writer.render_html(report)
        assert page.count("<svg") == 3 and writer.CHART_TITLES["hourly"] in page
        assert "<svg" not in writer.render_text(report)
        window = writer.render_html(report, page=False, charts="img", links=True)
        assert "journal-chart:share" in window and "<svg" not in window
        assert re.search(r"href='station:(SP9AAA|SP9NET|SQ9LOR-8)'", window)
        for chart in report["charts"]:
            for dark in (False, True):
                ElementTree.fromstring(charts.chart_svg(chart, charts.theme(dark)))  # well-formed SVG
        month = stats.monthly(periods.month_of(key))
        assert month["days_series"][-1]["day"] == key and month["days_series"][-1]["primary"]
        monthly = writer.compose_monthly(month, writer.Picker("month"))
        assert [chart["id"] for chart in monthly["charts"]] == ["month_days", "calendar"]
        for chart in monthly["charts"]:
            ElementTree.fromstring(charts.chart_svg(chart, charts.theme(False)))
        assert charts.calendar_size("2026-11")[1] > 100
    # Callsigns become links; words, CWOP numbers and paths do not.
    line = writer.linked("SP9ABC-7, SR9WXP i OK0DBF-1 (przez SQ9IGT); LoRa 2 m APRS-IS GW7536 WIDE2-1 SP9XW-FM", "#00f")
    assert {"SP9ABC-7", "SR9WXP", "OK0DBF-1", "SQ9IGT", "SP9XW-FM"} == set(re.findall(r"station:([A-Z0-9-]+)", line))


def test_hidden_callsigns_are_counted_but_never_named(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.aprs_journal import optout, periods, service, stats

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        seed_period(key)
        _collect()
        before = stats.daily(key)
        assert optout.file_path().exists()  # created with its description on the first read
        assert any(item["call"] == "SR9BCN" for item in before["talk"]["too_much"])
        assert before["km"]["top"][0]["call"] == "SP9MOB" and before["anomalies"]["teleports"][0]["call"] == "SP9JMP"
        optout.file_path().write_text(optout.HEADER + "SR9BCN\nSP9MOB-9   # the car only\nsp9jmp\n", encoding="utf-8")
        after = stats.daily(key)
        assert after["totals"] == before["totals"] and after["km"]["total"] == before["km"]["total"]
        assert all(item["call"] != "SR9BCN" for item in after["talk"]["too_much"] + after["talk"]["talkers"])
        assert all(item["call"] != "SP9MOB" for item in after["km"]["top"])  # an SSID hides its callsign's kilometres
        assert all(item["call"] != "SP9JMP" for item in after["anomalies"]["teleports"])
        text = service.generate_daily(key)["text"]
        assert "SR9BCN" not in text and "SP9MOB" not in text and "SP9JMP" not in text


def test_service_status_and_report_listeners() -> None:
    from app.services.aprs_journal import periods, service

    with journal_db():
        key = periods.last_closed_key(datetime.now().timestamp())
        seed_period(key)
        heard: list[tuple[str, str]] = []
        service.add_report_listener(lambda kind, period: heard.append((kind, period)))
        try:
            service.add_report_listener(lambda kind, period: 1 / 0)  # a broken listener never stops the journal
            service.generate_daily(key)
        finally:
            service._LISTENERS.clear()
        assert heard == [("daily", key)]


def test_user_phrases_join_the_bank() -> None:
    from app.services.aprs_journal import service

    with journal_db() as root:
        assert service.load_user_phrases() == {}
        path = root / "dziennik" / "frazy-wlasne.txt"
        path.write_text(path.read_text(encoding="utf-8") + "close: Własne pożegnanie\ntalker: Bez sensu {gdzie}\n",
                        encoding="utf-8")
        assert service.load_user_phrases() == {"close": ["Własne pożegnanie"]}  # a line with unknown fields is skipped


def test_journal_service_thread_starts_and_stops() -> None:
    from app.services.aprs_journal.service import JournalService

    from app.services.aprs_journal import service

    with journal_db():
        journal = JournalService(collect_seconds=0.05, first_delay=0.0)
        journal.start()
        import time

        time.sleep(0.3)
        journal.stop()
        assert journal._thread is None
        assert service.collection_status()["ok"] is not None  # the window's status line: the last round went through
