"""The APRS journal service: collect every few minutes, write the daily report at 21:00 and the monthly one at the
month's last 21:00 (the user, 2026-11-26; 19:00 until 25.11), keep them in the database and as files (data/dziennik) for a web page
later. A background thread; every failure is logged and the next round tries again - it never disturbs the station.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.config import settings
from app.db import fetch_all, fetch_one, get_connection, log_event, utc_now
from app.services.aprs_journal import collector, periods, stats, writer

try:  # the files of a web page with the reports - a module not every build carries
    from app.services.aprs_journal import web
except ImportError:  # pragma: no cover - a build without the web export
    web = None  # type: ignore[assignment]

COLLECT_SECONDS = 300
FIRST_RUN_DELAY_S = 45
GENERATE_GRACE_S = 60  # frames of the last seconds before 21:00 are stored by then
ERROR_REPORT_EVERY_S = 3600
USER_PHRASES_FILE = "frazy-wlasne.txt"
USER_PHRASES_HEADER = """# Własne zwroty do Dziennika APRS. Jedna linia: nazwa_slotu: tekst
# Linie zaczynające się od # są pomijane. "~" na początku tekstu oznacza regionalizm (kilka na raport).
# Przykłady (usuń # na początku, żeby zadziałały):
# c_up: sieć dziś jak ul
# close: Do jutra – anteny w górę!
# talker: Gaduła doby to {call} – {fr}
# Sloty i ich pola: patrz app/services/aprs_journal/phrases.py (PHRASES i PLACEHOLDERS).
"""


def journal_dir() -> Path:
    return Path(settings.data_dir) / "dziennik"


def load_user_phrases() -> dict[str, list[str]]:
    path = journal_dir() / USER_PHRASES_FILE
    result: dict[str, list[str]] = {}
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(USER_PHRASES_HEADER, encoding="utf-8")
            return result
        for raw in path.read_text(encoding="utf-8").splitlines():
            text = raw.strip()
            if not text or text.startswith("#") or ":" not in text:
                continue
            slot, _sep, phrase = text.partition(":")
            slot, phrase = slot.strip(), phrase.strip()
            if phrase and writer.validate_user_line(slot, phrase):
                result.setdefault(slot, []).append(phrase)
    except OSError:
        return {}
    return result


def _recent_phrase_ids(key: str) -> set[str]:
    since = periods.shift(key, -30)
    return {str(r["phrase_id"]) for r in fetch_all(
        "SELECT phrase_id FROM journal_phrase_use WHERE period_key >= ? AND period_key < ?", (since, key))}


def _picker(seed: str, key: str) -> writer.Picker:
    return writer.Picker(seed, _recent_phrase_ids(key), load_user_phrases())


def _store(kind: str, key: str, data: dict[str, Any], report: dict[str, Any], picker: writer.Picker) -> dict[str, Any]:
    text = writer.render_text(report)
    page = writer.render_html(report)
    data = {**data, "privacy_dropped": int(report.get("dropped") or 0), "report": _plain(report)}
    created = utc_now()
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO journal_reports(kind, period_key, created_at, stats_json, text, html) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(kind, period_key) DO UPDATE SET created_at = excluded.created_at, stats_json = excluded.stats_json, "
            "text = excluded.text, html = excluded.html",
            (kind, key, created, json.dumps(data, ensure_ascii=False, sort_keys=True), text, page))
        for phrase in picker.used:
            connection.execute("INSERT OR IGNORE INTO journal_phrase_use(phrase_id, period_key) VALUES (?, ?)",
                               (phrase, key if kind == "daily" else f"{key}-m"))
    _write_files(kind, key, data, text, page)
    try:  # the web page's files (2026-11-26) - never at the cost of the report itself
        if web is not None:
            web.export_report(kind, key, {"report": data["report"], "created_at": created, "text": text})
            web.export_index()
    except Exception as exc:  # noqa: BLE001
        log_event("WARNING", "journal", f"APRS journal web files for {key} not written: {exc!r}")
    return {"kind": kind, "key": key, "text": text, "html": page, "stats": data, "report": data["report"]}


def _plain(report: dict[str, Any]) -> dict[str, Any]:
    """The report as JSON-friendly data (sections as lists)."""
    return {"title": report.get("title", ""), "subtitle": report.get("subtitle", ""), "opener": report.get("opener", ""),
            "sections": [[title, list(lines)] for title, lines in report.get("sections") or []],
            "lead_kind": report.get("lead_kind", ""),
            "closer": report.get("closer", ""), "charts": list(report.get("charts") or []),
            "charts_after": report.get("charts_after", "")}


def _write_files(kind: str, key: str, data: dict[str, Any], text: str, page: str) -> None:
    folder = journal_dir()
    name = f"dzien-{key}" if kind == "daily" else f"miesiac-{key}"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        (folder / f"{name}.txt").write_text(text, encoding="utf-8")
        (folder / f"{name}.html").write_text(page, encoding="utf-8")
    except OSError as exc:
        log_event("WARNING", "journal", f"APRS journal files for {key} not written: {exc!r}")


# ------------------------------------------------------------------------------------------------ reports
def build_daily(key: str, *, seed: str | None = None) -> tuple[dict[str, Any], dict[str, Any], writer.Picker]:
    data = stats.daily(key)
    picker = _picker(seed or f"daily-{key}", key)
    return data, writer.compose_daily(data, picker), picker


def generate_daily(key: str) -> dict[str, Any]:
    collector.collect()
    data, report, picker = build_daily(key)
    result = _store("daily", key, data, report, picker)
    collector.close_period(key)
    log_event("INFO", "journal", f"APRS journal: daily report {key} written ({data['totals'].get('stations', 0)} stations)")
    _tell("daily", key)
    return result


# ------------------------------------------------------------------------------------------------ the window's view
# Who wants to know that a report was written (the window: a tray message, the user 2026-11-25). Called from the
# service's thread - a listener passes it on to the GUI thread itself.
_LISTENERS: list[Callable[[str, str], None]] = []
# The last round of the background service: when it last went through, when it last failed and why.
_STATUS: dict[str, Any] = {"ok": None, "error": None, "error_text": ""}


def add_report_listener(listener: Callable[[str, str], None]) -> None:
    if listener not in _LISTENERS:
        _LISTENERS.append(listener)


def remove_report_listener(listener: Callable[[str, str], None]) -> None:
    if listener in _LISTENERS:
        _LISTENERS.remove(listener)


def _tell(kind: str, key: str) -> None:
    for listener in list(_LISTENERS):
        try:
            listener(kind, key)
        except Exception:  # noqa: BLE001 - a window gone (or busy) never stops the journal
            pass


def collection_status() -> dict[str, Any]:
    """The state of the background collection for the window's status line."""
    return dict(_STATUS)


