"""Route map of the traffic analyzer: who heard whom, arrows as thick as the frame count.

The user's choice (2026-11-22), after the map of SP9DLM's "remote gateway analysis" page: the hops of
the frames' paths drawn between the stations, here on APRSBox's own map with switchable layers:

* its frames to the receivers (ours, a remote receive page),
* the iGates that put its frames into APRS-IS (dashed),
* whose frames it repeats (when it is a digipeater),
* for the own station: the whole network, everything we heard on RF.

The data comes from ``station_analysis.analyze_station`` (``result["route_map"]``).
"""

from __future__ import annotations

import collections
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from app.desktop import geo
from app.desktop.i18n import t, tf
from app.desktop.map_layers import path_segment_color, station_markers
from app.desktop.rf_paths import KIND_APRSIS, KIND_RF_DIGI, KIND_RF_DIRECT
from app.desktop.station_analysis import MAP_APRSIS, MAP_DIGI, MAP_NETWORK, MAP_OWN, dist_km
from app.desktop.theme import current_colors
from app.desktop.widgets.common import checkbox, label
from app.desktop.widgets.map_view import (
    MapMarker,
    MapPolyline,
    MapView,
    escape_html,
    map_mask,
    overlay_contrast_color,
    stored_mask_percent,
)

LAYER_NAMES = {
    MAP_OWN: "Its frames to the receivers",
    MAP_APRSIS: "iGates (APRS-IS)",
    MAP_DIGI: "Whose frames it repeats",
    MAP_NETWORK: "The whole network (everything we hear)",
}
LAYER_CHECK_ORDER = (MAP_OWN, MAP_APRSIS, MAP_DIGI, MAP_NETWORK)
# The user's size (2026-11-22): the card's full width, the height 4/5 of it (width : height = 5 : 4).
HEIGHT_PER_WIDTH = 4 / 5
MAP_MIN_HEIGHT = 400
ARROW_AT = 0.62  # off the middle: the arrows of A -> B and B -> A do not cover each other
MISSING_SHOWN = 30
FIT_RADIUS_KM = 250  # the first view: the stations this close to the analysed one (the RF network around it)
# The first view shows the station's own traffic (the user, 2026-11-24: "chcę widzieć ruch tej stacji"): the ways of
# its frames and the stations whose frames it repeated; the APRS-IS iGates and the whole network only without them.
FOCUS_LAYERS = (MAP_OWN, MAP_DIGI)
FIT_TRAFFIC_SHARE = 0.9  # the first view reaches out to where 90 % of that traffic (in frames) is
FIT_DELAY_MS = 60
FIT_ZOOM_IN = 1  # one step closer than the fitted view (the user, 2026-11-25)
FOCUS_MARGIN_PX = 48  # the analysed station (symbol and label) stays at least this far inside the map's edges
SOURCE_SETTING_KEY = "analyzer/tile_source_id"  # the map picked in the analyzer (the black map by default)
WHEEL_ARMED_S = 5.0  # the wheel zooms the map only this long after a click on it (the user, 2026-11-24)


def edge_width(count: Any) -> float:
    try:
        frames = max(0, int(count))
    except (TypeError, ValueError):
        frames = 0
    return round(min(7.0, 1.3 + math.log2(1 + frames) * 0.7), 2)


def edge_color(edge: dict[str, Any]) -> QColor:
    layer = edge.get("layer")
    if layer == MAP_APRSIS:
        return path_segment_color(KIND_APRSIS)
    if layer == MAP_DIGI:
        return current_colors().color("traffic-color-proxy-tx", "#dc9bf0")
    return path_segment_color(KIND_RF_DIRECT if edge.get("direct") else KIND_RF_DIGI)


