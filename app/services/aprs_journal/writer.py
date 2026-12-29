"""The APRS journal's writer: numbers in, a short report in bullet points out (the user: "tylko myślnikami").

The language half of the local model: Polish number forms, phrase picking without repeats (30 days), a few Silesian
regionalisms per report, comments only where the numbers are worth one. Before anything is kept, every line is
checked: no clock times, no coordinates, no locators (the user: no sensitive data) - a line that fails is dropped.
The one exception (the user, 2026-11-25): a temperature or the strongest gust carries the time of its reading,
"−4,1°C o 6:55" - weather stations stay put, the hour says something about the weather, not about anyone's day.
"""

from __future__ import annotations

import hashlib
import html
import random
import re
from datetime import date, datetime
from typing import Any

from app.services.aprs_journal import periods
from app.services.aprs_journal.phrases import BANNED_STEMS, PHRASES, PLACEHOLDERS

MINUS = "−"
REGIONAL_BUDGET = 3
# The Silesian words of the bank: each at most once per report.
REGIONAL_WORDS = ("pierońsk", "gryfn", "fajrant", "szycht", "god", "kołocz", "geltag", "grub", "familok", "bajtl",
                  "ajnfach", "kaj ", "szczęść", "rolad", "modr", "wiało tak")
COMMENT_BUDGET = 9
TIME_RE = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
HOUR_WORD_RE = re.compile(r"(?i)\bgodz(?:\.|in[aiy]e?\b)|\bo godzinie\b")
# Decimal degrees (4+ decimals; 144,800 is a frequency), the APRS form 5016.00N / 01901.00E, and 50°17'
# (but not −7,4°C).
COORD_RE = re.compile(r"\b\d{1,3}[.,]\d{4,}\b|\b\d{4}[.,]\d{2}[NS]\b|\b\d{5}[.,]\d{2}[EW]\b|\d{1,3}°(?!C)")
LOCATOR_RE = re.compile(r"\b[A-Ra-r]{2}\d{2}[A-Xa-x]{2}\b")
ALLOWED_TIME = f"{periods.REPORT_HOUR}:00"
# The only clock times a line may carry: right after a temperature ("−4,1°C o 6:55"), a gust ("… (51 km/h) o 6:55")
# or the long day label of the monthly summary ("24 listopada 2026 o 23:40") - see `timed` and `reading_day`.
# The validity of a weather warning quoted from the air ("IMGW st.1: ... do 27.11 18:00") - not anyone's activity.
WARNING_TIME_RE = re.compile(r"\b(?:od|do) \d{1,2}\.\d{2}(?:\.\d{2,4})? (?:[01]?\d|2[0-3]):[0-5]\d\b")
WEATHER_TIME_RE = re.compile(r"(°C|km/h\)|\b\d{1,2} (?:" + "|".join(periods.MONTHS_GENITIVE) + r") \d{4}) o "
                             r"(?:1\d|2[0-3]|\d):[0-5]\d\b")

FORMS = {
    "stacja": ("stacja", "stacje", "stacji"),
    "ramka": ("ramka", "ramki", "ramek"),
    "digi": ("digipeater", "digipeatery", "digipeaterów"),
    "igate": ("iGate", "iGate'y", "iGate'ów"),
    "wx": ("stacja pogodowa", "stacje pogodowe", "stacji pogodowych"),
    "wiadomosc": ("wiadomość", "wiadomości", "wiadomości"),
    "biuletyn": ("biuletyn", "biuletyny", "biuletynów"),
    "dzien": ("dzień", "dni", "dni"),
    "minuta": ("minuta", "minuty", "minut"),
    "godzina": ("godzina", "godziny", "godzin"),
    "skok": ("skok", "skoki", "skoków"),
    "powtorka": ("powtórka", "powtórki", "powtórek"),
    "raz": ("raz", "razy", "razy"),
}
# 70 cm FM: stations a 70 cm gateway of bramki-70cm.txt put into the network (SQ9KFZ, 2026-12-29).
SYSTEM_NAMES = {"2m": ("2 m", "na 2 m"), "lora": ("LoRa 70 cm", "na LoRa"), "uhf": ("70 cm FM (432,500)", "na 70 cm FM"),
                "net": ("Internet (APRS-IS)", "w internecie")}
RECORD_NAMES = {
    "stations": "najwięcej stacji w dobie", "frames": "najwięcej ramek w dobie", "km": "najdłuższa trasa (km)",
    "ear": "najwięcej stacji przez jeden iGate", "dx_2m": "najdalszy odbiór na 2 m (km)",
    "dx_lora": "najdalszy odbiór na LoRa (km)", "dx_uhf": "najdalszy odbiór na 70 cm FM (km)", "cold": "najniższa temperatura", "hot": "najwyższa temperatura",
    "gust": "najsilniejszy poryw",
}


# ------------------------------------------------------------------------------------------------ Polish numbers
def plural(n: float, forms: tuple[str, str, str]) -> str:
    value = abs(int(n))
    if value == 1 and float(n) == 1:
        return forms[0]
    if 12 <= value % 100 <= 14:
        return forms[2]
    if 2 <= value % 10 <= 4:
        return forms[1]
    return forms[2]


def num(n: float) -> str:
    """Polish style: a space between thousands from 10 000 up, a comma for decimals."""
    if isinstance(n, float) and not n.is_integer():
        text = f"{n:.1f}".replace(".", ",")
        return text.replace("-", MINUS)
    value = int(round(float(n)))
    sign = MINUS if value < 0 else ""
    digits = str(abs(value))
    if len(digits) > 4:
        groups = []
        while digits:
            groups.insert(0, digits[-3:])
            digits = digits[:-3]
        digits = " ".join(groups)
    return sign + digits


def count(n: float, form: str) -> str:
    return f"{num(n)} {plural(n, FORMS[form])}"


def genitive_stations(n: float) -> str:
    return f"{num(n)} stacji"