def build_monthly(month: str, *, until: str | None = None) -> tuple[dict[str, Any], dict[str, Any], writer.Picker]:
    data = stats.monthly(month, until=until)
    key = until or periods.month_keys(month)[-1]
    picker = _picker(f"monthly-{month}-{until or 'final'}", key)
    return data, writer.compose_monthly(data, picker), picker


def generate_monthly(month: str) -> dict[str, Any]:
    data, report, picker = build_monthly(month)
    result = _store("monthly", month, data, report, picker)
    log_event("INFO", "journal", f"APRS journal: monthly report {month} written ({data.get('days', 0)} days)")
    _tell("monthly", month)
    return result


def preview_now(collect: bool = True) -> dict[str, Any]:
    """The current period up to now - not stored (for testing and curiosity; the web page's "Podgląd na teraz"
    calls it right after the service's own collection, collect=False)."""
    if collect:
        collector.collect()
    moment = time.time()
    key = periods.key_at(moment)
    data = stats.daily(key, now=moment)
    picker = writer.Picker(f"preview-{key}-{int(time.time() // 600)}", _recent_phrase_ids(key), load_user_phrases())
    report = writer.compose_daily(data, picker)
    report["subtitle"] += " – podgląd na teraz, doba jeszcze trwa"
    return {"kind": "preview", "key": key, "text": writer.render_text(report), "html": writer.render_html(report),
            "stats": data, "report": _plain(report)}


def preview_month() -> dict[str, Any]:
    key = periods.last_closed_key(time.time())
    month = periods.month_of(key)
    data, report, _picker_used = build_monthly(month, until=key)
    return {"kind": "preview-month", "key": month, "text": writer.render_text(report),
            "html": writer.render_html(report), "stats": data, "report": _plain(report)}