def _when(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%d.%m %H:%M UTC")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def edge_tooltip(edge: dict[str, Any]) -> str:
    bands = sorted((edge.get("bands") or {}).items(), key=lambda item: -item[1])
    frames = escape_html(tf("{count} frames", count=edge.get("n", 0)))
    if bands:
        frames += " (" + escape_html(", ".join(f"{name}: {count}" for name, count in bands)) + ")"
    rows = [
        f"<b>{escape_html(edge.get('a'))} → {escape_html(edge.get('b'))}</b>",
        escape_html(tf("{receiver} heard {sender}", receiver=edge.get("b"), sender=edge.get("a"))),
        escape_html(t(LAYER_NAMES.get(str(edge.get("layer")), str(edge.get("layer"))))),
        frames,
    ]
    if edge.get("last"):
        rows.append(f"<b>{escape_html(t('Last'))}:</b> {escape_html(_when(edge['last']))}")
    if edge.get("uncertain"):
        rows.append(f"<i>{escape_html(t('Through a digipeater without a callsign or position (bridged)'))}</i>")
    return "<br>".join(rows)


def edge_shapes(edges: list[dict[str, Any]], nodes: dict[str, dict[str, Any]]) -> list[MapPolyline]:
    halo = overlay_contrast_color()
    halo.setAlphaF(0.30 if current_colors().is_dark else 0.45)
    shapes = []
    for edge in edges:
        a, b = nodes.get(edge.get("a")), nodes.get(edge.get("b"))
        if a is None or b is None:
            continue
        width = edge_width(edge.get("n"))
        shapes.append(MapPolyline(
            points=[(a["lat"], a["lon"]), (b["lat"], b["lon"])],
            color=edge_color(edge),
            width=width,
            halo=halo,
            halo_width=width + 2.0,
            dashed=bool(edge.get("uncertain")) or edge.get("layer") == MAP_APRSIS,
            tooltip=edge_tooltip(edge),
            payload=edge,
            opacity=0.9,
            arrows=True,
            arrow_at=ARROW_AT,
        ))
    return shapes


def node_markers(route_map: dict[str, Any], calls: set[str]) -> list[MapMarker]:
    """The stations at the ends of the drawn edges: the map's symbol when the map knows the station."""
    nodes = route_map.get("nodes") or {}
    marked = {str(route_map.get("focus") or ""), str(route_map.get("own") or ""), *(route_map.get("receivers") or [])}
    known, plain = [], []
    for call in sorted(calls):
        node = nodes.get(call)
        if node is None:
            continue
        station = node.get("station")
        if station:
            # The edges start where the analysis put the station (a mobile one: its newest position).
            known.append({**station, "latitude": node["lat"], "longitude": node["lon"]})
        else:
            plain.append(MapMarker(key=call, latitude=node["lat"], longitude=node["lon"], label=call,
                                   tooltip=f"<b>{escape_html(call)}</b><br>{escape_html(t('Position from its frames'))}",
                                   payload={"display_callsign": call}))
    markers = station_markers(known) + plain
    for marker in markers:
        if marker.key.upper() in marked or str(marker.key).upper().removesuffix("-0") in marked:
            marker.own = True  # the analysed station, our station and the receive pages: labels stand out
            marker.priority = 0
    return markers


def legend_html() -> str:
    def swatch(color: QColor, text: str, dashed: bool = False) -> str:
        mark = "┅" if dashed else "━"
        return f"<span style='color:{color.name()}; font-weight:700'>{mark}</span>&nbsp;{escape_html(text)}"

    return " &nbsp; ".join([
        swatch(path_segment_color(KIND_RF_DIRECT), t("into a receiver (us, a receive page)")),
        swatch(path_segment_color(KIND_RF_DIGI), t("to a digipeater")),
        swatch(path_segment_color(KIND_APRSIS), t("to an iGate (APRS-IS)"), dashed=True),
        swatch(current_colors().color("traffic-color-proxy-tx", "#dc9bf0"), t("frames it repeated")),
    ])


def keep_point_in_view(center: tuple[float, float], zoom: int, width: float, height: float,
                       point: tuple[float, float], margins: tuple[float, float, float, float]) -> tuple[float, float]:
    """The view centre moved as little as possible so that ``point`` is inside the ``width`` x ``height`` view at
    ``zoom``, at least ``margins`` (left, top, right, bottom; pixels) from its edges.

    The same centre when the point already is there. Along an axis too short for its margins the point goes to the
    middle.
    """
    world = geo.world_size(zoom)
    cx, cy = geo.project(center[0], center[1], zoom)
    px, py = geo.project(point[0], point[1], zoom)
    if px - cx > world / 2:  # the short way round the world
        px -= world
    elif cx - px > world / 2:
        px += world

    def along(middle: float, place: float, size: float, low: float, high: float) -> float:
        if low + high > size:
            return place
        on_screen = place - middle + size / 2
        if on_screen < low:
            return place + size / 2 - low
        if on_screen > size - high:
            return place - size / 2 + high
        return middle

    left, top, right, bottom = margins
    x, y = along(cx, px, width, left, right), along(cy, py, height, top, bottom)
    if x == cx and y == cy:
        return center
    return geo.unproject(x, y, zoom)


class AnalyzerMapView(MapView):
    """The map inside the scrolling station page.

    The mouse wheel scrolls the page; it zooms the map only for ``WHEEL_ARMED_S`` after a click on the map, and each
    turn of the wheel while zooming keeps that going (the user, 2026-11-24: the page could not be scrolled past the
    map). ``user_moved`` tells the panel to stop fitting the view by itself.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.wheel_until = 0.0
        self.user_moved = False

    def wheel_armed(self) -> bool:
        return time.monotonic() < self.wheel_until

    def arm_wheel(self) -> None:
        self.wheel_until = time.monotonic() + WHEEL_ARMED_S

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.arm_wheel()
        self.user_moved = True
        super().mousePressEvent(event)

    def wheelEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if not self.wheel_armed():
            event.ignore()  # not taken: Qt passes it on and the station page scrolls
            return
        self.arm_wheel()
        self.user_moved = True
        super().wheelEvent(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.user_moved = True
        super().keyPressEvent(event)

    def zoom_by(self, step: int, anchor: Any = None) -> None:
        self.user_moved = True  # also the + / - buttons
        super().zoom_by(step, anchor)


class RouteMapPanel(QWidget):
    """Layer switches, a legend, the map and the stations that could not be drawn."""

    def __init__(self, route_map: dict[str, Any], *, context: Any = None,
                 on_open_station: Callable[[str], None] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.route_map = route_map
        self._on_open_station = on_open_station
        # The view is fitted once the page is laid out, and again after every change of its size until the user moves
        # the map. (Waiting for one resize was not enough: on a long page the map got its final size while still
        # hidden, no later resize came, and it stayed on the default view of the whole of Poland.)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(FIT_DELAY_MS)
        self._fit_timer.timeout.connect(self._auto_fit)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        counts = route_map.get("layers") or {}
        switches = QHBoxLayout()
        self.layer_checks = {}
        for layer in LAYER_CHECK_ORDER:
            if not counts.get(layer):
                continue
            box = checkbox(t(LAYER_NAMES[layer]), True)
            box.setToolTip(tf("{count} arrows", count=counts[layer]))
            box.toggled.connect(lambda _checked: self._redraw(fit=True))
            self.layer_checks[layer] = box
            switches.addWidget(box)
        switches.addStretch(1)
        # The analyzer's own map source (the user, 2026-11-25): the black map by default, the choice is remembered;
        # the main map keeps its own.
        from app.desktop.tiles import dark_map_source_id, named_tile_manager

        self._context = context
        tiles = named_tile_manager("analyzer")
        stored = context.ui_value(SOURCE_SETTING_KEY, None) if context is not None else None
        wanted = int(stored) if str(stored or "").strip().isdigit() else dark_map_source_id()
        if wanted and wanted != tiles.preferred_source_id:
            tiles.set_preferred_source(wanted)
        self.source_combo = QComboBox()
        self.source_combo.setToolTip(t("Map"))
        # Its own row with a bounded width: in the row of the layer switches it widened the card past the window.
        self.source_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.source_combo.setMinimumContentsLength(16)
        layout.addLayout(switches)
        source_row = QHBoxLayout()
        source_row.addWidget(label(t("Map"), "muted"))
        source_row.addWidget(self.source_combo)
        source_row.addStretch(1)
        layout.addLayout(source_row)
        legend = label(legend_html(), "small", wrap=True)
        legend.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(legend)
        layout.addWidget(label(t("Arrow A → B: B heard A's transmission; the thicker, the more frames. Dashed: through a "
                                 "digipeater without a callsign or position. Double click a station: its card."), "small", wrap=True))
        layout.addWidget(label(t("The mouse wheel scrolls the page; click the map to zoom it with the wheel (for 5 s)."),
                               "small", wrap=True))
        self.view = AnalyzerMapView(self, show_zoom_control=True, tile_manager=tiles)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.view.setFixedHeight(MAP_MIN_HEIGHT)  # until the card is laid out; then 4/5 of the width
        try:
            from app.services.content import get_aprs_symbol_set

            self.view.set_modern_symbols(get_aprs_symbol_set() == "modern")
        except Exception:  # noqa: BLE001 - classic symbols then
            pass
        self._fill_sources()
        self.source_combo.currentIndexChanged.connect(self._source_chosen)
        self._apply_mask()
        self.view.marker_clicked.connect(lambda _payload: None)  # one click: the info window only
        self.view.marker_double_clicked.connect(self._open)
        self.view.installEventFilter(self)
        layout.addWidget(self.view)
        missing = list(route_map.get("missing") or [])
        if missing:
            shown = ", ".join(missing[:MISSING_SHOWN]) + (f" (+{len(missing) - MISSING_SHOWN})" if len(missing) > MISSING_SHOWN else "")
            layout.addWidget(label(tf("Not on the map, no known position: {calls}", calls=shown), "muted", wrap=True))
        self._redraw(fit=False)

    # -------------------------------------------------------------- map source
    def _fill_sources(self) -> None:
        from app.services.map_service import list_map_sources

        try:
            sources = [item for item in list_map_sources() if item.get("enabled")]
        except Exception:  # noqa: BLE001
            sources = []
        current = self.view.tiles.source.source_id
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        for item in sources:
            self.source_combo.addItem(str(item.get("name") or item.get("id")), int(item["id"]))
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(current)))
        self.source_combo.setEnabled(len(sources) > 1)
        self.source_combo.blockSignals(False)

    def _source_chosen(self) -> None:
        source_id = self.source_combo.currentData()
        if source_id is None:
            return
        if self._context is not None:
            self._context.set_ui_value(SOURCE_SETTING_KEY, int(source_id))
        self.view.tiles.set_preferred_source(int(source_id))  # the analyzer maps only, not the main map
        self._apply_mask()

    def _apply_mask(self, view: MapView | None = None) -> None:
        target = view or self.view
        if self._context is not None:
            target.set_mask(*map_mask(stored_mask_percent(self._context, target.tiles.source.source_id,
                                                          dark=current_colors().is_dark)))

    def report_view(self) -> MapView | None:
        """For the PDF: the shown view (centre, zoom, size, arrows, stations) always on the black map (the user,
        2026-11-25), drawn off the screen; moved like the first view when the analysed station is not in it (the map
        was moved by hand). None when no black map is enabled (the shown map is used then)."""
        from app.desktop.tiles import dark_map_source_id, named_tile_manager

        source_id = dark_map_source_id()
        if source_id is None:
            return None
        tiles = named_tile_manager("report")
        if tiles.preferred_source_id != source_id:
            tiles.set_preferred_source(source_id)
        view = MapView(None, tile_manager=tiles, show_zoom_control=False)
        view.set_modern_symbols(self.view.modern_symbols)
        view.resize(self.view.size())
        view.set_view(self.view.center_lat, self.view.center_lon, self.view.zoom)
        edges = self.visible_edges()
        view.set_layer("paths", edge_shapes(edges, self.route_map.get("nodes") or {}))
        view.set_markers(node_markers(self.route_map, self._calls(edges)))
        self.keep_focus_visible(view)
        self._apply_mask(view)
        return view

    # ------------------------------------------------------------------ drawing
    def visible_layers(self) -> set[str]:
        return {layer for layer, box in self.layer_checks.items() if box.isChecked()}

    def visible_edges(self) -> list[dict[str, Any]]:
        layers = self.visible_layers()
        return [edge for edge in self.route_map.get("edges") or [] if edge.get("layer") in layers]

    def focus_position(self) -> tuple[float, float] | None:
        """Where the analysed station is (None without a known position)."""
        node = (self.route_map.get("nodes") or {}).get(str(self.route_map.get("focus") or ""))
        return (float(node["lat"]), float(node["lon"])) if node else None

    def focus_margins(self, view: MapView) -> tuple[float, float, float, float]:
        """How far inside ``view`` the analysed station's point has to be: left, top, right, bottom (pixels)."""
        focus = str(self.route_map.get("focus") or "").upper()
        label = next((marker.label for marker in view.markers
                      if str(marker.key).upper() == focus or str(marker.key).upper().removesuffix("-0") == focus), focus)
        left, up, right, down = view.marker_reach(label)
        return left + FOCUS_MARGIN_PX, up + FOCUS_MARGIN_PX, right + FOCUS_MARGIN_PX, down + FOCUS_MARGIN_PX

    def keep_focus_visible(self, view: MapView) -> None:
        """The analysed station with its label on ``view`` (the user, 2026-11-25: always visible): the view moved only
        as far as that needs, the zoom kept."""
        focus = self.focus_position()
        if focus is None or view.width() < 2 or view.height() < 2:
            return
        center = (view.center_lat, view.center_lon)
        moved = keep_point_in_view(center, view.zoom, view.width(), view.height(), focus, self.focus_margins(view))
        if moved != center:
            view.set_view(moved[0], moved[1], view.zoom)

    def _calls(self, edges: list[dict[str, Any]]) -> set[str]:
        calls = {str(edge["a"]) for edge in edges} | {str(edge["b"]) for edge in edges}
        focus = str(self.route_map.get("focus") or "")
        if focus in (self.route_map.get("nodes") or {}):
            calls.add(focus)
        return calls

    def _redraw(self, *, fit: bool) -> None:
        edges = self.visible_edges()
        nodes = self.route_map.get("nodes") or {}
        self.view.set_layer("paths", edge_shapes(edges, nodes))
        self.view.set_markers(node_markers(self.route_map, self._calls(edges)))
        if fit:
            self._fit()

    def fit_points(self) -> list[tuple[float, float]]:
        """Where the first view looks: the station's own traffic (its frames' ways, whose frames it repeated).

        Around the analysed station: every station on the ways of its own frames, and the stations whose frames it
        repeated out to where FIT_TRAFFIC_SHARE of them (counted in frames) are. Nothing farther than FIT_RADIUS_KM:
        far stations (e.g. internet frames a gateway put on the air with their original path) stay drawn and show
        when zoomed out. Without these layers: the visible ones.
        """
        nodes = self.route_map.get("nodes") or {}
        visible = self.visible_edges()
        focus = str(self.route_map.get("focus") or "")
        center_call = focus if focus in nodes else str(self.route_map.get("own") or "")
        center = nodes.get(center_call)

        def position(call: str) -> tuple[float, float]:
            return nodes[call]["lat"], nodes[call]["lon"]

        def near(call: str) -> bool:
            return call in nodes and (center is None or
                                      dist_km(center["lat"], center["lon"], nodes[call]["lat"], nodes[call]["lon"]) <= FIT_RADIUS_KM)

        own = [edge for edge in visible if edge.get("layer") == MAP_OWN]
        repeated = [edge for edge in visible if edge.get("layer") == MAP_DIGI]
        if not own and not repeated:
            calls = [call for call in self._calls(visible) if near(call)]
            return [position(call) for call in calls] or [position(call) for call in self._calls(visible) if call in nodes]
        calls = {call for call in self._calls(own) if near(call)}
        if center is not None:
            calls.add(center_call)
        weights: collections.Counter[str] = collections.Counter()
        for edge in repeated:
            for call in (str(edge["a"]), str(edge["b"])):
                if call != center_call and near(call):
                    weights[call] += int(edge.get("n") or 0)
        total = sum(weights.values())
        covered = 0
        for _distance, call in sorted((dist_km(center["lat"], center["lon"], *position(call)) if center else 0.0, call)
                                      for call in weights):
            if total and covered >= FIT_TRAFFIC_SHARE * total:
                break
            calls.add(call)
            covered += weights[call]
        return [position(call) for call in sorted(calls)]

    def _auto_fit(self) -> None:
        if not self.view.user_moved and self.view.width() > 300:
            self._fit()

    def _fit(self) -> None:
        points = self.fit_points()
        if not points:
            return
        if len(points) == 1:
            self.view.set_view(points[0][0], points[0][1], 11 + FIT_ZOOM_IN)
        else:
            self.view.fit_points(points, padding=48, max_zoom=13)
            self.view.set_view(self.view.center_lat, self.view.center_lon, min(self.view.max_zoom, self.view.zoom + FIT_ZOOM_IN))
        # One step closer can leave the analysed station off the map; it always stays on it (the user, 2026-11-25).
        self.keep_focus_visible(self.view)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if watched is self.view and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            height = max(MAP_MIN_HEIGHT, round(self.view.width() * HEIGHT_PER_WIDTH))
            if self.view.height() != height:
                self.view.setFixedHeight(height)  # the width follows the card, the height follows the width
            if not self.view.user_moved:
                self._fit_timer.start()  # after the layout settles; again on each new size until the user moves it
        return super().eventFilter(watched, event)

    def _open(self, payload: Any) -> None:
        if self._on_open_station is None or not isinstance(payload, dict):
            return
        callsign = payload.get("display_callsign") or payload.get("callsign")
        if callsign:
            self._on_open_station(str(callsign))
