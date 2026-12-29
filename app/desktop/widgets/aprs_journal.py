"""The "Dziennik APRS" window (the user, 2026-11-25): the daily report (21:00-21:00) and the earlier days, the
monthly summary under its own button, a preview of the running period. Opened from the traffic monitor (and from
the tray message when a report is written); one window, not modal - it stays open next to the station page that a
click on a callsign opens. The charts of a report are drawn from their SVG; "Copy" puts the report's text on the
clipboard; the status line tells whether the background collection runs."""

from __future__ import annotations

import time
from typing import Any, Callable

from PySide6.QtCore import QByteArray, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QImage, QPainter, QPalette
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QTextBrowser, QVBoxLayout, QWidget

from app.desktop.i18n import t, tf
from app.desktop.tasks import run_async
from app.desktop.theme import current_colors
from app.desktop.widgets.common import button, label

STALL_S = 15 * 60  # no collection this long: the status line warns
POSITION_SAMPLE = "30 października 2026  (999/999)"  # the longest caption between the arrows
STATUS_REFRESH_MS = 30_000


class _JournalView(QTextBrowser):
    """The report; its chart images come from the dialog (src journal-chart:<id>)."""

    def __init__(self) -> None:
        super().__init__()
        self.images: dict[str, QImage] = {}
        self.on_resized: Callable[[], None] | None = None  # the dialog draws the charts again for the new width

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if self.on_resized is not None:
            self.on_resized()

    def loadResource(self, kind: int, name: QUrl) -> Any:  # noqa: N802 - Qt API
        image = self.images.get(name.toString())
        if image is not None:
            return image
        return super().loadResource(kind, name)


def _theme_for(view: QTextBrowser) -> dict[str, Any]:
    from app.services.aprs_journal import charts as chart_svg

    colors = current_colors()
    return chart_svg.theme(colors.is_dark, surface=view.palette().color(QPalette.ColorRole.Base).name(),
                           text=colors.color("text", "#1f2328").name(), muted=colors.color("muted", "#808080").name())


def chart_images(report: dict[str, Any], view: QTextBrowser, width: int | None = None) -> dict[str, QImage]:
    """The report's charts as images in the window's colours (sharp on high-DPI screens), width px wide."""
    return render_chart_images(report, _theme_for(view), max(1.0, float(view.devicePixelRatioF())), width)


CHART_MIN_WIDTH = 320


def chart_width(view: QTextBrowser) -> int:
    """The charts across the whole width of the window (the user, 2026-12-02): the width of the text. Room for the
    scroll bar is always kept, so a long report never gets a sideways one."""
    width = (view.contentsRect().width() - view.verticalScrollBar().sizeHint().width()
             - 2 * view.document().documentMargin() - 2)
    return max(CHART_MIN_WIDTH, int(width))


def sized_chart_tags(page: str, images: dict[str, QImage]) -> str:
    """The <img> of every chart (journal-chart:<id>) at the size its image was drawn for."""
    import re

    def resize(match: re.Match[str]) -> str:
        image = images.get(match.group(1))
        if image is None:
            return match.group(0)
        ratio = image.devicePixelRatio() or 1.0
        return (f"<img src='{match.group(1)}' width='{round(image.width() / ratio)}' "
                f"height='{round(image.height() / ratio)}'>")

    return re.sub(r"<img src='(journal-chart:[^']+)' width='(\d+)' height='(\d+)'>", resize, page)


COMPACT_BUTTON = "padding: 6px 8px;"  # the row of the journal window's buttons (the theme has 6px 14px)
PDF_COLORS = {"surface": "#ffffff", "ink": "#171717", "muted": "#525252", "accent": "#2563eb"}  # light, for printing
PDF_FONT_PT = 10.0
PDF_CHART_RATIO = 3.0  # charts drawn at 3x: sharp on paper
PDF_CHART_WIDTH = 600  # Qt prints a document with 2 cm margins: the text is ~640 px wide, the charts 640 - a bit less


