"""Callsigns the APRS journal never names (the user, 2026-11-25): one per line in data/dziennik/pomijane-znaki.txt.

A callsign without SSID hides all its SSIDs, one with an SSID only that one. Hidden stations still count in the
totals; in a ranking their place goes to the next station, and a line about them alone is left out. The change
applies from the next report (the reports already written stay as they are).
"""

from __future__ import annotations

from pathlib import Path

from app.config import settings

FILE_NAME = "pomijane-znaki.txt"
HEADER = """# Znaki, których Dziennik APRS nie wymienia z nazwy (dalej liczą się w sumach).
# Jeden znak w linii. Znak bez SSID (np. SP9ABC) ukrywa wszystkie jego SSID, znak z SSID (np. SP9ABC-9) tylko ten.
# Linie zaczynające się od # są pomijane; tekst po # w linii to komentarz.
# Zmiana działa od następnego raportu (raporty już zapisane zostają bez zmian).
"""


def file_path() -> Path:
    return Path(settings.data_dir) / "dziennik" / FILE_NAME


def _normalize(call: str) -> str:
    text = str(call or "").strip().upper()
    return text[:-2] if text.endswith("-0") else text


def load() -> frozenset[str]:
    """The hidden callsigns; the file is created (with its description) when it does not exist yet."""
    path = file_path()
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(HEADER, encoding="utf-8")
            return frozenset()
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return frozenset()
    names = set()
    for line in lines:
        text = line.split("#", 1)[0].strip()
        if text:
            names.add(_normalize(text.split()[0]))
    return frozenset(names)


WATCHED_FILE = "obserwowane-znaki.txt"
WATCHED_HEADER = """# Stacje solarne, które Dziennik APRS zawsze podaje w części o akumulatorach (napięcie min–max,
# typoszereg, stan), także gdy wszystko jest w normie albo w dobie nic nie przyszło.
# Jeden znak z SSID w linii (np. SP9ABC-2). Linie zaczynające się od # są pomijane.
# Zmiana działa od następnego raportu.
"""


def watched_path() -> Path:
    return Path(settings.data_dir) / "dziennik" / WATCHED_FILE


def load_watched() -> tuple[str, ...]:
    """The stations always in the battery part of the report (the station's own solar digi), in the file's order;
    the file is created (with its description, empty) when it does not exist yet."""
    path = watched_path()
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(WATCHED_HEADER, encoding="utf-8")
            return ()
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    calls: list[str] = []
    for line in lines:
        text = line.split("#", 1)[0].strip()
        if text:
            call = _normalize(text.split()[0])
            if call not in calls:
                calls.append(call)
    return tuple(calls)


def is_hidden(call: str, names: frozenset[str]) -> bool:
    """A station (with or without SSID) the file hides."""
    if not names or not call:
        return False
    text = _normalize(call)
    return text in names or text.split("-", 1)[0] in names


def is_hidden_base(base: str, names: frozenset[str]) -> bool:
    """A callsign without SSID (e.g. the kilometres per callsign) hidden by itself or by any of its SSIDs."""
    if not names or not base:
        return False
    text = _normalize(base).split("-", 1)[0]
    return any(name.split("-", 1)[0] == text for name in names)
