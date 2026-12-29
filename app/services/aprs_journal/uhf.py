"""APRS on 70 cm FM (432,500 MHz) as a system of its own in the APRS journal (SQ9KFZ, 2026-12-29).

The journal does not hear 432,500 itself: a station counts on 70 cm FM when a 70 cm gateway listed in
data/dziennik/bramki-70cm.txt put its frames into the network. Such a gateway may have a 2 m digipeater that sends
what it hears on 70 cm on 2 m too (SR9KFZ-2 -> SR9KFZ): those copies do not count on 2 m (the user, 2026-12-29).

A mixed gateway hears 70 cm and 2 m (or LoRa) under one callsign (SP9ARL, SP9SKP-10, SP9WPN-11): which band a frame
came on is unknown. Its frames count on 70 cm FM only for a station on 70 cm alone - one a 70 cm gateway heard in
the last days that no other ear heard directly (SQ9ONP, the user: "to będzie chyba najbardziej rzeczywiste").
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import NamedTuple

from app.config import settings

FILE_NAME = "bramki-70cm.txt"
MIXED_WORDS = ("mieszana", "mieszany", "mixed")
HEADER = """# Bramki APRS na 70 cm w FM (432,500 MHz): stacje, których ramki przekazuje do sieci taka bramka, Dziennik APRS
# liczy jako osobny system „70 cm FM”.
# Jeden wpis w linii: znak bramki 70 cm, a po spacji (nieobowiązkowo) znak jej digipeatera na 2 m, który nadaje
# na 2 m to, co bramka odbierze na 70 cm – takie kopie nie liczą się do 2 m.
# Bramka mieszana (70 cm i 2 m albo LoRa pod jednym znakiem): „mieszana ZNAK”. Nie wiadomo, na którym paśmie
# przyszła jej ramka, więc liczy się do 70 cm FM tylko u stacji, którą w ostatnich 30 dniach słyszała bramka
# 70 cm i której nikt inny nie odebrał bezpośrednio. U pozostałych stacji liczy się jak zwykły iGate.
# Linie zaczynające się od # są pomijane; tekst po # w linii to komentarz.
# Zmiana działa od następnego raportu (raporty już zapisane zostają bez zmian).
SR9KFZ-2 SR9KFZ   # Częstochowa (SQ9KFZ, SQ9MPK)
mieszana SP9WPN-11   # RX iGate EPKT (Pyrzowice): 2 m i 70 cm
mieszana SP9ARL      # SDR: 2 m, LoRa i 70 cm
mieszana SP9SKP-10   # RX-only 2 m / 70 cm / LoRa
"""


class Gateways(NamedTuple):
    gateways: frozenset[str]  # 70 cm only
    crossband: frozenset[str]  # their 2 m digipeaters
    mixed: frozenset[str]  # 70 cm and another band under one callsign


NONE = Gateways(frozenset(), frozenset(), frozenset())
_LOCK = threading.Lock()
_CACHE: dict[str, object] = {}


def file_path() -> Path:
    return Path(settings.data_dir) / "dziennik" / FILE_NAME


def _normalize(call: str) -> str:
    text = str(call or "").strip().upper().rstrip("*")
    return text[:-2] if text.endswith("-0") else text


def parse(lines: list[str]) -> Gateways:
    gateways, digis, mixed = set(), set(), set()
    for line in lines:
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        if parts[0].lower() in MIXED_WORDS:
            mixed.update(_normalize(part) for part in parts[1:])
            continue
        gateways.add(_normalize(parts[0]))
        if len(parts) > 1:
            digis.add(_normalize(parts[1]))
    mixed -= gateways
    return Gateways(frozenset(gateways), frozenset(digis - gateways), frozenset(mixed))


def load() -> Gateways:
    """The 70 cm gateways, their 2 m digipeaters and the mixed gateways; the file is created (with SR9KFZ-2 and the
    mixed ones found 2026-12-29) when it does not exist yet."""
    path = file_path()
    with _LOCK:
        try:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(HEADER, encoding="utf-8")
            stamp = (str(path), path.stat().st_mtime_ns)
            if _CACHE.get("stamp") == stamp:
                return _CACHE["value"]  # type: ignore[return-value]
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return NONE
        value = parse(lines)
        _CACHE.update(stamp=stamp, value=value)
        return value


__all__ = ["Gateways", "load", "parse", "file_path", "FILE_NAME"]