def render_chart_images(report: dict[str, Any], theme: dict[str, Any], ratio: float,
                        width: int | None = None) -> dict[str, QImage]:
    """The report's charts as images (src journal-chart:<id>) in the given colours and pixel ratio; width: drawn
    that wide (the window: as wide as its text; the calendar keeps its size), None = their own 640 px."""
    from app.services.aprs_journal import charts as chart_svg

    images: dict[str, QImage] = {}
    for chart in report.get("charts") or []:
        try:
            wide = width or chart_svg.WIDTH
            svg = chart_svg.chart_svg(chart, theme, wide)
        except Exception:  # noqa: BLE001 - a chart that cannot be drawn is left out, the report stays
            continue
        size_w, size_h = chart_svg.chart_size(chart, wide)
        image = QImage(round(size_w * ratio), round(size_h * ratio), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
        painter.end()
        image.setDevicePixelRatio(ratio)
        images[f"journal-chart:{chart['id']}"] = image
    return images


def _fragment(report: dict[str, Any] | None, fallback_html: str = "", *, base_pt: float = 10.0) -> str:
    """The report in the window's colours; the section headings about 1.15x the text (in points: Qt has no em)."""
    from app.services.aprs_journal.writer import render_html

    if not report:
        return fallback_html
    colors = current_colors()
    structure = {**report, "sections": [(title, lines) for title, lines in report.get("sections") or []]}
    return render_html(structure, dark=colors.is_dark, page=False, accent=colors.color("accent").name(),
                       muted=colors.color("muted", "#808080").name(), charts="img", links=True,
                       heading_size=f"{base_pt * 1.15:.1f}pt")


def _text_points(view: QTextBrowser) -> float:
    font = view.font()
    if font.pointSizeF() > 0:
        return font.pointSizeF()
    return font.pixelSize() * 0.75 if font.pixelSize() > 0 else 10.0


def pdf_file_name(kind: str, key: str) -> str:
    return f"Dziennik-APRS-{key}" + ("-podglad" if str(kind).startswith("preview") else "") + ".pdf"


def write_journal_pdf(path: str, report: dict[str, Any]) -> dict[str, Any]:
    """The shown report as an A4 PDF (the user, 2026-12-02): light for printing, the charts in light colours, callsigns
    as blue aprs.fi links, the section headings black and bold; returns the path and the page count."""
    import re
    from pathlib import Path

    from PySide6.QtCore import QMarginsF
    from PySide6.QtGui import QFont, QPageLayout, QPageSize, QPdfWriter, QTextDocument

    from app.services.aprs_journal import charts as chart_svg
    from app.services.aprs_journal.writer import APRS_FI_LINK, render_html

    structure = {**report, "sections": [(title, lines) for title, lines in report.get("sections") or []]}
    theme = chart_svg.theme(False, surface=PDF_COLORS["surface"], text=PDF_COLORS["ink"], muted=PDF_COLORS["muted"])
    document = QTextDocument()
    document.setDefaultFont(QFont("Segoe UI", int(PDF_FONT_PT)))
    for name, image in render_chart_images(structure, theme, PDF_CHART_RATIO).items():
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    page = render_html(structure, dark=False, page=False, accent=PDF_COLORS["accent"], muted=PDF_COLORS["muted"],
                       charts="img", links=APRS_FI_LINK, surface=PDF_COLORS["surface"], ink=PDF_COLORS["ink"],
                       heading_size=f"{PDF_FONT_PT * 1.15:.1f}pt")

    def chart(match: re.Match[str]) -> str:
        # A chart and its title in one table cell: never the title alone at the foot of a page; scaled to the text.
        title, name, width, height = match.group(1), match.group(2), int(match.group(3)), int(match.group(4))
        scale = min(1.0, PDF_CHART_WIDTH / width)
        return (f"<table cellspacing='0' cellpadding='0' style='margin-top:10px'><tr><td>{title}"
                f"<p style='margin:0'><img src='{name}' width='{round(width * scale)}' height='{round(height * scale)}'>"
                f"</p></td></tr></table>")

    page = re.sub(r"(<p style='margin:10px 0 3px 0;[^']*'>.*?</p>)<p style='margin:0'><img src='(journal-chart:[^']+)' "
                  r"width='(\d+)' height='(\d+)'></p>", chart, page)
    document.setHtml(page)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(target))
    writer.setTitle(f"{report.get('title', '')} – {report.get('subtitle', '')}")
    writer.setCreator("APRSBox")
    writer.setResolution(300)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)  # QTextDocument adds its own 2 cm
    document.print_(writer)
    del writer  # the file is complete once the writer is gone
    pages = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", target.read_bytes()))
    return {"path": str(target), "pages": pages}