def volts(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " V" if abs(value) >= 10 else f"{value:.2f}".replace(".", ",") + " V"


def volts_range(low: float, high: float) -> str:
    """ "3,78–3,81 V" (one value: "3,81 V")."""
    if round(low, 2) == round(high, 2):
        return volts(high)
    digits = 1 if abs(high) >= 10 else 2
    return f"{low:.{digits}f}".replace(".", ",") + "–" + f"{high:.{digits}f}".replace(".", ",") + " V"


# The nominal series of the battery (stats.battery_series) and the state of the user's own solar station.
BATTERY_LABELS = {"liion": "ogniwo 3,7 V", "usb": "zasilanie 5 V", "2s": "pakiet 7,4 V", "12v": "akumulator 12 V",
                  "24v": "akumulator 24 V"}
BATTERY_STATES = {"ok": "w normie", "low": "niski", "stuck": "stały odczyt, czujnik?", "unknown": "bez oceny"}


def battery_label(kind: Any) -> str:
    return BATTERY_LABELS.get(str(kind or ""), "typ nieznany")


def temperature(value: float) -> str:
    return f"{value:.1f}".replace(".", ",").replace("-", MINUS) + "°C"


def gust(ms: float) -> str:
    return f"{ms:.1f}".replace(".", ",") + f" m/s ({int(round(ms * 3.6))} km/h)"


def millimetres(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " mm"


def duration(minutes: float) -> str:
    minutes = int(round(minutes))
    if minutes < 90:
        return count(minutes, "minuta")
    hours = minutes / 60.0
    return f"{hours:.1f}".replace(".", ",") + " h"


def interval(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 120:
        return f"{seconds} s"
    return f"{int(round(seconds / 60))} min"


def percent_change(now: float, before: float) -> str | None:
    if not before:
        return None
    change = round(100.0 * (now - before) / before)
    if change == 0:
        return "bez zmian"
    return f"+{change}%" if change > 0 else f"{MINUS}{abs(change)}%"


def calls_list(calls: list[str], *, limit: int = 6) -> str:
    shown = list(calls[:limit])
    return ", ".join(shown)


# ------------------------------------------------------------------------------------------------ phrase picking
def phrase_id(slot: str, template: str) -> str:
    return hashlib.sha1(f"{slot}|{template}".encode("utf-8")).hexdigest()[:12]


def banned(text: str) -> bool:
    lowered = str(text).lower()
    return any(stem in lowered for stem in BANNED_STEMS)


class Picker:
    """Seeded by the period: the same data gives the same report; fresh phrases first, regionalisms rationed."""

    def __init__(self, seed: str, recent: set[str] | None = None, extra: dict[str, list[str]] | None = None, *,
                 regional_budget: int = REGIONAL_BUDGET, comment_budget: int = COMMENT_BUDGET) -> None:
        self.random = random.Random(seed)
        self.recent = set(recent or ())
        self.extra = extra or {}
        self.used: list[str] = []
        self.regional_left = regional_budget
        self.comments_left = comment_budget
        self.regional_words: set[str] = set()

    def options(self, slot: str) -> list[str]:
        return list(PHRASES.get(slot, [])) + list(self.extra.get(slot, []))

    def pick(self, slot: str, **values: Any) -> str:
        options = self.options(slot)
        if not options:
            return ""
        usable = [t for t in options if not (t.startswith("~") and (self.regional_left <= 0 or
                                                                    self._words(t) & self.regional_words))] or options
        ids = {template: phrase_id(slot, template) for template in usable}
        fresh = [t for t in usable if ids[t] not in self.recent and ids[t] not in self.used]
        pool = fresh or [t for t in usable if ids[t] not in self.used] or usable
        regional = [t for t in pool if t.startswith("~")]
        if regional and self.regional_left > 0 and self.random.random() < 0.45:
            pool = regional
        template = self.random.choice(sorted(pool))
        if template.startswith("~"):
            self.regional_left -= 1
            self.regional_words |= self._words(template)
        self.used.append(ids.get(template, phrase_id(slot, template)))
        try:
            return template.lstrip("~").format(**values)
        except (KeyError, IndexError, ValueError):
            return ""

    @staticmethod
    def _words(template: str) -> set[str]:
        lowered = template.lower() + " "
        return {word for word in REGIONAL_WORDS if word in lowered}

    def comment(self, slot: str, chance: float) -> str:
        if self.comments_left <= 0 or self.random.random() >= chance or not self.options(slot):
            return ""
        self.comments_left -= 1
        return self.pick(slot)

    def choice(self, items: list[Any]) -> Any:
        return self.random.choice(items)

    def shuffle(self, items: list[Any]) -> list[Any]:
        copy = list(items)
        self.random.shuffle(copy)
        return copy


def line(fact: str, comment: str = "") -> str:
    fact = fact.strip()
    if not fact:
        return ""
    return f"{fact} – {comment}" if comment else fact


def _reading_moment(at: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(at or "").replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def timed(text: str, at: Any) -> str:
    """A temperature or gust with the local time of its reading: "−4,1°C o 6:55" (no time known: the value alone)."""
    moment = _reading_moment(at)
    return f"{text} o {moment.hour}:{moment.minute:02d}" if moment else text


def reading_day(at: Any, key: str) -> str:
    """The monthly summary: the calendar day and time of the reading ("24 listopada 2026 o 23:40" - a reading after
    21:00 belongs to the next day's period, so the period key alone would name the wrong day)."""
    moment = _reading_moment(at)
    if moment is None:
        return periods.long_label(key)
    return f"{periods.long_label(moment.date().isoformat())} o {moment.hour}:{moment.minute:02d}"


def privacy_problem(text: str) -> str | None:
    """Why a line may not go into a report (None: it may)."""
    check = WEATHER_TIME_RE.sub(r"\1", str(text).replace(ALLOWED_TIME, ""))
    if "IMGW" in check or "ostrze" in check.lower():
        check = WARNING_TIME_RE.sub("", check)
    if TIME_RE.search(check) or HOUR_WORD_RE.search(check):
        return "time"
    if COORD_RE.search(check):
        return "coordinates"
    if LOCATOR_RE.search(check):
        return "locator"
    return None


# ------------------------------------------------------------------------------------------------ daily
def _trend(totals: dict[str, Any], compare: dict[str, Any], path: tuple[str, ...]) -> tuple[str, float | None]:
    def value(source: dict[str, Any]) -> float | None:
        current: Any = source
        for name in path:
            if not isinstance(current, dict):
                return None
            current = current.get(name)
        return float(current) if isinstance(current, (int, float)) else None

    now = value(totals)
    parts, first_change = [], None
    for name, label_text in (("yesterday", "wczoraj"), ("week", "tydzień temu")):
        before = value(compare.get(name) or {})
        if now is None or before is None:
            continue
        change = percent_change(now, before)
        if change:
            parts.append(f"{label_text} {change}")
            if first_change is None and before:
                first_change = (now - before) / before
    return (f" ({', '.join(parts)})" if parts else ""), first_change


def _opener(picker: Picker, key: str) -> str:
    day = periods.date_of(key)
    special = f"open_{day.month:02d}{day.day:02d}"
    if special in PHRASES:
        return picker.pick(special)
    if picker.random.random() < 0.35:
        return picker.pick(f"open_{day.weekday()}")
    return picker.pick("open")


MULTI_NAMES = {"2m": "2 m", "lora": "LoRa", "uhf": "70 cm FM", "net": "internet"}


def _multi_parts(combos: dict[str, Any]) -> str:
    """ "2 m + LoRa: 6, 2 m + internet: 2, 2 m + LoRa + internet: 1" (pairs first, in the order of the systems).
    Since 70 cm FM came (2026-12-29) there are four systems, so three of them are named, no longer "wszystkie trzy"."""
    from app.services.aprs_journal.stats import SYSTEMS

    def order(combo: str) -> tuple[int, list[int]]:
        names = combo.split("+")
        return len(names), [SYSTEMS.index(name) if name in SYSTEMS else len(SYSTEMS) for name in names]

    parts = []
    for combo in sorted((c for c in combos if combos.get(c)), key=order):
        name = "wszystkie cztery" if len(combo.split("+")) == len(SYSTEMS) else \
            " + ".join(MULTI_NAMES.get(s, s) for s in combo.split("+"))
        parts.append(f"{name}: {num(combos[combo])}")
    return ", ".join(parts)


def _multi_examples(examples: list[dict[str, Any]]) -> str:
    """ ", np. SP9TKN (2 m, LoRa), SQ9ABC (2 m, internet)" - empty without named examples."""
    if not examples:
        return ""
    items = [f"{item['call']} ({', '.join(MULTI_NAMES[s] for s in item['systems'])})" for item in examples]
    return ", np. " + ", ".join(items)


def _traffic(stats: dict[str, Any], picker: Picker) -> list[str]:
    totals, compare = stats.get("totals") or {}, stats.get("compare") or {}
    lines: list[str] = []
    coverage = stats.get("coverage") or {}
    if float(coverage.get("share") or 0) < 0.9:
        lines.append(picker.pick("coverage", gap=f"{num(float(coverage.get('gap_h') or 0))} h"))
    for system in ("2m", "lora", "uhf", "net"):
        part = totals.get(system) or {}
        if not part.get("stations"):
            continue
        trend, change = _trend(totals, compare, (system, "stations"))
        name, location = SYSTEM_NAMES[system]
        fact = picker.pick("sys", sys=name, sys_short=name, sys_loc=location[:1].upper() + location[1:],
                           st=count(part["stations"], "stacja"),
                           st_gen=genitive_stations(part["stations"]), fr=count(part["frames"], "ramka"), trend=trend)
        comment = ""
        if change is not None and change >= 0.2:
            comment = picker.comment("c_up", 0.7)
        elif change is not None and change <= -0.2:
            comment = picker.comment("c_down", 0.7)
        lines.append(line(fact, comment))
    trend, change = _trend(totals, compare, ("stations",))
    comment = picker.comment("c_flat", 0.35) if change is not None and abs(change) < 0.05 else ""
    lines.append(line(picker.pick("total", st=count(totals.get("stations", 0), "stacja"),
                                  st_gen=genitive_stations(totals.get("stations", 0)),
                                  fr=count(totals.get("frames", 0), "ramka"), trend=trend), comment))
    multi = totals.get("multi") or {}
    if multi.get("count"):  # the same callsign in several systems (the user, 2026-11-26)
        lines.append(picker.pick("multi_sys", n=num(multi["count"]), parts=_multi_parts(multi.get("combos") or {}),
                                 examples=_multi_examples(multi.get("examples") or [])))
    two, lora = (totals.get("2m") or {}).get("stations", 0), (totals.get("lora") or {}).get("stations", 0)
    if two and lora:
        if lora > two:
            comment = picker.comment("c_lora_lead", 0.8)
        elif lora >= 0.4 * two:
            comment = picker.comment("c_lora_close", 0.6)
        else:
            comment = picker.comment("c_2m_rules", 0.5)
        lines.append(line(picker.pick("match", a=two, b=lora), comment))
    lines.append(picker.pick("infra", digis=count(totals.get("digis", 0), "digi"),
                             igates=count(totals.get("igates", 0), "igate"), wx=count(totals.get("wx", 0), "wx")))
    from app.services.aprs_journal.stats import NEW_HISTORY

    # Guests only once the journal knows who is local (the regulars need a few weeks of history).
    if totals.get("guests") and int((stats.get("people") or {}).get("history_days") or 0) >= NEW_HISTORY:
        foreign = f", w tym {totals['foreign']} zza granicy" if totals.get("foreign") else ""
        lines.append(line(picker.pick("guests", n=totals["guests"], foreign=foreign), picker.comment("c_guests", 0.4)))
    quiet = stats.get("quiet") or {}
    for system in ("2m", "lora"):
        if quiet.get(system) and float(coverage.get("share") or 0) >= 0.9:
            minutes = quiet[system]
            comment = picker.comment("c_quiet", 0.3) if minutes >= 60 else ""
            lines.append(line(picker.pick("quiet", sys_loc=SYSTEM_NAMES[system][1], dur=duration(minutes)), comment))
    return lines


def _people(stats: dict[str, Any], picker: Picker) -> list[str]:
    people = stats.get("people") or {}
    lines: list[str] = []
    from app.services.aprs_journal.stats import MISSING_HISTORY, NEW_HISTORY

    if int(people.get("history_days") or 0) < NEW_HISTORY:
        lines.append(picker.pick("building", have=int(people.get("history_days") or 0), need=NEW_HISTORY))
    if people.get("new"):
        lines.append(line(picker.pick("new", calls=calls_list(people["new"], limit=8)), picker.comment("c_new", 0.7)))
    if people.get("returns"):
        lines.append(line(picker.pick("returns", calls=calls_list(people["returns"])), picker.comment("c_returns", 0.5)))
    if people.get("missing"):
        items = ", ".join(f"{item['call']} ({count(item['days'], 'dzien')})" for item in people["missing"])
        lines.append(line(picker.pick("missing", calls=items), picker.comment("c_missing", 0.6)))
    if not lines and int(people.get("history_days") or 0) >= MISSING_HISTORY:
        lines.append(picker.pick("people_none"))
    return lines


def _record_values(record: dict[str, Any]) -> tuple[str, str]:
    value, previous = record["value"], record["previous"]
    if record["what"] in ("cold", "hot"):
        return timed(temperature(value), record.get("at")), temperature(previous)
    if record["what"] == "gust":
        return timed(gust(value), record.get("at")), gust(previous)
    return num(value), num(previous)


def _records(stats: dict[str, Any], picker: Picker) -> list[str]:
    lines: list[str] = []
    # Only what no other section says: the journal's all-time records and the longest direct receptions.
    for record in stats.get("records") or []:
        what = RECORD_NAMES.get(record["what"], record["what"])
        value_text, previous_text = _record_values(record)
        lines.append(line(picker.pick("rec_journal", what=what, value=value_text, prev=previous_text),
                          picker.comment("c_record", 0.8)))
    for system, item in sorted((stats.get("dx") or {}).items()):
        lines.append(picker.pick("rec_dx", sys_loc=SYSTEM_NAMES.get(system, (system, system))[1], call=item["call"],
                                 hearer=item["hearer"], km=item["km"]))
    return lines


def _ears(stats: dict[str, Any], picker: Picker) -> list[str]:
    ears = stats.get("ears") or {}
    lines: list[str] = []
    for kind, slot in (("igate", "ear_igate"), ("digi", "ear_digi")):
        for index, item in enumerate(ears.get(kind) or []):
            comment = picker.comment("c_ear", 0.3) if index == 0 else ""
            lines.append(line(picker.pick(slot, call=item["call"], st=count(item["stations"], "stacja"),
                                          st_gen=genitive_stations(item["stations"])), comment))
    return lines


def _km(stats: dict[str, Any], picker: Picker) -> list[str]:
    km = stats.get("km") or {}
    lines: list[str] = []
    for index, item in enumerate(km.get("top") or []):
        comment = ""
        if index == 0:
            slot = "c_km_big" if item["km"] >= 300 else "c_km_mid" if item["km"] >= 80 else "c_km_small"
            comment = picker.comment(slot, 0.5)
        lines.append(line(picker.pick("km_line", call=item["call"], km=num(item["km"])), comment))
    if km.get("stations"):
        lines.append(picker.pick("km_total", km=num(km.get("total", 0)), st=count(km["stations"], "stacja")))
    return lines


def _talk(stats: dict[str, Any], picker: Picker) -> list[str]:
    talk = stats.get("talk") or {}
    lines: list[str] = []
    talkers = talk.get("talkers") or []
    if talkers:
        lines.append(line(picker.pick("talker", call=talkers[0]["call"], fr=count(talkers[0]["frames"], "ramka")),
                          picker.comment("c_talker", 0.35)))
        if len(talkers) > 1:
            items = ", ".join(f"{item['call']} ({count(item['frames'], 'ramka')})" for item in talkers[1:])
            lines.append(picker.pick("podium", items=items))
    too_much = talk.get("too_much") or []
    for index, item in enumerate(too_much):
        why_slot = f"why_{item.get('why')}"
        why = picker.pick(why_slot, every=interval(float(item.get("every_s") or 0)), gap=interval(float(item.get("gap_s") or 0)),
                          n=item.get("repeats", 0), reps=count(item.get("repeats", 0), "powtorka"),
                          x=num(float(item.get("x") or 0)))
        if item.get("x") and item.get("why") != "x_normal":
            why += f", {num(float(item['x']))}× więcej niż zwykle"
        comment = picker.comment("c_too_much", 0.5) if index == 0 else ""
        lines.append(line(picker.pick("too_much", call=item["call"], fr=count(item["frames"], "ramka"), why=why), comment))
    if not too_much and talkers:
        if picker.random.random() < 0.5:
            lines.append(picker.pick("too_much_none"))
    rare = talk.get("rare") or {}
    if rare.get("count"):
        more = f" i {rare['count'] - len(rare.get('calls') or [])} innych" if rare["count"] > len(rare.get("calls") or []) else ""
        lines.append(line(picker.pick("rare", calls=calls_list(rare.get("calls") or []), more=more),
                          picker.comment("c_rare", 0.35)))
    return lines


def _with_role(item: dict[str, Any]) -> str:
    return f"{item['call']} ({item['role']})" if item.get("role") else str(item["call"])


def _eta(item: dict[str, Any]) -> str:
    if not item.get("eta"):
        return ""
    return f", w tym tempie za ok. {count(item['eta'], 'dzien')} zejdzie poniżej {volts(item['limit'])}"


def _frost_note(item: dict[str, Any]) -> str:
    return " (mróz, odczyt może być zaniżony)" if item.get("frost") else ""


def _power(stats: dict[str, Any], picker: Picker) -> list[str]:
    battery = stats.get("battery") or {}
    lines: list[str] = []
    watched = battery.get("watched") or []
    for item in watched:  # the user's own solar station: always, first (2026-11-25)
        if item.get("state") == "none":
            lines.append(picker.pick("bat_own_none", call=item["call"]))
        else:
            lines.append(picker.pick("bat_own", call=item["call"], range=volts_range(item["vmin"], item["vmax"]),
                                     kind=battery_label(item.get("kind")), state=BATTERY_STATES.get(item["state"], "")))
    if not battery.get("count"):
        return lines
    month = periods.date_of(stats.get("period") or date.today().isoformat()).month
    for index, item in enumerate(battery.get("low") or []):
        # the nominal series in the line: 3 V is fine for nothing, 11,5 V is low for a 12 V battery (2026-11-25)
        note = f" ({battery_label(item.get('kind'))}{', solar' if item.get('solar') else ''} – niski)"
        comment = picker.comment("c_bat_low", 0.6) if index == 0 else ""
        lines.append(line(picker.pick("bat_low", call=item["call"], v=volts(item["v"]), note=note), comment))
    for item in battery.get("stuck") or []:
        lines.append(picker.pick("bat_stuck", call=item["call"], v=volts(item["v"]),
                                 kind=battery_label(item.get("kind"))))
    for item in battery.get("trend") or []:
        lines.append(picker.pick("bat_trend", call=_with_role(item), first=volts(item["first"]), last=volts(item["last"]),
                                 days=count(item["days"], "dzien"), eta=_eta(item), frost=_frost_note(item)))
    for item in battery.get("drops") or []:
        lines.append(picker.pick("bat_drop", call=item["call"], vmin=volts(item["vmin"]), vmax=volts(item["vmax"])))
    if not battery.get("low") and not any(item.get("state") == "low" for item in watched):
        lines.append(picker.pick("bat_ok", n=count(battery["count"], "stacja")))
    if battery.get("solar"):
        slot = "c_solar_winter" if month in (11, 12, 1, 2) else "c_solar_summer" if month in (5, 6, 7, 8) else ""
        comment = picker.comment(slot, 0.5) if slot else ""
        lines.append(line(picker.pick("bat_count", n=count(battery["count"], "stacja"), solar=battery["solar"]), comment))
    return lines


def _weather(stats: dict[str, Any], picker: Picker) -> list[str]:
    weather = stats.get("weather") or {}
    if not weather.get("stations"):
        return []
    lines: list[str] = []
    if weather.get("avg"):  # the mean temperature of the day (the user, 2026-11-26)
        lines.append(picker.pick("wx_avg", t=temperature(float(weather["avg"]["t"])),
                                 n=count(weather["avg"]["stations"], "stacja")))
    if weather.get("cold"):
        t = float(weather["cold"]["t"])
        slot = "c_cold" if t <= -10 else "c_frost" if t <= 0 else ""
        lines.append(line(picker.pick("wx_cold", call=weather["cold"]["call"],
                                      t=timed(temperature(t), weather["cold"].get("at"))),
                          picker.comment(slot, 0.5) if slot else ""))
    if weather.get("hot"):
        t = float(weather["hot"]["t"])
        slot = "c_hot" if t >= 30 else "c_warm" if t >= 22 else ""
        lines.append(line(picker.pick("wx_hot", call=weather["hot"]["call"],
                                      t=timed(temperature(t), weather["hot"].get("at"))),
                          picker.comment(slot, 0.5) if slot else ""))
    if weather.get("gust") and float(weather["gust"]["ms"]) >= 1:
        ms = float(weather["gust"]["ms"])
        lines.append(line(picker.pick("wx_gust", call=weather["gust"]["call"],
                                      g=timed(gust(ms), weather["gust"].get("at"))),
                          picker.comment("c_wind", 0.6) if ms >= 15 else ""))
    if weather.get("rain"):
        mm = float(weather["rain"]["mm"])
        lines.append(line(picker.pick("wx_rain", call=weather["rain"]["call"], mm=millimetres(mm)),
                          picker.comment("c_rain", 0.5) if mm >= 10 else ""))
    lines.extend(_snow_lines(weather.get("snow") or {}, picker))
    lines.extend(_warning_lines(weather.get("warnings") or [], picker))
    lines.append(picker.pick("wx_count", n=count(weather["stations"], "wx")))
    return lines


def _signed_volts(value: float) -> str:
    return f"{value:+.2f}".replace(".", ",").replace("-", MINUS) + " V"


def _warning_lines(warnings: list[dict[str, Any]], picker: Picker) -> list[str]:
    """The other weather warnings heard on the air, one line each (the user, 2026-11-29)."""
    lines = []
    for item in warnings:
        who = ", ".join(item.get("from") or [])
        if item.get("via"):
            who = (who + " przez " if who else "przez ") + ", ".join(item["via"])
        lines.append(picker.pick("wx_warn", texts=f"„{item['text']}”", who=who or "w eterze",
                                 n=count(int(item.get("n") or 0), "raz")))
    return lines


def _snow_lines(snow: dict[str, Any], picker: Picker) -> list[str]:
    """Snow and frost on the air (the user, 2026-11-28)."""
    lines: list[str] = []
    warning = snow.get("warning")
    if warning and warning.get("texts"):
        who = ", ".join(warning.get("from") or [])
        if warning.get("via"):
            who = (who + " przez " if who else "przez ") + ", ".join(warning["via"])
        texts = ", ".join(f"„{text}”" for text in warning["texts"])
        lines.append(picker.pick("wx_snow" if snow.get("fell") else "wx_snow_warn", texts=texts,
                                 who=who or "w eterze", n=count(int(warning.get("n") or 0), "raz")))
    elif snow.get("conditions"):
        lines.append(picker.pick("wx_snow_cond", h=count(int(snow.get("hours") or 0), "godzina")))
    gauges = snow.get("gauges") or {}
    if int(gauges.get("stations") or 0) >= 3 and gauges.get("dry", 0) >= 0.75 * gauges["stations"]:
        lines.append(picker.pick("wx_gauges", dry=num(gauges["dry"]), n=num(gauges["stations"])))
    if snow.get("frozen"):
        items = ", ".join(f"{item['call']} (od {item['since'][8:10]}.{item['since'][5:7]})" for item in snow["frozen"])
        lines.append(picker.pick("wx_frozen", items=items))
    if snow.get("solar"):
        items = ", ".join(f"{item['call']} (w dzień {_signed_volts(item['rise'])}, zwykle {_signed_volts(item['typical'])})"
                          for item in snow["solar"])
        lines.append(picker.pick("wx_solar", items=items))
    return lines


def _anomalies(stats: dict[str, Any], picker: Picker) -> list[str]:
    anomalies = stats.get("anomalies") or {}
    weather = stats.get("weather") or {}
    lines: list[str] = []
    if anomalies.get("teleports"):
        items = ", ".join(f"{item['call']} ({num(item['km'])} km)" for item in anomalies["teleports"])
        lines.append(line(picker.pick("an_teleport", items=items), picker.comment("c_teleport", 0.5)))
    if anomalies.get("corrupted"):
        items = "; ".join(f"{calls_list(item['calls'])} ({'przez ' + item['via'] if item['via'] else 'z internetu'})"
                          for item in anomalies["corrupted"])
        lines.append(line(picker.pick("an_corrupt", items=items), picker.comment("c_corrupt", 0.4)))
    if anomalies.get("dual"):
        lines.append(line(picker.pick("an_dual", calls=calls_list(anomalies["dual"])), picker.comment("c_dual", 0.5)))
    if anomalies.get("two_devices"):  # 2026-11-26: two programs taking turns under one callsign
        lines.append(picker.pick("an_twodev", calls=calls_list(anomalies["two_devices"])))
    if anomalies.get("far_position"):  # 2026-11-27: heard directly, a position thousands of km away
        items = "; ".join(f"{item['call']} – słyszany bezpośrednio, a podaje pozycję {num(item['km'])} km dalej"
                          for item in anomalies["far_position"])
        lines.append(picker.pick("an_far", items=items))
    if anomalies.get("no_callsign"):  # 2026-11-27: on the air without a proper callsign
        lines.append(picker.pick("an_nocall", calls=calls_list(anomalies["no_callsign"])))
    if anomalies.get("bad_format"):  # 2026-11-26: minutes of 60 or more
        verb = "pokazuje się" if len(anomalies["bad_format"]) == 1 else "pokazują się"
        lines.append(picker.pick("an_badfmt", calls=calls_list(anomalies["bad_format"]), verb=verb))
    if anomalies.get("bad_positions"):
        lines.append(picker.pick("an_bad", calls=calls_list(anomalies["bad_positions"])))
    if anomalies.get("no_fix"):  # 2026-11-26: 0/0 from a GPS without a fix, apart from broken positions
        lines.append(picker.pick("an_nofix", calls=calls_list(anomalies["no_fix"])))
    if anomalies.get("fixed_moving"):
        lines.append(line(picker.pick("an_fixed_moving", calls=calls_list(anomalies["fixed_moving"])),
                          picker.comment("c_fixed_moving", 0.4)))
    if anomalies.get("clocks"):
        lines.append(line(picker.pick("an_clock", calls=calls_list(anomalies["clocks"])), picker.comment("c_clock", 0.4)))
    if weather.get("stuck"):
        lines.append(picker.pick("an_stuck", calls=calls_list(weather["stuck"])))
    if weather.get("crazy"):
        lines.append(picker.pick("an_crazy", calls=calls_list(weather["crazy"])))
    if weather.get("indoor"):
        items = ", ".join(
            f"{item['call']} (o {num(item['diff'])}°C cieplej niż sąsiedzi"
            + (f", wilgotność {num(item['rh'])}% przy {num(item['rh_around'])}%" if item.get("rh") is not None else "")
            + ")" for item in weather["indoor"])
        lines.append(line(picker.pick("an_indoor", items=items), picker.comment("c_indoor", 0.4)))
    for in_sun in (True, False):  # readings 8 C or more above the stations around: not counted (2026-12-01)
        found = [item for item in weather.get("sunny") or [] if bool(item.get("sun", True)) == in_sun]
        if found:
            items = ", ".join(f"{item['call']} (do {temperature(float(item['excess']))} cieplej niż sąsiedzi)"
                              for item in found)
            lines.append(line(picker.pick("an_sunny" if in_sun else "an_warm_odd", items=items),
                              picker.comment("c_sunny", 0.5) if in_sun else ""))
    if anomalies.get("long_paths"):
        items = ", ".join(f"{item['call']} ({count(item['hops'], 'skok')})" for item in anomalies["long_paths"])
        more = int(anomalies.get("long_paths_count") or 0) - len(anomalies["long_paths"])
        if more > 0:
            items += f" i {more} innych"
        lines.append(line(picker.pick("an_paths", items=items), picker.comment("c_paths", 0.5)))
    if anomalies.get("is_to_rf_raw"):
        items = ", ".join(_plain_gateway(item) for item in anomalies["is_to_rf_raw"])
        lines.append(line(picker.pick("an_israw", items=items), picker.comment("c_israw", 0.5)))
    if anomalies.get("is_to_rf"):
        items = ", ".join(f"{item['call']} ({count(item['frames'], 'ramka')})" for item in anomalies["is_to_rf"])
        more = int(anomalies.get("is_to_rf_count") or 0) - len(anomalies["is_to_rf"])
        if more > 0:
            items += f" i {more} innych"
        lines.append(line(picker.pick("an_is2rf", items=items), picker.comment("c_is2rf", 0.4)))
    if anomalies.get("unparsed"):
        lines.append(picker.pick("an_unparsed", n=num(anomalies["unparsed"])))
    if not lines:
        lines.append(picker.pick("an_none"))
    return lines


def _plain_gateway(item: dict[str, Any]) -> str:
    """SP9UOB-15 (32 ramki od 5 nadawców, m.in. WTSAPP, OTA, WXBOT)"""
    senders = int(item.get("senders") or 0)
    text = f"{item['call']} ({count(item['frames'], 'ramka')}"
    if senders:
        text += f" od {num(senders)} {'nadawcy' if senders == 1 else 'nadawców'}"
    if item.get("top"):
        text += ", m.in. " + ", ".join(item["top"])
    return text + ")"


def _devices(stats: dict[str, Any], picker: Picker) -> list[str]:
    devices = stats.get("devices") or {}
    lines: list[str] = []
    if devices.get("top"):
        items = ", ".join(f"{item['name']} ({count(item['stations'], 'stacja')})" for item in devices["top"])
        lines.append(line(picker.pick("dev_top", items=items), picker.comment("c_dev", 0.25)))
    if devices.get("lora_share") is not None:
        lines.append(picker.pick("dev_lora", pct=devices["lora_share"]))
    return lines


def _messages(stats: dict[str, Any], picker: Picker) -> list[str]:
    messages = stats.get("messages") or {}
    lines: list[str] = []
    if messages.get("count"):
        senders = messages.get("senders") or 0
        senders_text = f"{num(senders)} {'nadawcy' if senders == 1 else 'nadawców'}"
        lines.append(picker.pick("msg", msgs=count(messages["count"], "wiadomosc"), senders=senders_text, count=senders,
                                 n=num(messages["count"])))
    elif picker.random.random() < 0.5:
        lines.append(picker.pick("msg_none"))
    if messages.get("bulletins"):
        lines.append(picker.pick("bln", n=num(messages["bulletins"]), bln=count(messages["bulletins"], "biuletyn")))
    if messages.get("gateways"):
        items = ", ".join(f"{item['call']} ({count(item['frames'], 'ramka')})" for item in messages["gateways"])
        more = int(messages.get("gateways_count") or 0) - len(messages["gateways"])
        if more > 0:
            items += f" i {more} innych"
        lines.append(picker.pick("msg_gw", items=items))
    return lines


LEAD_CHANGE = 0.2  # stations or frames this much up or down against yesterday or a week ago
LEAD_CORRUPT_FRAMES = 3
LEAD_WIND_MS = 15.0
LEAD_WIND_STATIONS = 3  # wind is a topic when this many stations had such gusts, not one mountain top (2026-12-04)
LEAD_FROST_C = -10.0


def _stations_of(totals: dict[str, Any], system: str) -> int | None:
    part = totals.get(system)
    value = part.get("stations") if isinstance(part, dict) else None
    return int(value) if isinstance(value, (int, float)) else None


LEAD_DX_KM = 150  # a direct reception this far is a topic
LEAD_ROUTE_KM = 200  # ... and a mobile station's route this long
LEAD_TEMP_C = 5.0  # the mean of the day this much warmer or colder than yesterday
LEAD_REPEATS = 100  # identical frames again and again: the talker topic names the station that repeats
LEAD_SLOT_KIND = {"lead_record": "record", "lead_battery": "battery", "lead_up": "traffic", "lead_down": "traffic",
                  "lead_lora_ahead": "leader", "lead_2m_ahead": "leader", "lead_corrupt": "corrupt",
                  "lead_dual": "dual", "lead_snow": "snow", "lead_imgw": "imgw", "lead_wind": "wind",
                  "lead_frost": "frost", "lead_warm": "temp", "lead_cold": "temp", "lead_dx": "dx",
                  "lead_route": "route", "lead_talker": "talker", "lead_repeats": "talker", "lead_calm": "calm"}
# The topic of a record, for the rotation (2026-12-04: a gust record on 02.12 and wind again on 03.12).
RECORD_KIND = {"stations": "traffic", "frames": "traffic", "km": "route", "dx_2m": "dx", "dx_lora": "dx", "dx_uhf": "dx",
               "cold": "frost", "hot": "temp", "gust": "wind"}
WARNING_LEVEL_RE = re.compile(r"(?i)\bst(?:\.|opie[nń]|opnia)?\s*([1-3])\b")


def lead_kind_of(text: str) -> str:
    """The kind of an older report's topic (written before the kinds were stored), by the start of its phrase."""
    for slot, kind in LEAD_SLOT_KIND.items():
        for template in PHRASES.get(slot, []):
            head = template.lstrip("~").split("{", 1)[0].strip()
            if len(head) >= 6 and str(text).startswith(head):
                return kind
    return ""


def record_kind_of(text: str) -> str:
    """The topic a record of an older report was about, by the record's name in its text ("record" if none)."""
    for what, name in RECORD_NAMES.items():
        if name in str(text):
            return RECORD_KIND.get(what, "record")
    return "record"


def warning_level(text: str) -> int:
    match = WARNING_LEVEL_RE.search(str(text or ""))
    return int(match.group(1)) if match else 1


def _lead_candidates(stats: dict[str, Any], picker: Picker) -> list[tuple[str, bool, Any]]:
    """Every topic the day offers, most important first: (kind, never skipped, how to write it)."""
    totals, compare = stats.get("totals") or {}, stats.get("compare") or {}
    anomalies, weather = stats.get("anomalies") or {}, stats.get("weather") or {}
    found: list[tuple[str, bool, Any]] = []
    for record in (stats.get("records") or [])[:1]:
        value_text, previous_text = _record_values(record)
        found.append((RECORD_KIND.get(record["what"], "record"), True, lambda r=record, v=value_text, p=previous_text: picker.pick(
            "lead_record", what=RECORD_NAMES.get(r["what"], r["what"]), value=v, prev=p)))
    infrastructure = [item for item in (stats.get("battery") or {}).get("trend") or [] if item.get("role")]
    if infrastructure:
        found.append(("battery", False, lambda item=infrastructure[0]: picker.pick(
            "lead_battery", call=_with_role(item), first=volts(item["first"]), last=volts(item["last"]))))
    snow = weather.get("snow") or {}
    if snow.get("fell"):  # before the wind and the frost (the user, 2026-11-28)
        found.append(("snow", True, lambda: picker.pick("lead_snow", h=count(int(snow.get("hours") or 0), "godzina"))))
    texts = list(((snow.get("warning") or {}).get("texts") or []) if not snow.get("fell") else [])
    texts += [str(item.get("text") or "") for item in weather.get("warnings") or []]
    texts = [text for text in texts if text]
    serious = [text for text in texts if warning_level(text) >= 2]
    if serious:
        found.append(("imgw", True, lambda: picker.pick("lead_imgw", text=f"„{serious[0]}”")))
    best = None
    for metric, form in (("stations", "stacja"), ("frames", "ramka")):
        now = totals.get(metric)
        for when, label_text in (("yesterday", "względem wczoraj"), ("week", "względem tygodnia wcześniej")):
            before = (compare.get(when) or {}).get(metric)
            if not isinstance(now, (int, float)) or not isinstance(before, (int, float)) or not before:
                continue
            change = (now - before) / before
            if abs(change) >= LEAD_CHANGE and (best is None or abs(change) > abs(best[0])):
                best = (change, count(now, form), percent_change(now, before), label_text)
    if best is not None:
        found.append(("traffic", False, lambda: picker.pick("lead_up" if best[0] > 0 else "lead_down", what=best[1],
                                                           change=best[2], when=best[3])))
    yesterday = compare.get("yesterday") or {}
    lora_now, two_now = _stations_of(totals, "lora"), _stations_of(totals, "2m")
    lora_then, two_then = _stations_of(yesterday, "lora"), _stations_of(yesterday, "2m")
    if lora_now is not None and two_now is not None and lora_then is not None and two_then is not None:
        if lora_now > two_now and lora_then <= two_then:
            found.append(("leader", False, lambda: picker.pick("lead_lora_ahead", a=num(lora_now), b=num(two_now))))
        elif two_now > lora_now and two_then <= lora_then:
            found.append(("leader", False, lambda: picker.pick("lead_2m_ahead", a=num(two_now), b=num(lora_now))))
    corrupted = [item for item in anomalies.get("corrupted") or []
                 if item.get("via") and int(item.get("frames") or 0) >= LEAD_CORRUPT_FRAMES]
    if corrupted:
        found.append(("corrupt", False, lambda item=corrupted[0]: picker.pick("lead_corrupt", via=item["via"],
                                                                             n=count(item["frames"], "ramka"))))
    if anomalies.get("dual"):
        found.append(("dual", False, lambda: picker.pick("lead_dual", calls=calls_list(anomalies["dual"]))))
    windy = weather.get("windy")  # None: a report from before 2026-12-04 (the gust alone decided)
    if weather.get("gust") and float(weather["gust"]["ms"]) >= LEAD_WIND_MS \
            and (windy is None or len(windy) >= LEAD_WIND_STATIONS):
        found.append(("wind", False, lambda: picker.pick(
            "lead_wind", g=timed(gust(float(weather["gust"]["ms"])), weather["gust"].get("at")),
            call=weather["gust"]["call"])))
    if weather.get("cold") and float(weather["cold"]["t"]) <= LEAD_FROST_C:
        found.append(("frost", False, lambda: picker.pick(
            "lead_frost", t=timed(temperature(float(weather["cold"]["t"])), weather["cold"].get("at")),
            call=weather["cold"]["call"])))
    if texts and not serious:
        found.append(("imgw", False, lambda: picker.pick("lead_imgw", text=f"„{texts[0]}”")))
    avg, avg_prev = (weather.get("avg") or {}).get("t"), stats.get("avg_prev")
    if avg is not None and avg_prev is not None and abs(float(avg) - float(avg_prev)) >= LEAD_TEMP_C:
        difference = float(avg) - float(avg_prev)
        found.append(("temp", False, lambda: picker.pick("lead_warm" if difference > 0 else "lead_cold",
                                                        t=temperature(float(avg)), d=temperature(abs(difference)))))
    far = max(((system, item) for system, item in (stats.get("dx") or {}).items()), key=lambda pair: pair[1]["km"],
              default=None)
    if far and int(far[1]["km"]) >= LEAD_DX_KM:
        found.append(("dx", False, lambda system=far[0], item=far[1]: picker.pick(
            "lead_dx", call=item["call"], hearer=item["hearer"], km=num(item["km"]),
            sys=SYSTEM_NAMES.get(system, (system, system))[1])))
    route = ((stats.get("km") or {}).get("top") or [None])[0]
    if route and int(route["km"]) >= LEAD_ROUTE_KM:
        found.append(("route", False, lambda route=route: picker.pick("lead_route", call=route["call"],
                                                                     km=num(route["km"]))))
    talk = stats.get("talk") or {}
    repeating = [item for item in talk.get("too_much") or [] if int(item.get("repeats") or 0) >= LEAD_REPEATS]
    if repeating:
        found.append(("talker", False, lambda item=max(repeating, key=lambda entry: int(entry.get("repeats") or 0)):
                      picker.pick("lead_repeats", call=item["call"], reps=count(int(item["repeats"]), "powtorka"))))
    elif talk.get("talkers"):
        found.append(("talker", False, lambda top=talk["talkers"][0]: picker.pick(
            "lead_talker", call=top["call"], fr=count(top["frames"], "ramka"))))
    return found


def _lead(stats: dict[str, Any], picker: Picker) -> tuple[list[str], str]:
    """The topic of the day (the user, 2026-11-25): the fact that stands out most, in an order of importance - and a
    topic that changes (2026-12-01: four days of wind in a row): a kind used in one of the last 2 reports gives way
    to the next one, except a record, snow and a serious IMGW warning. Nothing new: the rule loosens to yesterday only,
    then to anything. The fact stays in its own section too. A record counts as its subject (2026-12-04: a gust record
    one day, wind the next): a gust record blocks wind the next 2 days."""
    recent = []
    for item in stats.get("lead_recent") or []:
        kind = str(item.get("kind") or lead_kind_of(item.get("text") or ""))
        recent.append(record_kind_of(item.get("text") or "") if kind == "record" else kind)
    candidates = _lead_candidates(stats, picker)
    for blocked in (set(recent[:2]), set(recent[:1]), set()):
        blocked.discard("")
        for kind, always, write in candidates:
            if always or kind not in blocked:
                return [write()], kind
    return [picker.pick("lead_calm")], "calm"


def _clean(sections: list[tuple[str, list[str]]]) -> tuple[list[tuple[str, list[str]]], int]:
    """Drop the lines that break the privacy rules or the neutral tone; drop the sections left empty."""
    dropped = 0
    result = []
    for title, lines in sections:
        kept = []
        for text in lines:
            if not text:
                continue
            if privacy_problem(text) or banned(text):
                dropped += 1
                continue
            kept.append(text)
        if kept:
            result.append((title, kept))
    return result, dropped


def compose_daily(stats: dict[str, Any], picker: Picker) -> dict[str, Any]:
    """The report: the topic of the day, then every section (one list - the summary + details of 2026-12-01 removed
    by the user on 2026-12-02); the topic's kind is kept for the rotation."""
    key = stats["period"]
    lead_lines, lead_kind = _lead(stats, picker)
    lead = ("t_lead", lead_lines)
    traffic = ("t_traffic", _traffic(stats, picker))
    first_group = picker.shuffle([("t_people", _people(stats, picker)), ("t_records", _records(stats, picker)),
                                  ("t_ears", _ears(stats, picker))])
    second_group = picker.shuffle([("t_km", _km(stats, picker)), ("t_talk", _talk(stats, picker)),
                                   ("t_power", _power(stats, picker)), ("t_weather", _weather(stats, picker))])
    tail = [("t_anomalies", _anomalies(stats, picker)), ("t_devices", _devices(stats, picker)),
            ("t_messages", _messages(stats, picker))]
    titled = [(slot, picker.pick(slot), lines) for slot, lines in [lead, traffic, *first_group, *second_group, *tail]
              if lines]
    traffic_title = next((title for slot, title, _lines in titled if slot == "t_traffic"), "")
    sections, dropped = _clean([(title, lines) for _slot, title, lines in titled])
    hours = float(stats.get("hours") or 24)
    why = "raport przesunięty na 21:00" if key == periods.HOUR_SWITCH_KEY else "zmiana czasu"  # 2026-11-26: 19 -> 21
    subtitle = f"Doba {periods.label(key)}" + (f" ({num(hours)} h – {why})" if abs(hours - 24) > 0.1 else "")
    opener, closer = _opener(picker, key), picker.pick("close")
    return {"title": "Dziennik APRS · Śląsk", "subtitle": subtitle, "opener": opener if not banned(opener) else "",
            "sections": sections, "closer": closer if not banned(closer) else "", "dropped": dropped,
            "charts": _daily_charts(stats), "charts_after": traffic_title, "lead_kind": lead_kind}


# ------------------------------------------------------------------------------------------------ charts
CHART_TITLES = {
    "trend": "Stacje dziennie: 2 m, LoRa i 70 cm FM (doby słuchane w pełni)",
    "share": "Gdzie dziś nadają stacje (każda raz, według głównego systemu)",
    "hourly": "Ruch w ciągu doby: ramki w każdej godzinie (cała sieć)",
    "month_days": "Stacje dzień po dniu",
    "calendar": "Kalendarz aktywności: liczba stacji w dobie",
}
TREND_MIN_POINTS = 3


def _daily_charts(stats: dict[str, Any]) -> list[dict[str, Any]]:
    """The charts of the daily report (the user, 2026-11-25), only those with something to show."""
    charts = []
    trend = stats.get("trend") or []
    if len(trend) >= TREND_MIN_POINTS:
        charts.append({"id": "trend", "title": CHART_TITLES["trend"], "data": trend})
    primary = (stats.get("totals") or {}).get("primary") or {}
    if sum(int(value or 0) for value in primary.values()) > 0:
        charts.append({"id": "share", "title": CHART_TITLES["share"], "data": primary})
    hourly = stats.get("hourly")
    if hourly and sum(int(value) for value in hourly.get("counts") or []) > 0:
        charts.append({"id": "hourly", "title": CHART_TITLES["hourly"], "data": hourly})
    return charts


# ------------------------------------------------------------------------------------------------ monthly
def compose_monthly(stats: dict[str, Any], picker: Picker) -> dict[str, Any]:
    month = stats["month"]
    sections: list[tuple[str, list[str]]] = []
    totals = stats.get("totals") or {}
    if totals:
        lines = []
        for system in ("2m", "lora", "uhf", "net"):
            part = totals.get(system) or {}
            if part.get("stations"):
                lines.append(picker.pick("m_sys", sys=SYSTEM_NAMES[system][0], st=count(part["stations"], "stacja"),
                                         fr=count(part["frames"], "ramka")))
        lines.append(picker.pick("m_total", st=count(totals.get("stations", 0), "stacja"), avg=num(totals.get("per_day", 0))))
        traffic_title = picker.pick("tm_traffic")
        previous = stats.get("previous") or {}
        if previous.get("stations"):
            d_st = percent_change(totals.get("stations", 0), previous["stations"]) or "bez zmian"
            d_fr = percent_change(totals.get("frames", 0), previous.get("frames") or 0) or "bez zmian"
            lines.append(picker.pick("m_prev", d_st=d_st, d_fr=d_fr))
        busiest = stats.get("busiest") or {}
        if busiest.get("day"):
            lines.append(picker.pick("m_busiest", day=periods.long_label(busiest["day"]),
                                     st=count(busiest["stations"], "stacja")))
        sections.append((traffic_title, lines))
    if stats.get("talkers"):
        sections.append((picker.pick("tm_top"), [picker.pick("m_talker", rank=index + 1, call=item["call"],
                                                             fr=count(item["frames"], "ramka"))
                                                 for index, item in enumerate(stats["talkers"])]))
    km = stats.get("km") or {}
    if km.get("top"):
        lines = [picker.pick("m_km", call=item["call"], km=num(item["km"])) for item in km["top"]]
        lines.append(picker.pick("m_km_total", km=num(km.get("total", 0))))
        sections.append((picker.pick("tm_km"), lines))
    ears = stats.get("ears") or {}
    ear_lines = [picker.pick("ear_igate", call=item["call"], st=count(item["stations"], "stacja"),
                             st_gen=genitive_stations(item["stations"])) for item in ears.get("igate") or []]
    ear_lines += [picker.pick("ear_digi", call=item["call"], st=count(item["stations"], "stacja"),
                              st_gen=genitive_stations(item["stations"])) for item in ears.get("digi") or []]
    if ear_lines:
        sections.append((picker.pick("tm_ears"), ear_lines))
    if stats.get("new"):
        sections.append((picker.pick("tm_people"), [picker.pick("m_new", calls=calls_list(stats["new"], limit=12))]))
    records = []
    weather = stats.get("weather") or {}
    if weather.get("avg"):  # the mean of the days' mean temperatures (the user, 2026-11-26)
        records.append(picker.pick("m_avg", t=temperature(float(weather["avg"]["t"])),
                                   days=count(weather["avg"]["days"], "dzien")))
    if weather.get("cold"):
        records.append(picker.pick("m_cold", call=weather["cold"]["call"], t=temperature(weather["cold"]["t"]),
                                   day=reading_day(weather["cold"].get("at"), weather["cold"]["day"])))
    if weather.get("hot"):
        records.append(picker.pick("m_hot", call=weather["hot"]["call"], t=temperature(weather["hot"]["t"]),
                                   day=reading_day(weather["hot"].get("at"), weather["hot"]["day"])))
    if weather.get("gust"):
        records.append(picker.pick("m_gust", call=weather["gust"]["call"], g=gust(weather["gust"]["ms"]),
                                   day=reading_day(weather["gust"].get("at"), weather["gust"]["day"])))
    if weather.get("rain"):
        records.append(picker.pick("m_rain", call=weather["rain"]["call"], mm=millimetres(weather["rain"]["mm"]),
                                   day=periods.long_label(weather["rain"]["day"])))
    for system, item in sorted((stats.get("dx") or {}).items()):
        records.append(picker.pick("m_dx", sys_loc=SYSTEM_NAMES.get(system, (system, system))[1], call=item["call"],
                                   hearer=item["hearer"], km=item["km"], day=periods.long_label(item["day"])))
    if records:
        sections.append((picker.pick("tm_records"), records))
    more = []
    if stats.get("battery_low"):
        more.append(picker.pick("m_bat", items=", ".join(
            f"{item['call']} ({volts(item['v'])}, {battery_label(item.get('kind'))})" for item in stats["battery_low"])))
    anomalies = stats.get("anomalies") or {}
    if any(anomalies.values()):
        more.append(picker.pick("m_anom", teleports=count(anomalies.get("teleports", 0), "stacja"),
                                paths=count(anomalies.get("long_paths", 0), "stacja"),
                                clocks=count(anomalies.get("clocks", 0), "stacja")))
    if stats.get("devices"):
        more.append(picker.pick("m_dev", items=", ".join(f"{item['name']} ({count(item['stations'], 'stacja')})"
                                                       for item in stats["devices"])))
    messages = stats.get("messages") or {}
    if messages.get("count"):
        senders = messages.get("senders") or 0
        more.append(picker.pick("m_msg", msgs=count(messages["count"], "wiadomosc"),
                                senders=f"{num(senders)} {'nadawcy' if senders == 1 else 'nadawców'}", count=senders,
                                n=num(messages["count"])))
    if more:
        sections.append((picker.pick("tm_more"), more))
    sections, dropped = _clean(sections)
    days = int(stats.get("days") or 0)
    subtitle = f"{periods.month_label(month).capitalize()} – {count(days, 'dzien')} w dzienniku"
    if stats.get("partial"):
        subtitle += " (miesiąc do dziś)"
    days_series = stats.get("days_series") or []
    charts = []
    if days_series:
        data = {"month": month, "days": days_series}
        charts = [{"id": "month_days", "title": CHART_TITLES["month_days"], "data": data},
                  {"id": "calendar", "title": CHART_TITLES["calendar"], "data": data}]
    return {"title": "Dziennik APRS · Śląsk · podsumowanie miesiąca", "subtitle": subtitle,
            "opener": picker.pick("m_open"), "sections": sections, "closer": picker.pick("m_close"), "dropped": dropped,
            "charts": charts, "charts_after": traffic_title if totals else ""}


# ------------------------------------------------------------------------------------------------ rendering
def render_text(report: dict[str, Any]) -> str:
    parts = [report["title"], report["subtitle"]]
    if report.get("opener"):
        parts.append(report["opener"])
    for title, lines in report["sections"]:
        parts.append("")
        parts.append(title)
        parts.extend(f"- {text}" for text in lines)
    if report.get("closer"):
        parts.append("")
        parts.append(report["closer"])
    return "\n".join(parts) + "\n"


# Amateur callsigns in a report line (SP9ABC, SQ9ABC-7, OK0DBF-1, 3Z9X, SP9WP-FM); CWOP numbers and words don't match.
CALLSIGN_RE = re.compile(r"(?<![\w-])((?:[A-Z]{1,2}[0-9]{1,2}[A-Z]{1,4}|[0-9][A-Z][0-9][A-Z]{1,3})"
                         r"(?:-(?:[0-9]{1,2}|[A-Z]{1,2}))?)(?![\w-])")


STATION_LINK = "station:{call}"  # the window: the station page of the main window
APRS_FI_LINK = "https://aprs.fi/info/a/{call}"  # the web page (the user, 2026-11-26)


def linked(text: str, color: str, href: str = STATION_LINK) -> str:
    """A report line, HTML-escaped, with every callsign a link: to its station page (the window) or, with an
    http address, to that page in a new tab (the web page: aprs.fi)."""
    extra = " target='_blank' rel='noopener noreferrer'" if href.startswith("http") else ""

    def link(match: re.Match[str]) -> str:
        url = html.escape(href.format(call=match.group(1)), quote=True)
        return f"<a href='{url}'{extra} style='color:{color};text-decoration:none'>{match.group(1)}</a>"

    return CALLSIGN_RE.sub(link, html.escape(text))


def _chart_block(chart: dict[str, Any], mode: str, theme: dict[str, Any], muted: str) -> str:
    from app.services.aprs_journal import charts as chart_svg

    title = f"<p style='margin:10px 0 3px 0;color:{muted}'>{html.escape(str(chart.get('title') or ''))}</p>"
    if mode == "svg":
        return title + "<div>" + chart_svg.chart_svg(chart, theme) + "</div>"
    width, height = chart_svg.chart_size(chart)
    return title + f"<p style='margin:0'><img src='journal-chart:{chart['id']}' width='{width}' height='{height}'></p>"


def render_html(report: dict[str, Any], *, dark: bool = False, page: bool = True, accent: str | None = None,
                muted: str | None = None, charts: str | None = "auto", links: bool | str = False,
                surface: str | None = None, ink: str | None = None, heading_size: str = "1.15em") -> str:
    """A self-contained page or, with page=False, a fragment in the given colours (the app's window, the web
    page): headings, bullet lists and the charts. charts: "svg" (inline SVG), "img" (images the window draws
    itself, src journal-chart:<id>) or None; links: True = callsigns as station: links (the window), an address
    with {call} = links there (the web page: aprs.fi); surface / ink: the background and text colour of the charts.
    The section headings: white in the dark look, the text colour in the light one, bold, heading_size (the window
    passes points - Qt has no em); blue is for the links only (the user, 2026-12-02)."""
    from app.services.aprs_journal import charts as chart_svg

    text, muted_default, accent_default, background = ("#e6edf3", "#9aa7b4", "#58a6ff", "#0d1117") if dark else \
        ("#1f2328", "#59636e", "#0969da", "#ffffff")
    muted, accent = muted or muted_default, accent or accent_default
    heading = "#ffffff" if dark else (ink or text)
    href = links if isinstance(links, str) else STATION_LINK
    mode = ("svg" if page else None) if charts == "auto" else charts
    chart_theme = chart_svg.theme(dark, surface=surface, text=ink, muted=muted if (surface or ink) else None)
    blocks = [_chart_block(chart, mode, chart_theme, muted) for chart in report.get("charts") or []] if mode else []
    body = [f"<h2 style='margin:0 0 2px 0'>{html.escape(report['title'])}</h2>",
            f"<div style='color:{muted};margin-bottom:8px'>{html.escape(report['subtitle'])}</div>"]
    if report.get("opener"):
        body.append(f"<p style='margin:6px 0 4px 0'><i>{html.escape(report['opener'])}</i></p>")
    for title, lines in report["sections"]:
        body.append(f"<h3 style='color:{heading};font-weight:700;font-size:{heading_size};margin:12px 0 4px 0'>"
                    f"{html.escape(title)}</h3>")
        body.append("<ul style='margin:0 0 0 18px;padding:0'>" +
                    "".join(f"<li style='margin:2px 0'>{linked(item, accent, href) if links else html.escape(item)}</li>"
                            for item in lines) + "</ul>")
        if blocks and title == report.get("charts_after"):
            body.extend(blocks)
            blocks = []
    body.extend(blocks)  # no section to stand under: the charts before the closing line
    if report.get("closer"):
        body.append(f"<p style='margin:12px 0 0 0'><i>{html.escape(report['closer'])}</i></p>")
    if not page:
        return "".join(body)
    return ("<!doctype html><html lang='pl'><head><meta charset='utf-8'>"
            f"<title>{html.escape(report['title'])}</title></head>"
            f"<body style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:{text};background:{background}'>"
            + "".join(body) + "</body></html>")


def validate_user_line(slot: str, text: str) -> bool:
    """A line of the user's own phrase file fits its slot: known placeholders only, formats with sample values."""
    names = set(re.findall(r"{(\w+)}", text))
    allowed = set(PLACEHOLDERS.get(slot, ()))
    if slot not in PHRASES or not names <= allowed:
        return False
    try:
        text.lstrip("~").format(**{name: "x" for name in allowed})
    except (KeyError, IndexError, ValueError):
        return False
    return True
