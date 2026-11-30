"""PDF report of the traffic analyzer (the user's request, 2026-11-24: "generuj pdf - z ramkami z podanego okresu,
z wnioskami, z mapą, no z wszystkimi informacjami").

The report holds everything the analyzer card shows (``traffic_analyzer.analysis_sections``), the route map as it is
shown on the card, the map's arrows as a table and every frame of the period in which the callsign appears.

It is made with Qt's own text document and PDF writer, so the portable package needs nothing extra. ``write_report``
runs on a worker thread; the map picture is taken on the GUI thread beforehand.
"""

from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.desktop.i18n import t, tf

MAP_RESOURCE = "aprsbox-route-map.png"
MAP_WIDTH_PX = 700  # the text width of an A4 page with 12 mm margins, in the document's 96 dpi pixels
LEVEL_COLORS = {"ok": "#1a7f37", "warn": "#9a6700", "bad": "#cf222e", "info": "#57606a"}
INTERFACE_WIDTH = 9  # "LORA 70CM", "APRS 2M", "APRS-IS"
STYLE = """
body { font-family: 'Segoe UI'; font-size: 9pt; color: #1f2328; }
h1 { font-size: 17pt; color: #0b3d6e; margin-top: 0px; margin-bottom: 4px; }
h2 { font-size: 12pt; color: #0b3d6e; margin-top: 16px; margin-bottom: 4px; }
p { margin-top: 2px; margin-bottom: 2px; }
.muted { color: #57606a; font-size: 8pt; }
table.data { border-color: #c4ccd5; border-style: solid; }
th { background-color: #e7edf3; font-weight: bold; text-align: left; }
td.mono { font-family: Consolas; font-size: 7.5pt; }
pre.frames { font-family: Consolas; font-size: 6.5pt; white-space: pre-wrap; }
"""