def collection_text() -> tuple[str, bool]:
    """The status line: (text, a warning)."""
    from app.services.aprs_journal import service

    status = service.collection_status()
    ok, error = status.get("ok"), status.get("error")

    def at(moment: float) -> str:
        return time.strftime("%H:%M", time.localtime(moment))

    if error and (ok is None or error > ok):
        return tf("Data collection failed at {when}: {why}", when=at(error), why=status.get("error_text") or "?"), True
    if ok is None:
        return t("Data collection has not run yet (it starts 45 s after APRSBox)."), False
    if time.time() - ok > STALL_S:
        return tf("Data collection has stopped since {when}.", when=at(ok)), True
    return tf("Last data collection: {when}, no errors", when=at(ok)), False


class AprsJournalDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, *, on_open_station: Callable[[str], None] | None = None,
                 context: Any = None) -> None:
        super().__init__(parent)
        self.context = context  # the app's settings (the last PDF folder)
        self.current_report: dict[str, Any] | None = None
        self.current_kind, self.current_key = "", ""
        self._pdf_running = False
        # A window of its own (the user, 2026-11-25): minimise and maximise buttons, its own taskbar entry when it has
        # no owner, and closing it never ends APRSBox.
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowSystemMenuHint
                            | Qt.WindowType.WindowMinMaxButtonsHint | Qt.WindowType.WindowCloseButtonHint)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle(t("APRS journal"))
        self.setModal(False)
        self.resize(780, 860)
        self.on_open_station = on_open_station
        self.on_seen: Callable[[], None] | None = None  # the main window's journal icon, after a report is read here
        self.mode = "daily"
        self.keys: list[str] = []
        self.index = -1
        self.current_text = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(label(t("APRS journal"), "h2"))
        top.addStretch(1)
        self.previous_button = button("", variant="secondary", icon_name="chevron-left", tooltip=t("Earlier"),
                                      on_click=lambda: self._step(-1))
        self.position_label = label("", "muted")
        # A fixed width, the text centred (the user, 2026-12-02): the arrows never move with the date's length.
        self.position_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.position_label.ensurePolished()
        self.position_label.setFixedWidth(self.position_label.fontMetrics().horizontalAdvance(POSITION_SAMPLE) + 12)
        self.next_button = button("", variant="secondary", icon_name="chevron-right", tooltip=t("Later"),
                                  on_click=lambda: self._step(1))
        top.addWidget(self.previous_button)
        top.addWidget(self.position_label)
        top.addWidget(self.next_button)
        layout.addLayout(top)
        modes = QHBoxLayout()
        self.daily_button = button(t("Daily report"), variant="secondary", icon_name="book-open-page-variant-outline",
                                   on_click=lambda: self.show_mode("daily"))
        # Narrower than "Podsumowanie miesiąca" - room for "Generuj PDF" (the user, 2026-12-02).
        self.monthly_button = button(t("Monthly summary (short)"), variant="secondary", icon_name="calendar-month-outline",
                                     tooltip=t("Monthly summary"), on_click=lambda: self.show_mode("monthly"))
        self.preview_button = button(t("Preview now (short)"), variant="secondary", icon_name="eye-outline",
                                     tooltip=t("Preview now") + " – " + t("The running period up to now (not saved)"),
                                     on_click=self._preview)
        for item in (self.daily_button, self.monthly_button):
            item.setCheckable(True)
        modes.addWidget(self.daily_button)
        modes.addWidget(self.monthly_button)
        modes.addWidget(self.preview_button)
        self.copy_button = button(t("Copy"), variant="secondary", icon_name="content-copy",
                                  tooltip=t("Copy the report as text (bullets) to the clipboard"), on_click=self._copy)
        modes.addWidget(self.copy_button)
        self.pdf_button = button(t("Generate PDF"), variant="secondary", icon_name="file-pdf-box",
                                 tooltip=t("Save the shown report as PDF (A4, light, with charts)"),
                                 on_click=self._generate_pdf)
        self.pdf_button.setEnabled(False)
        modes.addWidget(self.pdf_button)
        self.folder_button = button(t("Open folder"), variant="secondary", icon_name="folder-open-outline",
                                    on_click=self._open_folder)
        modes.addWidget(self.folder_button)
        modes.addStretch(1)  # side by side; a wider window leaves the room on the right
        # A narrower row (the user, 2026-12-02: "resztę buttonów zwęź", "zaraz obok siebie z jakimś malutkim
        # marginesem"): less padding at the sides, 4 px between the buttons, no gap in the middle.
        modes.setSpacing(4)
        for item in (self.daily_button, self.monthly_button, self.preview_button, self.copy_button, self.pdf_button,
                     self.folder_button):
            item.setStyleSheet(COMPACT_BUTTON)
        layout.addLayout(modes)
        self.view = _JournalView()
        self.chart_width_shown = 0
        self.shown_html = ""
        self._rescale_timer = QTimer(self)
        self._rescale_timer.setSingleShot(True)
        self._rescale_timer.setInterval(150)
        self._rescale_timer.timeout.connect(self._rescale_charts)
        self.view.on_resized = self._rescale_timer.start
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self._on_anchor)
        layout.addWidget(self.view, 1)
        self.status = label("", "small", wrap=True)
        layout.addWidget(self.status)
        self.collect_status = label("", "small", wrap=True)
        layout.addWidget(self.collect_status)
        bottom = QHBoxLayout()
        bottom.addWidget(label(t("A report is written every day at 21:00 for the 24 hours before (21:00 to 21:00); "
                                 "the monthly summary on the last day of the month."), "small", wrap=True), 1)
        bottom.addWidget(button(t("Close"), variant="secondary", on_click=self.close))
        layout.addLayout(bottom)
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self.refresh_collection_status)
        self._status_timer.start(STATUS_REFRESH_MS)
        self.refresh_collection_status()
        # As wide as the row of buttons (the user, 2026-12-02: "zwęzić okno"); laid out now, so the first report's
        # charts already have the window's width.
        self.resize(self.sizeHint().width(), 860)
        layout.activate()
        self.show_mode("daily")

    # ------------------------------------------------------------------ modes
    def show_mode(self, mode: str) -> None:
        self.mode = mode
        self.daily_button.setChecked(mode == "daily")
        self.monthly_button.setChecked(mode == "monthly")
        self._load_keys()
        self.index = len(self.keys) - 1
        self._show_current()

    def _load_keys(self) -> None:
        from app.services.aprs_journal import service

        self.keys = service.report_keys(self.mode)
        if self.mode == "monthly":
            from app.services.aprs_journal import periods

            current = periods.month_of(periods.last_closed_key(time.time()))
            if current not in self.keys:
                self.keys.append(current)  # the month so far, counted when shown

    def reload_keys(self) -> None:
        """The reports again, the same one on show (2026-12-15: a report written while the window stays open - 21:00 -
        can be reached with the arrow at once)."""
        current = self.keys[self.index] if 0 <= self.index < len(self.keys) else None
        self._load_keys()
        self.index = self.keys.index(current) if current in self.keys else len(self.keys) - 1
        self._update_navigation(self.position_label.text())

    def _step(self, delta: int) -> None:
        self.reload_keys()
        if not self.keys:
            return
        self.index = max(0, min(len(self.keys) - 1, self.index + delta))
        self._show_current()

    def _update_navigation(self, caption: str) -> None:
        self.position_label.setText(caption)
        self.previous_button.setEnabled(self.index > 0)
        self.next_button.setEnabled(0 <= self.index < len(self.keys) - 1)

    def _show_current(self) -> None:
        from app.services.aprs_journal import periods, service

        if not self.keys:
            self._update_navigation("")
            self.current_text = ""
            self.view.setHtml(f"<p>{t('No report yet. The first one is written today at 21:00; until then the preview shows the running period.')}</p>")
            self.status.setText("")
            return
        key = self.keys[self.index]
        if self.mode == "daily":
            stored = service.report("daily", key)
            self._update_navigation(f"{periods.long_label(key)}  ({self.index + 1}/{len(self.keys)})")
            self._display(stored)
            return
        self._update_navigation(f"{periods.month_label(key)}  ({self.index + 1}/{len(self.keys)})")
        stored = service.report("monthly", key)
        if stored is not None:
            self._display(stored)
            return
        self.view.setHtml(f"<p>{t('Counting the month so far…')}</p>")
        run_async(service.preview_month, self._display, self._failed, owner=self)

    def _display(self, result: dict[str, Any] | None) -> None:
        if not result:
            self.current_text = ""
            self.current_report = None
            self.pdf_button.setEnabled(False)
            self.view.setHtml(f"<p>{t('No report for this day.')}</p>")
            return
        report = result.get("report") or {}
        self.current_text = str(result.get("text") or "")
        self.current_report = report or None
        self.current_kind, self.current_key = str(result.get("kind") or ""), str(result.get("key") or "")
        self.pdf_button.setEnabled(bool(report) and not self._pdf_running)
        self.shown_html = str(result.get("html") or "")
        self._render_report()
        created = str(result.get("created_at") or "")
        self.status.setText(tf("Saved {when}", when=created[:16].replace("T", " ") + " UTC") if created else
                            t("Preview: not saved, the numbers change until 21:00."))
        if created:
            self._mark_seen()

    def _mark_seen(self) -> None:
        """A saved report on show that is the newest of its kind counts as read (2026-12-15, the user: read on the
        computer, on the WS panel or on its page - dark everywhere). Before, only opening the window did it: a report
        written while the window stayed open stayed new everywhere after it was read here. Into the settings file at
        once - the WS panel reads it from there."""
        from app.services.aprs_journal import service

        kind, key = self.current_kind, self.current_key
        if kind not in ("daily", "monthly") or not key or self.context is None:
            return
        keys = service.report_keys(kind)
        if not keys or key != keys[-1]:
            return
        name = f"journal/read_{kind}"
        if str(self.context.ui_value(name, "") or "") >= key:
            return
        self.context.set_ui_value(name, key)
        qsettings = getattr(self.context, "qsettings", None)
        if qsettings is not None:
            qsettings.sync()
        if callable(self.on_seen):
            self.on_seen()

    def _render_report(self, keep_scroll: bool = False) -> None:
        """The shown report with its charts as wide as the window; keep_scroll: at the same place (a resize)."""
        report = self.current_report
        bar = self.view.verticalScrollBar()
        place = bar.value() / bar.maximum() if keep_scroll and bar.maximum() > 0 else 0.0
        self.chart_width_shown = chart_width(self.view)
        self.view.images = chart_images(report, self.view, self.chart_width_shown) if report else {}
        page = _fragment(report, self.shown_html, base_pt=_text_points(self.view))
        self.view.setHtml(sized_chart_tags(page, self.view.images) if report else page)
        if keep_scroll:
            bar.setValue(round(place * bar.maximum()))
            QTimer.singleShot(0, lambda: bar.setValue(round(place * bar.maximum())))

    def _rescale_charts(self) -> None:
        """After a resize: the charts drawn again for the new width (only when it changed by 2 px or more)."""
        report = self.current_report
        if report and report.get("charts") and abs(chart_width(self.view) - self.chart_width_shown) >= 2:
            self._render_report(keep_scroll=True)

    def _preview(self) -> None:
        from app.services.aprs_journal import service

        self.daily_button.setChecked(False)
        self.monthly_button.setChecked(False)
        self.position_label.setText(t("Preview"))
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.view.setHtml(f"<p>{t('Counting the running period…')}</p>")
        run_async(service.preview_now, self._display, self._failed, owner=self)

    def _failed(self, error: BaseException) -> None:
        self.view.setHtml(f"<p>{t('The journal could not be read.')}</p><p><small>{error!r}</small></p>")

    # ------------------------------------------------------------------ actions
    def _copy(self) -> None:
        if not self.current_text:
            self.status.setText(t("Nothing to copy yet."))
            return
        QGuiApplication.clipboard().setText(self.current_text)
        self.status.setText(t("The report is on the clipboard (text with bullets)."))

    def _choose_pdf_path(self) -> str:
        """The save dialog; the folder of the last PDF is remembered (Documents the first time)."""
        from pathlib import Path

        from PySide6.QtCore import QStandardPaths
        from PySide6.QtWidgets import QFileDialog

        folder = str(self.context.ui_value("journal/pdf_folder", "") or "") if self.context is not None else ""
        if not folder or not Path(folder).is_dir():
            folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        path, _filter = QFileDialog.getSaveFileName(self, t("Save the report as PDF"),
                                                    str(Path(folder) / pdf_file_name(self.current_kind, self.current_key)),
                                                    t("PDF files (*.pdf)"))
        if path and not path.lower().endswith(".pdf"):
            path += ".pdf"
        if path and self.context is not None:
            self.context.set_ui_value("journal/pdf_folder", str(Path(path).parent))
        return path

    def _generate_pdf(self) -> None:
        """"Generuj PDF": the shown report (daily, monthly or the preview), written in the background."""
        report = self.current_report
        if not report or self._pdf_running:
            return
        path = self._choose_pdf_path()
        if not path:
            return
        self._pdf_running = True
        self.pdf_button.setEnabled(False)
        self.status.setText(t("Generating the PDF of the report…"))
        run_async(lambda: write_journal_pdf(path, report), self._pdf_done, self._pdf_failed, owner=self)

    def _pdf_done(self, result: dict[str, Any]) -> None:
        from app.desktop.widgets import traffic_analyzer

        self._pdf_running = False
        self.pdf_button.setEnabled(self.current_report is not None)
        self.status.setText(tf("PDF saved: {path} ({pages} pages).", path=result.get("path"), pages=result.get("pages")))
        traffic_analyzer.open_document(str(result.get("path")))

    def _pdf_failed(self, error: BaseException) -> None:
        self._pdf_running = False
        self.pdf_button.setEnabled(self.current_report is not None)
        self.status.setText(tf("The PDF failed: {error}", error=str(error) or error.__class__.__name__))

    def _on_anchor(self, url: QUrl) -> None:
        if url.scheme() == "station" and self.on_open_station is not None:
            callsign = url.path() or url.toString().split(":", 1)[-1]
            if callsign:
                self.on_open_station(callsign)

    def refresh_collection_status(self) -> None:
        text, warning = collection_text()
        self.collect_status.setText(text)
        self.collect_status.setStyleSheet("color: #d1242f;" if warning else "")

    def _open_folder(self) -> None:
        from app.services.aprs_journal.service import journal_dir

        folder = journal_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