def report(kind: str, key: str) -> dict[str, Any] | None:
    row = fetch_one("SELECT kind, period_key, created_at, stats_json, text, html FROM journal_reports "
                    "WHERE kind = ? AND period_key = ?", (kind, key))
    if row is None:
        return None
    try:
        structure = json.loads(row["stats_json"] or "{}").get("report")
    except ValueError:
        structure = None
    return {"kind": row["kind"], "key": row["period_key"], "created_at": row["created_at"], "text": row["text"],
            "html": row["html"], "report": structure}


def report_keys(kind: str) -> list[str]:
    return [str(r["period_key"]) for r in fetch_all(
        "SELECT period_key FROM journal_reports WHERE kind = ? ORDER BY period_key", (kind,))]


def due(now: float | None = None) -> list[tuple[str, str]]:
    """What should be written now: [("daily", key), ("monthly", month)] - the newest closed period only."""
    moment = time.time() if now is None else now
    key = periods.last_closed_key(moment - GENERATE_GRACE_S)
    _start, end = periods.bounds(key)
    if moment < end + GENERATE_GRACE_S:
        return []
    jobs: list[tuple[str, str]] = []
    has_data = stats.observed(key)  # own frames read in it: a few late rows of the remote page make no day
    if has_data and report("daily", key) is None:
        jobs.append(("daily", key))
    month = periods.month_of(key)
    if periods.is_month_end(key) and has_data and report("monthly", month) is None:
        jobs.append(("monthly", month))
    return jobs


def run_due(now: float | None = None) -> list[str]:
    done = []
    for kind, key in due(now):
        if kind == "daily":
            generate_daily(key)
        else:
            generate_monthly(key)
        done.append(f"{kind}:{key}")
    if done:
        collector.prune()
    return done


class JournalService:
    """Background thread: collect every COLLECT_SECONDS, write reports when due."""

    def __init__(self, *, collect_seconds: float = COLLECT_SECONDS, first_delay: float = FIRST_RUN_DELAY_S) -> None:
        self.collect_seconds = collect_seconds
        self.first_delay = first_delay
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error_report = 0.0
        self._last_web_error = 0.0

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="aprsbox-journal", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _wait_seconds(self) -> float:
        """Until the next collection - or sooner, right after 21:00 when a report falls due."""
        now = time.time()
        key = periods.key_at(now)
        _start, end = periods.bounds(key)
        until_report = end + GENERATE_GRACE_S - now
        if 0 < until_report < self.collect_seconds:
            return max(1.0, until_report)
        return self.collect_seconds

    def _run(self) -> None:
        if self._stop.wait(self.first_delay):
            return
        first_web = True  # the first round writes every stored report for the web page too
        while not self._stop.is_set():
            try:
                collector.collect()
                run_due()
                _STATUS["ok"] = time.time()
            except Exception as exc:  # noqa: BLE001 - the journal never disturbs the station
                _STATUS["error"], _STATUS["error_text"] = time.time(), repr(exc)[:200]
                now = time.monotonic()
                if now - self._last_error_report >= ERROR_REPORT_EVERY_S:
                    self._last_error_report = now
                    try:
                        log_event("WARNING", "journal", f"APRS journal round failed: {exc!r}")
                    except Exception:
                        pass
            try:  # the web page's files: reports, the previews every 15 min
                if web is not None:
                    web.tick(first=first_web)
                first_web = False
            except Exception as exc:  # noqa: BLE001 - the web page never disturbs the journal
                now = time.monotonic()
                if now - self._last_web_error >= ERROR_REPORT_EVERY_S:
                    self._last_web_error = now
                    try:
                        log_event("WARNING", "journal", f"APRS journal web export failed: {exc!r}")
                    except Exception:
                        pass
            if self._stop.wait(self._wait_seconds()):
                return


__all__ = ["JournalService", "generate_daily", "generate_monthly", "preview_now", "preview_month", "report",
           "report_keys", "due", "run_due", "journal_dir", "load_user_phrases", "add_report_listener",
           "remove_report_listener", "collection_status"]
