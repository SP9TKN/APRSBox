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
STATUS_REFRESH_MS = 30_000


class _JournalView(QTextBrowser):
    """The report; its chart images come from the dialog (src journal-chart:<id>)."""

    def __init__(self) -> None:
        super().__init__()
        self.images: dict[str, QImage] = {}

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


def chart_images(report: dict[str, Any], view: QTextBrowser) -> dict[str, QImage]:
    """The report's charts as images in the window's colours (sharp on high-DPI screens)."""
    from app.services.aprs_journal import charts as chart_svg

    theme = _theme_for(view)
    ratio = max(1.0, float(view.devicePixelRatioF()))
    images: dict[str, QImage] = {}
    for chart in report.get("charts") or []:
        try:
            svg = chart_svg.chart_svg(chart, theme)
        except Exception:  # noqa: BLE001 - a chart that cannot be drawn is left out, the report stays
            continue
        width, height = chart_svg.chart_size(chart)
        image = QImage(int(width * ratio), int(height * ratio), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
        painter.end()
        image.setDevicePixelRatio(ratio)
        images[f"journal-chart:{chart['id']}"] = image
    return images


def _fragment(report: dict[str, Any] | None, fallback_html: str = "") -> str:
    from app.services.aprs_journal.writer import render_html

    if not report:
        return fallback_html
    colors = current_colors()
    structure = {**report, "sections": [(title, lines) for title, lines in report.get("sections") or []]}
    return render_html(structure, dark=colors.is_dark, page=False, accent=colors.color("accent").name(),
                       muted=colors.color("muted", "#808080").name(), charts="img", links=True)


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
    def __init__(self, parent: QWidget | None = None, *, on_open_station: Callable[[str], None] | None = None) -> None:
        super().__init__(parent)
        # A window of its own (the user, 2026-11-25): minimise and maximise buttons, its own taskbar entry when it has
        # no owner, and closing it never ends APRSBox.
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowSystemMenuHint
                            | Qt.WindowType.WindowMinMaxButtonsHint | Qt.WindowType.WindowCloseButtonHint)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle(t("APRS journal"))
        self.setModal(False)
        self.resize(780, 860)
        self.on_open_station = on_open_station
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
        self.next_button = button("", variant="secondary", icon_name="chevron-right", tooltip=t("Later"),
                                  on_click=lambda: self._step(1))
        top.addWidget(self.previous_button)
        top.addWidget(self.position_label)
        top.addWidget(self.next_button)
        layout.addLayout(top)
        modes = QHBoxLayout()
        self.daily_button = button(t("Daily report"), variant="secondary", icon_name="book-open-page-variant-outline",
                                   on_click=lambda: self.show_mode("daily"))
        self.monthly_button = button(t("Monthly summary"), variant="secondary", icon_name="calendar-month-outline",
                                     on_click=lambda: self.show_mode("monthly"))
        self.preview_button = button(t("Preview now"), variant="secondary", icon_name="eye-outline",
                                     tooltip=t("The running period up to now (not saved)"), on_click=self._preview)
        for item in (self.daily_button, self.monthly_button):
            item.setCheckable(True)
        modes.addWidget(self.daily_button)
        modes.addWidget(self.monthly_button)
        modes.addWidget(self.preview_button)
        modes.addStretch(1)
        self.copy_button = button(t("Copy"), variant="secondary", icon_name="content-copy",
                                  tooltip=t("Copy the report as text (bullets) to the clipboard"), on_click=self._copy)
        modes.addWidget(self.copy_button)
        modes.addWidget(button(t("Open folder"), variant="secondary", icon_name="folder-open-outline",
                               on_click=self._open_folder))
        layout.addLayout(modes)
        self.view = _JournalView()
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
        self.show_mode("daily")

    # ------------------------------------------------------------------ modes
    def show_mode(self, mode: str) -> None:
        from app.services.aprs_journal import service

        self.mode = mode
        self.daily_button.setChecked(mode == "daily")
        self.monthly_button.setChecked(mode == "monthly")
        self.keys = service.report_keys(mode)
        if mode == "monthly":
            from app.services.aprs_journal import periods

            current = periods.month_of(periods.last_closed_key(time.time()))
            if current not in self.keys:
                self.keys.append(current)  # the month so far, counted when shown
        self.index = len(self.keys) - 1
        self._show_current()

    def _step(self, delta: int) -> None:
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
            self.view.setHtml(f"<p>{t('No report for this day.')}</p>")
            return
        report = result.get("report") or {}
        self.current_text = str(result.get("text") or "")
        self.view.images = chart_images(report, self.view) if report else {}
        self.view.setHtml(_fragment(report or None, str(result.get("html") or "")))
        created = str(result.get("created_at") or "")
        self.status.setText(tf("Saved {when}", when=created[:16].replace("T", " ") + " UTC") if created else
                            t("Preview: not saved, the numbers change until 21:00."))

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

    dialog = AprsJournalDialog(_hidden_owner(), on_open_station=open_station)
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