_OPEN: list[AprsJournalDialog] = []  # the one open window
_OWNER: list[QWidget] = []  # the hidden window that owns it (see _hidden_owner)
GWL_EXSTYLE = -20
WS_EX_APPWINDOW = 0x00040000


def _hidden_owner() -> QWidget:
    """An invisible window that owns the journal window. Windows treats an owned window as a dialog: the station's
    window watchdog (FindMainWindow = the first visible window WITHOUT an owner) never takes the journal for the main
    window and never stretches it to the main window's place (the user, 2026-11-26: "nie ruszaj watchdoga"). Not the
    main window as the owner: then the journal would hide whenever the main window is minimised."""
    if not _OWNER:
        owner = QWidget()
        owner.setWindowTitle("APRSBox – Dziennik APRS (owner)")
        owner.winId()  # a native window, never shown
        _OWNER.append(owner)
    return _OWNER[0]


def _show_in_taskbar(dialog: QWidget) -> None:
    """An owned window has no taskbar entry of its own - WS_EX_APPWINDOW gives it one, so it minimises to the taskbar
    like any window (Windows only; before the first show)."""
    if QGuiApplication.platformName() != "windows":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        hwnd = int(dialog.winId())
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) | WS_EX_APPWINDOW)
    except Exception:  # noqa: BLE001 - without the taskbar entry it still works (minimised above the taskbar)
        pass