def when_full(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%d.%m.%Y %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "-"


def default_file_name(result: dict[str, Any]) -> str:
    moment = datetime.fromtimestamp(float(result.get("now") or time.time()))
    call = re.sub(r"[^A-Za-z0-9-]", "", str(result.get("call") or "")) or "APRS"
    return f"{t('Analysis')}-{call}-{result.get('hours')}h-{moment:%Y-%m-%d-%H%M}.pdf"


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _cell(column: Any, row: dict[str, Any]) -> str:
    value = column.display(row) if column.display is not None else row.get(column.key)
    return "-" if value is None or value == "" else str(value)


def _table(columns: Iterable[Any], rows: Iterable[dict[str, Any]]) -> str:
    columns = list(columns)
    head = "".join("<th>" + _esc(column.title) + "</th>" for column in columns)
    body = []
    for row in rows:
        cells = []
        for column in columns:
            opening = '<td class="mono">' if column.mono else "<td>"
            cells.append(opening + _esc(_cell(column, row)) + "</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return ('<table class="data" width="100%" cellspacing="0" cellpadding="3" border="1">'
            "<thead><tr>" + head + "</tr></thead><tbody>" + "".join(body) + "</tbody></table>")


def _muted(text: str) -> str:
    return '<p class="muted">' + _esc(text) + "</p>"


def _heading(text: str, *, new_page: bool = False) -> str:
    style = ' style="page-break-before: always;"' if new_page else ""
    return "<h2" + style + ">" + _esc(text) + "</h2>"


def _grid(rows: Iterable[tuple[str, Any]]) -> str:
    cells = "".join('<tr><td width="38%" class="muted"><b>' + _esc(name) + "</b></td><td>" + _esc(value) + "</td></tr>"
                    for name, value in rows)
    return '<table width="100%" cellspacing="0" cellpadding="2">' + cells + "</table>"


def _verdicts(items: Iterable[dict[str, str]]) -> str:
    rows = []
    for item in items:
        color = LEVEL_COLORS.get(item["level"], LEVEL_COLORS["info"])
        rows.append(f'<tr><td width="70" style="color: {color}; font-weight: bold;">' + _esc(item["caption"]) + "</td><td>"
                    + _esc(item["text"]) + "</td></tr>")
    return ('<table width="100%" cellspacing="0" cellpadding="3">' + "".join(rows) + "</table>") if rows else ""


def _route_rows(route_map: dict[str, Any]) -> list[dict[str, Any]]:
    from app.desktop.station_analysis import MAP_LAYERS

    order = {layer: index for index, layer in enumerate(reversed(MAP_LAYERS))}  # its own routes first
    return sorted(route_map.get("edges") or [], key=lambda edge: (order.get(edge.get("layer"), 9), -int(edge.get("n") or 0)))


def _route_table(route_map: dict[str, Any]) -> str:
    from app.desktop.widgets.route_map import LAYER_NAMES
    from app.desktop.widgets.table import Column
    from app.desktop.widgets.traffic_analyzer import when

    def bands(edge: dict[str, Any]) -> str:
        return ", ".join(f"{name}: {count}" for name, count in sorted((edge.get("bands") or {}).items(), key=lambda item: -item[1])) or "-"

    return _table([
        Column("a", t("From")),
        Column("b", t("To")),
        Column("layer", t("Layer"), display=lambda edge: t(LAYER_NAMES.get(str(edge.get("layer")), str(edge.get("layer"))))),
        Column("n", t("Frames")),
        Column("bands", t("Bands"), display=bands),
        Column("last", t("Last"), display=lambda edge: when(edge.get("last"))),
        Column("uncertain", t("Bridged"), display=lambda edge: t("yes") if edge.get("uncertain") else ""),
    ], _route_rows(route_map))


def _map_section(result: dict[str, Any], *, has_map: bool, layers: list[str], legend: str) -> str:
    route_map = result.get("route_map") or {}
    parts = [_heading(t("Route map"))]
    if not route_map.get("edges"):
        parts.append(_muted(t("No route between stations with a known position in the period.")))
        return "".join(parts)
    if has_map:
        parts.append(f'<p><img src="{MAP_RESOURCE}" width="{MAP_WIDTH_PX}"></p>')
        if layers:
            parts.append(_muted(tf("The map as shown in the analyzer; layers: {layers}.", layers=", ".join(layers))))
    if legend:
        parts.append('<p class="muted">' + legend + "</p>")  # already HTML (coloured line marks)
    parts.append(_muted(t("Arrow A → B: B heard A's transmission; the thicker, the more frames. Dashed: through a digipeater "
                          "without a callsign or position.")))
    missing = list(route_map.get("missing") or [])
    if missing:
        parts.append(_muted(tf("Not on the map, no known position: {calls}", calls=", ".join(missing))))
    parts.append(_heading(t("Route map arrows")))
    parts.append(_route_table(route_map))
    return "".join(parts)


def frame_line(ts: float, interface: str, direction: str, frame: str) -> str:
    kind = "TX" if direction == "T" else "RX"
    return f"{when_full(ts)}  {str(interface)[:INTERFACE_WIDTH]:<{INTERFACE_WIDTH}}  {kind}  {frame}"


def _frames_section(call: str, frames: list[tuple[float, str, str, str]]) -> str:
    title = tf("Frames of the period with {callsign}: {count}", callsign=call, count=len(frames))
    note = t("Every frame in which the callsign appears (sent, repeated by it, heard, from APRS-IS), oldest first. "
             "RX = received, TX = sent by our station.")
    header = "  ".join([f"{t('Time (UTC)'):<19}", f"{t('Interface')[:INTERFACE_WIDTH]:<{INTERFACE_WIDTH}}", f"{t('Dir.'):<2}",
                        t("Frame")])
    lines = [frame_line(*row) for row in frames] or [t("No frames in the period.")]
    return (_heading(title, new_page=True) + _muted(note)
            + '<pre class="frames">' + _esc(header) + "\n" + _esc("\n".join(lines)) + "</pre>")


def report_html(result: dict[str, Any], frames: list[tuple[float, str, str, str]], *, has_map: bool = False,
                layers: list[str] | None = None, legend: str = "", generated: float | None = None) -> str:
    """The whole report as HTML for Qt's text document."""
    from app.desktop.widgets.traffic_analyzer import analysis_sections, status_text, when

    call = str(result.get("call") or "")
    own = str((result.get("route_map") or {}).get("own") or "")
    period = tf("Period: {start} – {end} UTC ({hours} h).", start=when_full(result.get("from")), end=when_full(result.get("now")),
                hours=result.get("hours"))
    made = tf("Generated by APRSBox at {station}, {time}.", station=own or "-", time=when(generated or time.time()))
    parts = [
        "<h1>" + _esc(tf("Traffic analysis of {callsign}", callsign=call)) + "</h1>",
        "<p>" + _esc(status_text(result)) + "</p>",
        _muted(period),
        _muted(made),
        _muted(t("Analysis rules: SP9DLM (APRS ANALIZER).")),
    ]
    for section in analysis_sections(result):
        kind = section["kind"]
        title = section.get("title") or ""
        if kind == "verdicts":
            parts.append(_heading(title) + _verdicts(section["items"]))
        elif kind == "grid":
            parts.append((_heading(title) if title else "") + _grid(section["rows"]))
        elif kind == "note":
            parts.append(_muted(section["text"]))
        elif kind == "map":
            parts.append(_map_section(result, has_map=has_map, layers=list(layers or []), legend=legend))
        else:
            rows = section["rows"]
            note = section["empty"] if (not rows and section.get("empty")) else section.get("note", "")
            parts.append(_heading(title))
            if note:
                parts.append(_muted(note))
            if rows or section.get("always"):
                parts.append(_table(section["columns"], rows))
    parts.append(_frames_section(call, frames))
    return "<html><body>" + "".join(parts) + "</body></html>"


def report_frames(result: dict[str, Any]) -> list[tuple[float, str, str, str]]:
    """Every frame of the analysed period in which the callsign appears: (ts, interface, "R"/"T", TNC2), oldest first."""
    from app.desktop.station_analysis import collect_frames

    since = float(result.get("from") or 0.0)
    until = float(result.get("now") or time.time())
    return [row for row in collect_frames(str(result.get("call") or ""), since=since, now=until)["rows"] if row[0] <= until]


def write_report(path: str, result: dict[str, Any], map_image: Any = None, *, layers: list[str] | None = None,
                 legend: str = "") -> dict[str, Any]:
    """Writes the PDF (A4); returns the path, the page count and the number of frames listed."""
    from PySide6.QtCore import QMarginsF, QUrl
    from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument

    frames = report_frames(result)
    has_map = map_image is not None and not map_image.isNull()
    document = QTextDocument()
    document.setDefaultFont(QFont("Segoe UI", 9))
    document.setDefaultStyleSheet(STYLE)
    if has_map:
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(MAP_RESOURCE), map_image)
    document.setHtml(report_html(result, frames, has_map=has_map, layers=layers, legend=legend))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(target))
    writer.setTitle(tf("Traffic analysis of {callsign}", callsign=result.get("call")))
    writer.setCreator("APRSBox")
    writer.setResolution(300)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter)
    document.print_(writer)
    del writer  # the file is complete once the writer is gone
    pages = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", target.read_bytes()))
    return {"path": str(target), "pages": pages, "frames": len(frames)}