def open_journal(window: QWidget) -> AprsJournalDialog:
    """The journal window - one at a time, not modal: a click on a callsign shows the station page in the main window
    and the journal stays open next to it (the user's choice, 2026-11-25). A window of its own: resize, minimise,
    maximise, its own taskbar entry, and it stays on screen when the main window is minimised (2026-11-25); owned by
    a hidden window so the window watchdog leaves it alone (2026-11-26). Opening it again brings it back from the
    taskbar with the same day and place. Opening it means the newest report is read (the journal icon in the main
    window goes back to its normal colour)."""
    seen = getattr(window, "journal_seen", None)
    if callable(seen):
        seen()
    if _OPEN:
        dialog = _OPEN[0]
        dialog.setWindowState((dialog.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def open_station(callsign: str) -> None:
        show = getattr(window, "show_normal", None)
        if callable(show) and (not window.isVisible() or window.isMinimized()):
            show()
        navigate = getattr(window, "navigate", None)
        if callable(navigate):
            navigate("station-detail", callsign)

    dialog = AprsJournalDialog(_hidden_owner(), on_open_station=open_station, context=getattr(window, "context", None))
    refresh_icon = getattr(window, "_refresh_journal_badge", None)
    dialog.on_seen = refresh_icon if callable(refresh_icon) else None
    dialog.setWindowIcon(window.windowIcon())
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    _OPEN.append(dialog)
    dialog.destroyed.connect(lambda *_args: _OPEN.clear())
    window.destroyed.connect(dialog.close)  # not owned by the main window: it goes when the main window goes
    if window.isVisible() and not window.isMinimized():
        dialog.move(window.frameGeometry().center() - dialog.rect().center())  # where the owned dialog used to open
    else:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            dialog.move(screen.availableGeometry().center() - dialog.rect().center())
    _show_in_taskbar(dialog)
    dialog.show()
    return dialog
