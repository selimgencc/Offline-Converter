"""The main window: layout, actions, drop/paste, batch lifecycle and notifications (Sections 6.1-6.8).

Everything the window does goes through :class:`offconv.core.session.Session` (settings, registry,
presets, history, engine) and :class:`offconv.gui.bridge.EngineBridge` (events).  The widgets of the
right-hand pane and every dialog belong to the other GUI half; they are imported by their contract
names and replaced by inert placeholders when they are not on disk yet, so the shell always runs.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv import APP_NAME, __version__, i18n, paths
from offconv.core import formats as F
from offconv.core import registry as registry_mod
from offconv.core.jobs import JobSnapshot, JobState
from offconv.core.naming import OutputMode
from offconv.gui import integration, theme
from offconv.gui.bridge import EngineBridge
from offconv.gui.models.queue_model import (
    COL_OUTPUT,
    SORT_KEYS,
    GroupNode,
    QueueModel,
    human_size,
)
from offconv.gui.widgets.app_header import AppHeader
from offconv.gui.widgets.drop_zone import QUICK_TOOLS_BY_KEY, DropZone
from offconv.gui.widgets.group_header import GroupHeader
from offconv.gui.widgets.log_panel import LogPanel
from offconv.gui.widgets.queue_view import QueueView
from offconv.gui.widgets.status_bar import (
    BADGE_BACKENDS,
    BackendBadge,
    StatusBar,
    badge_label,
    discard_widget,
)
from offconv.gui.widgets.ui_kit import set_variant
from offconv.i18n import t

log = logging.getLogger("offconv.gui.main_window")

DEFAULT_SIZE = QSize(1180, 720)
MINIMUM_SIZE = QSize(940, 600)
REFRESH_MS = 250
#: Toolbar/action icon size (px) and the icon the theme action shows per mode.
TOOLBAR_ICON = 18
THEME_ICONS: dict[str, str] = {"system": "auto", "light": "sun", "dark": "moon"}

# Dialog contract of the other GUI half: ``open(parent, session, **kw)``.
DIALOG_CLASSES: dict[str, tuple[str, str]] = {
    "settings": ("offconv.gui.dialogs.settings_dialog", "SettingsDialog"),
    "backends": ("offconv.gui.dialogs.backends_dialog", "BackendsDialog"),
    "formats": ("offconv.gui.dialogs.formats_dialog", "FormatsDialog"),
    "history": ("offconv.gui.dialogs.history_dialog", "HistoryDialog"),
    "job_details": ("offconv.gui.dialogs.job_details_dialog", "JobDetailsDialog"),
    "preset_editor": ("offconv.gui.dialogs.preset_editor_dialog", "PresetEditorDialog"),
    "first_run": ("offconv.gui.dialogs.first_run_dialog", "FirstRunDialog"),
    "about": ("offconv.gui.dialogs.about_dialog", "AboutDialog"),
}


def fit_to_screen(size: QSize, available: QSize, minimum: QSize = MINIMUM_SIZE,
                  chrome: QSize | None = None) -> QSize:
    """Shrink *size* into *available* (never below *minimum*).

    The design size is 1180x720, which is one row taller than a 1536x864 screen at 125 % scaling
    (864 / 1.25 = 691 logical pixels), so the first launch clamps instead of opening off-screen.
    *chrome* is the title bar and border the window manager draws around the client area: without
    it a window clamped to the full available height still ends up ~24 px too tall and hides the
    taskbar.
    """
    room = available if chrome is None else QSize(max(0, available.width() - chrome.width()),
                                                  max(0, available.height() - chrome.height()))
    width = max(minimum.width(), min(size.width(), max(minimum.width(), room.width())))
    height = max(minimum.height(), min(size.height(), max(minimum.height(), room.height())))
    return QSize(width, height)


def load_widget_class(module: str, name: str) -> type | None:
    """Import one of the other half's classes, or ``None`` while it is not on disk."""
    try:
        imported = __import__(module, fromlist=[name])
    except ImportError as exc:
        log.info("%s.%s not available yet: %s", module, name, exc)
        return None
    return getattr(imported, name, None)


class DropOverlay(QWidget):
    """Full-window "Bırakın, kuyruğa eklensin" hint while files are dragged over the queue.

    Painted from the theme tokens: an accent dashed frame on a translucent accent wash, an upload
    bubble and the caption.  It never takes the mouse; :meth:`show_over` covers *parent*.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("dropOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._text = ""
        self.hide()

    def text(self) -> str:
        return self._text

    def show_over(self, parent: QWidget) -> None:
        self._text = t("gui.drop.overlay")
        # Cover the queue area (where the files will land), not the header or the options pane.
        stack = getattr(parent, "stack", None)
        if stack is not None and stack.isVisibleTo(parent):
            area = QRect(stack.mapTo(parent, QPoint(0, 0)), stack.size())
        else:
            central = parent.centralWidget() if isinstance(parent, QMainWindow) else None
            area = central.geometry() if central is not None else parent.rect()
        self.setGeometry(area)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event: Any) -> None:
        manager = theme.manager()
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            wash = manager.color("accent_soft")
            wash.setAlphaF(0.86)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(wash)
            painter.drawRoundedRect(QRectF(self.rect()), 14, 14)
            frame = QRectF(self.rect()).adjusted(2, 2, -2, -2)
            pen = QPen(manager.color("accent"), 2.0)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([6.0, 4.0])
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(frame, 14, 14)
            center = QPointF(frame.center().x(), frame.center().y() - 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(manager.color("accent"))
            painter.drawEllipse(center, 30, 30)
            glyph = 28
            painter.drawPixmap(QPointF(center.x() - glyph / 2, center.y() - glyph / 2),
                               manager.pixmap("upload", "accent_text", glyph, self.devicePixelRatioF()))
            font = QFont(self.font())
            font.setPointSizeF(font.pointSizeF() + 5)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(manager.color("accent"))
            painter.drawText(QRectF(frame.left(), center.y() + 40, frame.width(), 40),
                             int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop), self._text)
        finally:
            painter.end()


class Banner(QFrame):
    """Non-modal in-window banner (completion summary, preflight warnings)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("banner")
        self._layout = QHBoxLayout(self)
        gap = max(4, self.fontMetrics().height() // 2)
        self._layout.setContentsMargins(gap, gap // 2, gap, gap // 2)
        self._layout.setSpacing(gap)
        self._icon = QLabel(self)
        self._icon.setObjectName("bannerIcon")
        self._icon.setFixedSize(18, 18)
        self._layout.addWidget(self._icon)
        self._label = QLabel(self)
        self._label.setObjectName("bannerText")
        self._label.setWordWrap(True)
        self._layout.addWidget(self._label, 1)
        self._buttons: list[QPushButton] = []
        self._close = QPushButton(self)
        set_variant(self._close, "ghost", "small")
        self._close.clicked.connect(self.hide)
        self._layout.addWidget(self._close)
        self.hide()

    def show_message(self, text: str, buttons: Sequence[tuple[str, Any]] = (), *,
                     warning: bool = False) -> None:
        for button in self._buttons:
            discard_widget(button)
        self._buttons = []
        self._label.setText(text)
        for label, callback in buttons:
            button = QPushButton(label, self)
            set_variant(button, "secondary", "small")
            button.clicked.connect(callback)
            self._layout.insertWidget(self._layout.count() - 1, button)
            self._buttons.append(button)
        self.setObjectName("bannerWarning" if warning else "banner")
        theme.set_icon(self._icon, "alert-triangle" if warning else "info", "warning" if warning else "accent", 18)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self._close.setText(t("gui.banner.close"))
        self.show()

    def retranslate(self) -> None:
        self._close.setText(t("gui.banner.close"))


class MainWindow(QMainWindow):
    """The Section 6.1 window."""

    languageChanged = Signal(str)

    def __init__(self, session: Any, bridge: EngineBridge, theme_manager: Any | None = None,
                 instance: Any | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self.bridge = bridge
        self.theme = theme_manager if theme_manager is not None else theme.manager()
        self.instance = instance
        self.taskbar = integration.TaskbarProgress()
        self._tray: QSystemTrayIcon | None = None
        self._batch_started_at: float | None = None
        self._last_output_dir: Path | None = None
        self._current_group: GroupNode | None = None
        self._pending_target_jobs: list[str] = []
        self._preflight_shown = False

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(MINIMUM_SIZE)
        self.resize(self._default_size())
        self.setAcceptDrops(True)

        self.model = QueueModel(session, self)
        self._build_actions()
        # The header owns the preset chips (UI_REFRESH 5.1), so it is built before the central widget.
        self._build_header()
        self._build_central()
        self._build_menus()
        self._build_log_dock()
        self._connect_bridge()

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(REFRESH_MS)
        self._refresh_timer.timeout.connect(self._refresh_status)
        self._refresh_timer.start()

        self.overlay = DropOverlay(self)
        self._restore_geometry()
        self.retranslate()
        self._refresh_backends()
        self._refresh_presets()
        self._update_run_actions()
        if self.theme is not None:
            self.theme.changed.connect(self._on_theme_changed)

    def _default_size(self) -> QSize:
        screen = QGuiApplication.primaryScreen()
        if screen is None:  # pragma: no cover - headless without a screen
            return DEFAULT_SIZE
        area = screen.availableGeometry()
        return fit_to_screen(DEFAULT_SIZE, QSize(area.width(), area.height()),
                             chrome=self.window_chrome())

    def window_chrome(self) -> QSize:
        """Title bar plus borders: what the frame adds around the client area."""
        style = self.style()
        border = style.pixelMetric(QStyle.PixelMetric.PM_MdiSubWindowFrameWidth, None, self)
        title = style.pixelMetric(QStyle.PixelMetric.PM_TitleBarHeight, None, self)
        return QSize(2 * border, title + 2 * border)

    # ================================================================= layout
    def _build_actions(self) -> None:
        def make(name: str, key: str, shortcut: str | QKeySequence | None = None,
                 icon: str = "", checkable: bool = False) -> QAction:
            action = QAction(self)
            action.setObjectName(name)
            action.setProperty("labelKey", key)
            if shortcut is not None:
                action.setShortcut(QKeySequence(shortcut))
            if icon:
                theme.set_icon(action, icon, "text", TOOLBAR_ICON)
            action.setCheckable(checkable)
            self.addAction(action)
            return action

        self.act_add_files = make("addFiles", "gui.action.add_files", QKeySequence.StandardKey.Open, "add-file")
        self.act_add_folder = make("addFolder", "gui.action.add_folder", "Ctrl+Shift+O", "add-folder")
        self.act_paste = make("paste", "gui.action.paste", QKeySequence.StandardKey.Paste)
        self.act_exit = make("exit", "gui.action.exit", "Alt+F4")
        self.act_remove = make("remove", "gui.action.remove", QKeySequence.StandardKey.Delete, "remove")
        self.act_clear_finished = make("clearFinished", "gui.action.clear_finished", "Ctrl+Shift+Del",
                                       "trash")
        self.act_clear_all = make("clearAll", "gui.action.clear_all")
        self.act_select_all = make("selectAll", "gui.action.select_all", QKeySequence.StandardKey.SelectAll)
        self.act_retry_failed = make("retryFailed", "gui.action.retry_failed", "Ctrl+R", "retry")
        self.act_rename = make("renameOutput", "gui.action.rename_output", "F2")
        self.act_start = make("start", "gui.action.start", "Ctrl+Return", "start")
        self.act_cancel = make("cancel", "gui.action.cancel", "Esc", "cancel")
        self.act_force_stop = make("forceStop", "gui.action.force_stop")
        self.act_pause = make("pause", "gui.action.pause", icon="pause", checkable=True)
        self.act_pdf_tools = make("pdfTools", "gui.action.pdf_tools")
        self.act_pdf_tools.setEnabled(False)          # v2.1
        self.act_backends = make("backends", "gui.action.backends", icon="package")
        self.act_presets = make("presets", "gui.action.presets", icon="layers")
        self.act_formats = make("formats", "gui.action.formats", "F1", "help")
        self.act_history = make("history", "gui.action.history", "Ctrl+H", "history")
        self.act_settings = make("settings", "gui.action.settings", "Ctrl+,", "settings")
        self.act_open_output = make("openOutput", "gui.action.open_output", "Ctrl+Shift+E", "open")
        self.act_open_config = make("openConfig", "gui.action.open_config")
        self.act_options_pane = make("optionsPane", "gui.action.options_pane", "Ctrl+Shift+P",
                                     checkable=True)
        self.act_options_pane.setChecked(True)
        self.act_log = make("log", "gui.action.log", "Ctrl+`", "log", checkable=True)
        self.act_theme = make("theme", "gui.action.theme",
                              icon=THEME_ICONS.get(getattr(self.theme, "mode", "system"), "auto"))
        self.act_shortcuts = make("shortcuts", "gui.action.shortcuts")
        self.act_about = make("about", "gui.action.about", icon="info")
        self.act_everything_pdf = make("everythingPdf", "gui.action.everything_pdf", "Alt+P")
        self.act_copy_error = make("copyError", "gui.ctx.copy_error", "Ctrl+Shift+C")

        self.lang_actions: dict[str, QAction] = {}
        group = QActionGroup(self)
        group.setExclusive(True)
        for lang in i18n.LANGUAGES:
            action = QAction(self)
            action.setCheckable(True)
            action.setProperty("labelKey", f"gui.lang.{lang}")
            action.setData(lang)
            action.setChecked(lang == i18n.get_language())
            action.triggered.connect(lambda _checked=False, code=lang: self.set_language(code))
            group.addAction(action)
            self.lang_actions[lang] = action

        self.theme_actions: dict[str, QAction] = {}
        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        for mode in ("system", "light", "dark"):
            action = QAction(self)
            action.setCheckable(True)
            action.setProperty("labelKey", f"gui.theme.{mode}")
            action.setData(mode)
            action.setChecked(mode == getattr(self.theme, "mode", "system"))
            action.triggered.connect(lambda _checked=False, m=mode: self.set_theme(m))
            theme_group.addAction(action)
            self.theme_actions[mode] = action

        self.sort_actions: dict[str, QAction] = {}
        for key in SORT_KEYS:
            action = QAction(self)
            action.setProperty("labelKey", f"gui.sort.{key}")
            action.triggered.connect(lambda _checked=False, k=key: self.model.sort_jobs(k))
            self.sort_actions[key] = action

        self.preset_actions: list[QAction] = []
        for number in range(1, 10):
            action = QAction(self)
            action.setShortcut(QKeySequence(f"Ctrl+{number}"))
            action.triggered.connect(lambda _checked=False, n=number: self.apply_preset_hotkey(n))
            self.addAction(action)
            self.preset_actions.append(action)

        self.act_add_files.triggered.connect(self.choose_files)
        self.act_add_folder.triggered.connect(self.choose_folder)
        self.act_paste.triggered.connect(self.paste_from_clipboard)
        self.act_exit.triggered.connect(self.close)
        self.act_remove.triggered.connect(lambda: self.remove_jobs(self.view.selected_job_ids()))
        self.act_clear_finished.triggered.connect(self.clear_finished)
        self.act_clear_all.triggered.connect(self.clear_all)
        self.act_select_all.triggered.connect(self._select_all)
        self.act_retry_failed.triggered.connect(self.retry_failed)
        self.act_rename.triggered.connect(self.rename_selected_output)
        self.act_start.triggered.connect(self.start_batch)
        self.act_cancel.triggered.connect(self.cancel_batch)
        self.act_force_stop.triggered.connect(lambda: self.cancel_batch(force=True))
        self.act_pause.toggled.connect(self.set_paused)
        self.act_pause.toggled.connect(self._apply_pause_label)
        self.act_backends.triggered.connect(lambda: self.open_dialog("backends"))
        self.act_presets.triggered.connect(lambda: self.open_dialog("preset_editor"))
        self.act_formats.triggered.connect(lambda: self.open_dialog("formats"))
        self.act_history.triggered.connect(lambda: self.open_dialog("history"))
        self.act_settings.triggered.connect(self.open_settings)
        self.act_open_output.triggered.connect(self.open_output_folder)
        self.act_open_config.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.config_dir()))))
        self.act_options_pane.toggled.connect(self.set_options_pane_visible)
        self.act_theme.triggered.connect(self.cycle_theme)
        self.act_shortcuts.triggered.connect(self.show_shortcuts)
        self.act_about.triggered.connect(lambda: self.open_dialog("about"))
        self.act_everything_pdf.triggered.connect(self.everything_to_pdf)
        self.act_copy_error.triggered.connect(
            lambda: self.copy_error(next(iter(self.view.selected_job_ids()), "")))

    def _select_all(self) -> None:
        self.view.selectAll()

    def _build_central(self) -> None:
        central = QWidget(self)
        central.setObjectName("centralPage")
        central.setProperty("role", "page")
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self.header)
        self.banner = Banner(central)
        banner_row = QHBoxLayout()
        banner_row.setContentsMargins(16, 12, 16, 0)
        banner_row.addWidget(self.banner)
        outer.addLayout(banner_row)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self.splitter.setObjectName("mainSplitter")
        self.splitter.setChildrenCollapsible(False)

        left = QWidget(self.splitter)
        left.setObjectName("queuePane")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(16, 12, 8, 12)
        left_layout.setSpacing(8)

        # Title row of the queue: "KUYRUK  12 dosya · 8 grup"  ...  [Hepsini PDF yap] [Bitenleri temizle]
        self.queue_header = QWidget(left)
        self.queue_header.setObjectName("queueHeader")
        header_row = QHBoxLayout(self.queue_header)
        header_row.setContentsMargins(2, 0, 0, 0)
        header_row.setSpacing(8)
        self.queue_title = QLabel(left)
        self.queue_title.setObjectName("queueTitle")
        self.queue_title.setProperty("role", "section")
        self.queue_hint = QLabel(left)
        self.queue_hint.setObjectName("queueHint")
        self.queue_hint.setProperty("role", "caption")
        header_row.addWidget(self.queue_title)
        header_row.addWidget(self.queue_hint)
        header_row.addStretch(1)

        self.everything_pdf_button = QPushButton(left)
        self.everything_pdf_button.setObjectName("everythingPdfButton")
        self.everything_pdf_button.setDefault(False)
        self.everything_pdf_button.setAutoDefault(False)
        self.everything_pdf_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.everything_pdf_button.setIcon(theme.file_badge_icon("pdf", 16))
        set_variant(self.everything_pdf_button, "ghost", "small")
        self.everything_pdf_button.clicked.connect(self.act_everything_pdf.trigger)
        header_row.addWidget(self.everything_pdf_button)
        self.clear_finished_button = QToolButton(left)
        self.clear_finished_button.setObjectName("clearFinishedButton")
        self.clear_finished_button.setDefaultAction(self.act_clear_finished)
        self.clear_finished_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.clear_finished_button.setCursor(Qt.CursorShape.PointingHandCursor)
        set_variant(self.clear_finished_button, "ghost", "small")
        header_row.addWidget(self.clear_finished_button)
        left_layout.addWidget(self.queue_header)

        self.stack = QStackedWidget(left)
        self.view = QueueView(self.stack)
        self.view.setModel(self.model)
        self.view.set_header_factory(self._make_group_header)
        self.drop_zone = DropZone(self.stack)
        self.stack.addWidget(self.drop_zone)
        self.stack.addWidget(self.view)
        left_layout.addWidget(self.stack, 1)

        self.options_pane = self._build_options_pane()
        # Without a floor the splitter opens the pane at ~200 px, which clips every option label.
        self.options_pane.setMinimumWidth(self.fontMetrics().height() * 20)
        self.splitter.addWidget(left)
        self.splitter.addWidget(self.options_pane)
        self.splitter.setStretchFactor(0, 62)
        self.splitter.setStretchFactor(1, 38)
        outer.addWidget(self.splitter, 1)

        self.status = StatusBar(central)
        # The run buttons live in the header (UI_REFRESH 5.1); the bar keeps the log toggle only.
        self.status.bind_actions(log=self.act_log)
        self.status.backendClicked.connect(lambda _bid: self.open_dialog("backends"))
        self.status.recurseToggled.connect(self._on_recurse_toggled)
        self.queue_summary = self.status.summary_label
        outer.addWidget(self.status)
        self.setCentralWidget(central)

        for action in (self.act_remove, self.act_rename):
            # Scoped to the queue: Del must not delete rows while the user types in an option field.
            self.removeAction(action)
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.view.addAction(action)

        self.view.removeRequested.connect(self.remove_jobs)
        self.view.retryRequested.connect(self.retry_jobs)
        self.view.openOutputRequested.connect(self.open_job_output)
        self.view.showInExplorerRequested.connect(self.show_job_in_explorer)
        self.view.copyErrorRequested.connect(self.copy_error)
        self.view.copyOutputPathRequested.connect(self.copy_output_paths)
        self.view.changeTargetRequested.connect(self.change_target_for)
        self.view.detailsRequested.connect(self.show_job_details)
        self.view.groupSelected.connect(self.select_group)
        # A pane that says "pick a group" right after a drop is a dead end: select the first group
        # as soon as one exists, and a surviving one after removals.
        self.model.rowsInserted.connect(self._schedule_group_autoselect)
        self.model.rowsRemoved.connect(self._schedule_group_autoselect)
        self.model.modelReset.connect(self._schedule_group_autoselect)
        self.drop_zone.filesDropped.connect(self.add_paths)
        self.drop_zone.presetChosen.connect(self.apply_preset_to_queue)
        self.drop_zone.presetFilesDropped.connect(
            lambda pid, p: self.add_paths(p, preset_id=pid, start=True))
        self.drop_zone.quickToolTriggered.connect(self.run_quick_tool)
        self.drop_zone.addFilesRequested.connect(self.choose_files)

    def _build_options_pane(self) -> QWidget:
        """UI_REFRESH 5.2 "Hedef ve seçenekler": target tiles, options and output as cards.

        The cards sit in a scroll area, so a short window scrolls the pane instead of squeezing it.
        """
        from PySide6.QtWidgets import QScrollArea

        from offconv.gui.widgets.ui_kit import Card, set_role, space

        pane = QWidget(self.splitter)
        pane.setObjectName("optionsPane")
        pane.setProperty("role", "page")
        outer = QVBoxLayout(pane)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea(pane)
        scroll.setObjectName("optionsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget(scroll)
        content.setObjectName("optionsContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(space(1), space(2), space(2), space(3))
        layout.setSpacing(space(3))
        scroll.setWidget(content)
        outer.addWidget(scroll)
        self.options_scroll = scroll

        self.options_title = QLabel(content)
        self.options_title.setObjectName("optionsTitle")
        self.options_title.setWordWrap(True)
        set_role(self.options_title, "section")
        layout.addWidget(self.options_title)

        def card(widget: QWidget, name: str) -> Card:
            frame = Card(parent=content)
            frame.setObjectName(name)
            frame.body.addWidget(widget)
            layout.addWidget(frame)
            return frame

        target_picker_cls = (load_widget_class("offconv.gui.widgets.target_picker", "TargetTiles")
                             or load_widget_class("offconv.gui.widgets.target_picker", "TargetPicker"))
        self.target_picker = target_picker_cls(content) if target_picker_cls else None
        if self.target_picker is not None:
            self.target_card = card(self.target_picker, "targetCard")
            self._connect_optional(self.target_picker, "targetChanged", self._on_pane_target_changed)
            self._connect_optional(self.target_picker, "unavailableClicked",
                                   lambda _b: self.open_dialog("backends"))

        options_form_cls = load_widget_class("offconv.gui.widgets.options_form", "OptionsForm")
        self.options_form = options_form_cls(content) if options_form_cls else None
        if self.options_form is not None:
            heading = getattr(self.options_form, "set_heading_visible", None)
            if heading is not None:
                heading(True)
            self.options_card = card(self.options_form, "optionsCard")
            self.options_card.setVisible(False)      # nothing to configure until a group is chosen
            self._connect_optional(self.options_form, "valuesChanged", self._on_options_changed)
            # PresetEditorDialog takes ``preset=``; a "save as" starts from a blank one.
            self._connect_optional(self.options_form, "saveAsPresetRequested",
                                   lambda _values: self.open_dialog("preset_editor"))
        else:
            self.options_placeholder = QLabel(content)
            self.options_placeholder.setWordWrap(True)
            self.options_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.options_placeholder)

        output_panel_cls = load_widget_class("offconv.gui.widgets.output_panel", "OutputPanel")
        self.output_panel = output_panel_cls(content) if output_panel_cls else None
        if self.output_panel is not None:
            self.output_card = card(self.output_panel, "outputCard")
            settings = self.session.settings
            setter = getattr(self.output_panel, "set_policy", None)
            if setter is not None:
                setter(settings.output)
            toggles = getattr(self.output_panel, "set_toggles", None)
            if toggles is not None:
                toggles(settings.open_folder_when_done, settings.sound_when_done)

            def toggles_changed(open_when_done: bool, sound_when_done: bool) -> None:
                settings.open_folder_when_done = bool(open_when_done)
                settings.sound_when_done = bool(sound_when_done)

            def preview_source() -> tuple[str, str, str | None, Any] | None:
                """The example name follows the selected group's first input and live target."""
                node = self._current_group
                snapshot = self.model.job(node.job_ids[0]) if node is not None and node.job_ids else None
                if snapshot is None or not snapshot.inputs or snapshot.route is None:
                    return None
                return (str(snapshot.inputs[0]), snapshot.target, snapshot.op, snapshot.route.arity)

            self._connect_optional(self.output_panel, "policyChanged", self._on_policy_changed)
            self._connect_optional(self.output_panel, "togglesChanged", toggles_changed)
            provider = getattr(self.output_panel, "set_preview_provider", None)
            if provider is not None:
                provider(preview_source)
                panel = self.output_panel
                refresh = getattr(panel, "refresh_preview", None)
                if self.target_picker is not None and refresh is not None:
                    # After the model regrouped; the panel is the timer's context, so a pane that
                    # is gone by then simply gets no call.
                    self._connect_optional(self.target_picker, "targetChanged",
                                           lambda *_args: QTimer.singleShot(0, panel, refresh))
        layout.addStretch(1)
        return pane

    @staticmethod
    def _connect_optional(widget: Any, signal_name: str, slot: Any) -> None:
        signal = getattr(widget, signal_name, None)
        if signal is not None and hasattr(signal, "connect"):
            signal.connect(slot)

    def _build_header(self) -> None:
        """UI_REFRESH 5.1: ``[mark] Offline Converter [Dosya ekle] [Klasör ekle] | ★ chips  ⏱ ⚙ ◐ ? [▶ Dönüştür]``.

        Every button is bound to an action, so shortcuts and enabled states live in one place.
        """
        self.header = AppHeader(self)
        self.act_add_files.setIconText(t("gui.toolbar.add_files"))
        self.act_add_folder.setIconText(t("gui.toolbar.add_folder"))
        self.header.add_action_button(self.act_add_files)
        self.header.add_action_button(self.act_add_folder)

        preset_bar_cls = load_widget_class("offconv.gui.widgets.preset_bar", "PresetBar")
        self.preset_bar = preset_bar_cls(self.header) if preset_bar_cls else None
        if self.preset_bar is not None:
            compact = getattr(self.preset_bar, "set_compact", None)
            if compact is not None:
                compact(True)
            self.header.set_preset_bar(self.preset_bar)
            self._connect_optional(self.preset_bar, "presetChosen", self.apply_preset_to_queue)
            self._connect_optional(self.preset_bar, "manageRequested",
                                   lambda: self.open_dialog("preset_editor"))
            self._connect_optional(self.preset_bar, "saveAsRequested",
                                   lambda: self.open_dialog("preset_editor"))
        else:
            spacer = QWidget(self.header)
            spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.header.set_preset_bar(spacer)

        for action in (self.act_history, self.act_settings, self.act_theme, self.act_formats):
            self.header.add_icon_button(action)
        self.convert_button = self.header.convert_button
        self.header.convertClicked.connect(self._on_convert_clicked)
        self._apply_toolbar_tooltips()

    def _on_convert_clicked(self) -> None:
        """The header's primary button: start the batch, or stop it while it runs."""
        if self.header.is_running():
            if self.act_cancel.isEnabled():
                self.act_cancel.trigger()
        elif self.act_start.isEnabled():
            self.act_start.trigger()

    def _apply_toolbar_tooltips(self) -> None:
        """The icon-only header buttons must still name themselves on hover."""
        for action, key in ((self.act_settings, "gui.action.settings"),
                            (self.act_theme, "gui.action.theme"),
                            (self.act_formats, "gui.action.formats"),
                            (self.act_history, "gui.action.history")):
            action.setToolTip(f"{t(key).rstrip('.…')}  {action.shortcut().toString()}".strip())

    def _build_menus(self) -> None:
        bar = self.menuBar()
        self.menu_file = bar.addMenu("")
        for action in (self.act_add_files, self.act_add_folder, self.act_paste):
            self.menu_file.addAction(action)
        self.menu_recent = self.menu_file.addMenu("")
        self.menu_file.addSeparator()
        self.menu_file.addAction(self.act_exit)

        self.menu_edit = bar.addMenu("")
        for action in (self.act_remove, self.act_clear_finished, self.act_clear_all,
                       self.act_select_all, self.act_retry_failed, self.act_rename):
            self.menu_edit.addAction(action)
        self.menu_sort = self.menu_edit.addMenu("")
        for action in self.sort_actions.values():
            self.menu_sort.addAction(action)

        self.menu_convert = bar.addMenu("")
        for action in (self.act_start, self.act_cancel, self.act_force_stop, self.act_pause,
                       self.act_everything_pdf):
            self.menu_convert.addAction(action)

        self.menu_tools = bar.addMenu("")
        for action in (self.act_pdf_tools, self.act_backends, self.act_presets, self.act_formats,
                       self.act_open_output, self.act_open_config, self.act_history):
            self.menu_tools.addAction(action)

        self.menu_view = bar.addMenu("")
        self.menu_view.addAction(self.act_options_pane)
        self.menu_view.addAction(self.act_log)
        self.menu_theme = self.menu_view.addMenu("")
        for action in self.theme_actions.values():
            self.menu_theme.addAction(action)
        self.menu_language = self.menu_view.addMenu("")
        for action in self.lang_actions.values():
            self.menu_language.addAction(action)

        self.menu_help = bar.addMenu("")
        self.menu_help.addAction(self.act_shortcuts)
        self.menu_help.addAction(self.act_about)
        self.menu_recent.aboutToShow.connect(self._fill_recent_menu)

    def _build_log_dock(self) -> None:
        self.log_panel = LogPanel(self)
        self.log_panel.load_ring()
        self.log_panel.openLogFolderRequested.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.logs_dir()))))
        self.log_dock = QDockWidget(self)
        self.log_dock.setObjectName("logDock")
        self.log_dock.setWidget(self.log_panel)
        self.log_dock.setAllowedAreas(Qt.DockWidgetArea.BottomDockWidgetArea)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.log_dock)
        self.log_dock.hide()
        self.act_log.toggled.connect(self.log_dock.setVisible)
        self.act_log.toggled.connect(self._size_log_dock)
        self.log_dock.visibilityChanged.connect(self._on_log_visibility)
        self._log_dock_sized = False

    def _size_log_dock(self, visible: bool) -> None:
        """The first time the log opens it takes ~12 lines, not half of the window."""
        if visible and not self._log_dock_sized:
            self._log_dock_sized = True
            height = self.fontMetrics().height() * 13
            QTimer.singleShot(0, lambda: self.resizeDocks([self.log_dock], [height],
                                                          Qt.Orientation.Vertical))

    def _on_log_visibility(self, visible: bool) -> None:
        if bool(visible) != self.act_log.isChecked():
            self.act_log.setChecked(bool(visible))

    def _connect_bridge(self) -> None:
        self.bridge.jobAdded.connect(self.on_job_added)
        self.bridge.jobChanged.connect(self.on_job_changed)
        self.bridge.jobRemoved.connect(self.on_job_removed)
        self.bridge.batchStarted.connect(self.on_batch_started)
        self.bridge.batchDone.connect(self.on_batch_done)
        self.bridge.logLine.connect(lambda _job, level, line: self.log_panel.append(level, line))

    # ============================================================== group rows
    def _make_group_header(self, node: GroupNode) -> GroupHeader:
        header = GroupHeader(self.view)
        header.set_group(node.category, len(node.job_ids))
        targets = self.session.registry.common_targets(self.model.source_formats(node))
        header.set_targets(targets, (node.target, node.op))
        snapshot = self.model.job(node.job_ids[0]) if node.job_ids else None
        if snapshot is not None:
            missing = snapshot.route.missing_backends if snapshot.route is not None else ()
            header.set_route(self._route_badge(snapshot), snapshot.fidelity, missing)
        key = node.key
        header.targetChanged.connect(
            lambda target, op, k=key: QTimer.singleShot(
                0, lambda: self.model.set_group_target(k, target, op)))
        header.unavailableClicked.connect(lambda _b: self.open_dialog("backends"))
        header.routeClicked.connect(lambda: self.open_dialog("backends"))
        return header

    def _route_badge(self, snapshot: JobSnapshot) -> str:
        """``PowerPoint`` (the engine behind the last step); the header appends the fidelity."""
        route = snapshot.route
        if route is None:
            return ""
        for backend_id in route.last.capability.requires:
            try:
                return self.session.backends.label(backend_id)
            except KeyError:
                continue
        return route.last.converter_id

    # =============================================================== inputs
    def choose_files(self) -> list[Path]:
        files, _filter = QFileDialog.getOpenFileNames(self, t("gui.dialog.add_files"), "",
                                                      t("gui.dialog.all_files"))
        chosen = [Path(f) for f in files]
        if chosen:
            self.add_paths(chosen)
        return chosen

    def choose_folder(self) -> Path | None:
        folder = QFileDialog.getExistingDirectory(self, t("gui.dialog.add_folder"))
        if not folder:
            return None
        path = Path(folder)
        self.add_paths([path])
        return path

    def paste_from_clipboard(self) -> list[Path]:
        """Ctrl+V: file URLs from Explorer, or a clipboard image saved as a PNG in the session temp."""
        clipboard = QGuiApplication.clipboard()
        mime = clipboard.mimeData() if clipboard is not None else None
        if mime is None:
            return []
        if mime.hasUrls():
            found = [Path(url.toLocalFile()) for url in mime.urls() if url.toLocalFile()]
            if found:
                self.add_paths(found)
                return found
        if mime.hasImage():
            image = clipboard.image()
            if not image.isNull():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                target = self.session.engine.session_tmp / f"clipboard-{stamp}.png"
                target.parent.mkdir(parents=True, exist_ok=True)
                if image.save(str(target), "PNG"):
                    self.add_paths([target])
                    return [target]
        return []

    def expand(self, inputs: Iterable[Path]) -> list[tuple[Path, Path | None]]:
        """``(file, dropped folder or None)`` - the GUI needs the files to pick a target per format."""
        recurse = bool(self.session.settings.recurse_folders)
        result: list[tuple[Path, Path | None]] = []
        seen: set[str] = set()
        for raw in inputs:
            path = Path(raw)
            if path.is_dir():
                walker = path.rglob("*") if recurse else path.glob("*")
                for file in sorted((p for p in walker if p.is_file()),
                                   key=lambda p: [s.lower() for s in p.parts]):
                    key = str(file).lower()
                    if key not in seen:
                        seen.add(key)
                        result.append((file, path))
            elif path.is_file():
                key = str(path).lower()
                if key not in seen:
                    seen.add(key)
                    result.append((path, None))
        return result

    def default_target_for(self, path: Path) -> tuple[str, str | None]:
        """Remembered target, then ``registry.suggest``, then the category default."""
        fmt = F.by_extension(path)
        source = fmt.id if fmt is not None else ""
        if not source:
            return ("pdf", None)
        remembered = self.session.settings.remembered_target(source)
        if remembered is not None:
            route = self.session.registry.resolve(source, remembered[0], op=remembered[1])
            if route is not None:
                return remembered
        suggestions = self.session.registry.suggest(source, self.session.history)
        if suggestions:
            return suggestions[0].key
        return registry_mod.default_target(source)

    def add_paths(self, inputs: Iterable[Path], *, target: str | None = None, op: str | None = None,
                  preset_id: str | None = None, combine: bool = False, start: bool = False) -> list[Any]:
        """Expand, group by target and submit; each group keeps a sensible default target."""
        expanded = self.expand(inputs)
        if not expanded:
            return []
        preset = self.session.presets.get(preset_id) if preset_id else None
        if preset is not None:
            target, op, combine = preset.target, preset.op, combine or preset.combine
        buckets: dict[tuple[str, str | None, Path | None], list[Path]] = {}
        for file, root in expanded:
            key_target = (target, op) if target else self.default_target_for(file)
            buckets.setdefault((key_target[0], key_target[1], root), []).append(file)
        snapshots: list[Any] = []
        folder_counts = self._folder_counts(expanded)
        for (bucket_target, bucket_op, root), files in buckets.items():
            payload: list[Path] = files
            recurse = False
            if root is not None and len(files) == folder_counts.get(root, -1):
                # Every file of the dropped folder shares this target: submit the folder itself so
                # the engine keeps the root for mirror_tree.
                payload = [root]
                recurse = bool(self.session.settings.recurse_folders)
            try:
                snapshots.extend(self.session.engine.submit(
                    payload, bucket_target, op=bucket_op, preset=preset, combine=combine,
                    recurse=recurse))
            except (ValueError, RuntimeError) as exc:
                log.warning("submit failed: %s", exc)
                self.banner.show_message(str(exc), warning=True)
        if any(root is not None for _f, root in expanded):
            self.status.show_recurse_toggle(True, self.session.settings.recurse_folders)
        self._update_stack()
        if start:
            self.start_batch()
        return snapshots

    @staticmethod
    def _folder_counts(expanded: Sequence[tuple[Path, Path | None]]) -> dict[Path, int]:
        counts: dict[Path, int] = {}
        for _file, root in expanded:
            if root is not None:
                counts[root] = counts.get(root, 0) + 1
        return counts

    def _on_recurse_toggled(self, checked: bool) -> None:
        self.session.settings.recurse_folders = bool(checked)

    # =============================================================== drag/drop
    def dragEnterEvent(self, event: Any) -> None:
        if event.mimeData() is not None and event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.overlay.show_over(self)

    def dragMoveEvent(self, event: Any) -> None:
        if event.mimeData() is not None and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragLeaveEvent(self, event: Any) -> None:
        self.overlay.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: Any) -> None:
        self.overlay.hide()
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return
        found = [Path(url.toLocalFile()) for url in mime.urls() if url.toLocalFile()]
        if found:
            event.acceptProposedAction()
            self.add_paths(found)

    # ============================================================ engine events
    def on_job_added(self, snapshot: JobSnapshot) -> None:
        self.model.add_job(snapshot)
        self._update_stack()

    def on_job_changed(self, snapshot: JobSnapshot) -> None:
        self.model.update_job(snapshot)

    def on_job_removed(self, job_id: str) -> None:
        self.model.remove_job(job_id)
        self._update_stack()

    def on_batch_started(self, _payload: dict) -> None:
        self._batch_started_at = time.time()
        self._ensure_tray()
        self._update_run_actions()

    def on_batch_done(self, payload: dict) -> None:
        counts = {k: int(v) for k, v in payload.items() if isinstance(v, (int, float))}
        done = counts.get("done", 0)
        failed = counts.get("failed", 0)
        self.taskbar.set_state(self._hwnd(), integration.TBPF_ERROR if failed
                               else integration.TBPF_NOPROGRESS)
        self.setWindowTitle(APP_NAME)
        self._remember_targets()
        buttons: list[tuple[str, Any]] = [(t("gui.done.open_folder"), self.open_output_folder)]
        if failed:
            buttons.append((t("gui.done.retry_failed"), self.retry_failed))
            buttons.append((t("gui.done.show_errors"), self.show_first_error))
        self.banner.show_message(t("gui.done.banner", done=done, failed=failed), buttons,
                                 warning=bool(failed))
        if self.session.settings.sound_when_done:
            self._beep()
        app = QApplication.instance()
        if app is not None:
            app.alert(self, 0)
        if self.session.settings.toast_when_done and not self.isActiveWindow():
            self._toast(done, failed)
        if self.session.settings.open_folder_when_done:
            self.open_output_folder()
        self._update_run_actions()

    def _remember_targets(self) -> None:
        for snapshot in self.model.snapshots():
            if snapshot.state is JobState.DONE and snapshot.source_format:
                self.session.settings.remember_target(snapshot.source_format, snapshot.target,
                                                      snapshot.op)
            if snapshot.outputs:
                self._last_output_dir = Path(snapshot.outputs[0]).parent

    @staticmethod
    def _beep() -> None:
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_OK)
        except Exception as exc:  # pragma: no cover - not Windows
            log.debug("no completion sound: %s", exc)

    def _ensure_tray(self) -> QSystemTrayIcon | None:
        if self._tray is not None or not QSystemTrayIcon.isSystemTrayAvailable():
            return self._tray
        self._tray = QSystemTrayIcon(theme.icon("app", "accent", 32), self)
        self._tray.setToolTip(APP_NAME)
        self._tray.messageClicked.connect(self.open_output_folder)
        self._tray.show()
        return self._tray

    def _toast(self, done: int, failed: int) -> None:
        tray = self._ensure_tray()
        if tray is None:
            return
        tray.showMessage(t("gui.done.title"), t("gui.done.toast", done=done, failed=failed),
                         QSystemTrayIcon.MessageIcon.Information, 6000)
        QTimer.singleShot(8000, self._drop_tray)

    def _drop_tray(self) -> None:
        if self._tray is not None:
            self._tray.hide()
            self._tray.deleteLater()
            self._tray = None

    # ============================================================ batch control
    def start_batch(self) -> None:
        """Ctrl+Enter: show preflight warnings once, then dispatch."""
        warnings = self.session.engine.preflight()
        if warnings and not self._preflight_shown:
            self._preflight_shown = True
            keys = sorted({key for values in warnings.values() for key in values})
            text = " · ".join(t(k) if i18n.has_key(k) else k for k in keys)
            self.banner.show_message(f"{t('gui.preflight.title')}: {text}",
                                     [(t("gui.preflight.continue"), self._start_now)], warning=True)
            return
        self._start_now()

    def _start_now(self) -> None:
        self.banner.hide()
        if self.session.settings.clear_done_on_start:
            self.session.engine.clear_finished()
        self.session.engine.start()
        self._update_run_actions()

    def cancel_batch(self, *, force: bool = False) -> None:
        if self.session.engine.running and self.session.settings.confirm_close_while_running:
            answer = QMessageBox.question(self, t("gui.confirm.cancel.title"), t("gui.confirm.cancel.text"))
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.session.engine.cancel(force=force)
        self._update_run_actions()

    def _apply_pause_label(self, paused: bool) -> None:
        self.act_pause.setText(t("gui.action.resume" if paused else "gui.action.pause"))

    def set_paused(self, paused: bool) -> None:
        if paused:
            self.session.engine.pause()
        else:
            self.session.engine.resume()
        self._update_run_actions()

    def _update_run_actions(self) -> None:
        engine = self.session.engine
        running = engine.running
        has_jobs = not self.model.is_empty()
        self.act_start.setEnabled(has_jobs and not running)
        self.act_cancel.setEnabled(running or engine.batch_active)
        self.act_force_stop.setEnabled(running)
        self.act_pause.setEnabled(has_jobs)
        self.act_retry_failed.setEnabled(
            any(s.state is JobState.FAILED for s in self.model.snapshots()))
        stoppable = running or engine.batch_active
        self.header.set_convert_state(
            running=bool(stoppable), count=self.model.pending_count(),
            enabled=bool(self.act_cancel.isEnabled() if stoppable
                         else self.act_start.isEnabled() and self.model.pending_count() > 0),
            shortcut=self.act_start.shortcut().toString(QKeySequence.SequenceFormat.NativeText))

    def _refresh_status(self) -> None:
        progress = self.session.engine.batch_progress()
        self.status.set_progress(progress)
        counts = self.model.counts()
        summary = (t("gui.queue.summary", files=counts["files"], groups=counts["groups"],
                     size=human_size(counts["size"])) if counts["files"] else "")
        self.status.set_summary(summary)
        if self.session.engine.running:
            percent = round(float(progress.get("fraction") or 0.0) * 100)
            self.setWindowTitle(t("gui.window.title_running", percent=percent, app=APP_NAME))
            if self.session.settings.taskbar_progress:
                self.taskbar.set_progress(self._hwnd(), float(progress.get("fraction") or 0.0))
        self._update_run_actions()

    def _hwnd(self) -> int:
        try:
            return int(self.winId())
        except Exception:  # pragma: no cover - offscreen platform
            return 0

    # ================================================================ job verbs
    def remove_jobs(self, job_ids: Sequence[str]) -> None:
        for job_id in list(job_ids):
            self.session.engine.remove(job_id)
        self._update_stack()

    def retry_jobs(self, job_ids: Sequence[str]) -> None:
        for job_id in list(job_ids):
            snapshot = self.session.engine.retry(job_id)
            if snapshot is not None:
                self.model.update_job(snapshot)
        self.session.engine.start()

    def retry_failed(self) -> None:
        self.retry_jobs([s.id for s in self.model.snapshots() if s.state is JobState.FAILED])

    def clear_finished(self) -> None:
        self.session.engine.clear_finished()
        self._update_stack()

    def clear_all(self) -> None:
        answer = QMessageBox.question(self, t("gui.confirm.clear_all.title"),
                                      t("gui.confirm.clear_all.text"))
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.remove_jobs(self.model.job_ids())

    def open_job_output(self, job_id: str) -> bool:
        snapshot = self.model.job(job_id)
        if snapshot is None or not snapshot.outputs:
            return False
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(snapshot.outputs[0]))))

    def show_job_in_explorer(self, job_id: str) -> bool:
        snapshot = self.model.job(job_id)
        if snapshot is None or not snapshot.outputs:
            return False
        return self.reveal(Path(snapshot.outputs[0]))

    @staticmethod
    def reveal(path: Path) -> bool:
        """``explorer /select,<path>`` (falls back to opening the parent folder)."""
        import subprocess

        try:
            subprocess.Popen(["explorer", f"/select,{path}"])
        except OSError as exc:
            log.debug("explorer /select failed: %s", exc)
            return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))))
        return True

    def copy_error(self, job_id: str) -> str:
        snapshot = self.model.job(job_id) if job_id else None
        if snapshot is None or snapshot.error is None:
            return ""
        error = snapshot.error
        text = "\n".join(x for x in (error.message, error.hint, error.detail) if x)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        return text

    def copy_output_paths(self, job_ids: Sequence[str]) -> str:
        lines: list[str] = []
        for job_id in job_ids:
            snapshot = self.model.job(job_id)
            if snapshot is None:
                continue
            lines.extend(str(p) for p in (snapshot.outputs or snapshot.planned_outputs))
        text = "\n".join(lines)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None and text:
            clipboard.setText(text)
        return text

    def change_target_for(self, job_ids: Sequence[str]) -> None:
        """Open the picker for a single file (the group header handles whole groups)."""
        if not job_ids:
            return
        snapshot = self.model.job(job_ids[0])
        if snapshot is None:
            return
        if self.target_picker is not None:
            targets = self.session.registry.targets_for(snapshot.source_format)
            setter = getattr(self.target_picker, "set_targets", None)
            if setter is not None:
                setter(targets, (snapshot.target, snapshot.op))
            self._pending_target_jobs = list(job_ids)
            self.act_options_pane.setChecked(True)
            return
        self.banner.show_message(t("gui.error.no_target"), warning=True)

    def show_job_details(self, job_id: str) -> None:
        snapshot = self.model.job(job_id)
        if snapshot is None:
            return
        if self.open_dialog("job_details", snapshot=snapshot) is None and snapshot.error is not None:
            QMessageBox.warning(self, t("gui.ctx.details"),
                                "\n\n".join(x for x in (snapshot.error.message, snapshot.error.hint,
                                                        snapshot.error.detail) if x))

    def show_first_error(self) -> None:
        failed = next((s for s in self.model.snapshots() if s.state is JobState.FAILED), None)
        if failed is not None:
            self.show_job_details(failed.id)

    def rename_selected_output(self) -> None:
        """F2: edit the Output cell of the current row (the engine applies it on commit)."""
        index = self.view.currentIndex()
        if not index.isValid():
            return
        self.view.edit(index.siblingAtColumn(COL_OUTPUT))

    # ================================================================= targets
    def _schedule_group_autoselect(self, *_args: Any) -> None:
        QTimer.singleShot(0, self.ensure_group_selected)

    def ensure_group_selected(self) -> None:
        """Keep a group current while the queue has any, so the options pane is never empty."""
        groups = self.model.groups()
        current = self._current_group
        if current is not None and current in groups:
            return
        if not groups:
            if current is not None:
                self.select_group(None)
            return
        first = groups[0]
        self.view.setCurrentIndex(self.model.group_index(first))
        self.select_group(first)

    def select_group(self, node: GroupNode | None) -> None:
        """A group (or one of its jobs) became current: feed the options pane."""
        self._current_group = node
        options_card = getattr(self, "options_card", None)
        if options_card is not None:
            options_card.setVisible(node is not None)
        if node is None:
            self.options_title.setText(t("gui.pane.options"))
            if self.target_picker is not None:
                setter = getattr(self.target_picker, "set_targets", None)
                if setter is not None:
                    setter([], None)         # back to "pick a group on the left"
            return
        self.options_title.setText(t("gui.pane.group", label=t("gui.group.label",
                                                               label=t(node.category.label_key),
                                                               count=len(node.job_ids))))
        snapshot = self.model.job(node.job_ids[0]) if node.job_ids else None
        if snapshot is None or snapshot.route is None:
            return
        if self.target_picker is not None:
            setter = getattr(self.target_picker, "set_targets", None)
            if setter is not None:
                setter(self.session.registry.common_targets(self.model.source_formats(node)),
                       (node.target, node.op))
        if self.options_form is not None:
            schema = snapshot.route.options_schema(self.session.registry)
            values: dict[str, Any] = {}
            for converter_id in snapshot.route.converter_ids:
                values.update(snapshot.options.get(converter_id, {}))
            setter = getattr(self.options_form, "set_schema", None)
            if setter is not None:
                setter(schema, values)
        if self.output_panel is not None:
            preview = getattr(self.output_panel, "set_preview", None)
            if preview is not None:
                preview(QueueModel.output_name(snapshot))

    def _on_pane_target_changed(self, target: str, op: object) -> None:
        pending = self._pending_target_jobs
        if pending:
            self.model.set_job_targets(list(pending), target, op if isinstance(op, str) else None)
            self._pending_target_jobs = []
            return
        if self._current_group is not None:
            self.model.set_group_target(self._current_group.key, target,
                                        op if isinstance(op, str) else None)

    def _on_options_changed(self, values: dict) -> None:
        if self._current_group is None:
            return
        self.session.engine.set_options(list(self._current_group.job_ids), dict(values))

    def _on_policy_changed(self, policy: Any) -> None:
        """The output panel changed: keep it as the default for everything submitted next."""
        self.session.settings.output = policy
        if policy.mode is OutputMode.FIXED_DIR and policy.base_dir:
            self._last_output_dir = Path(policy.base_dir)

    def everything_to_pdf(self) -> int:
        """Alt+P: set ``pdf`` on every group that can reach it."""
        changed = 0
        for node in self.model.groups():
            if node.target == "pdf" and node.op is None:
                continue
            reachable = {info.key for info in
                         self.session.registry.common_targets(self.model.source_formats(node))}
            if ("pdf", None) not in reachable:
                continue
            self.model.set_group_target(node.key, "pdf", None)
            changed += 1
        return changed

    def run_quick_tool(self, key: str) -> list[Any]:
        """A quick-tool tile: pick files, then submit them with that tool's target/op."""
        tool = QUICK_TOOLS_BY_KEY.get(key)
        if tool is None:
            return []
        files, _filter = QFileDialog.getOpenFileNames(self, t(tool.label_key), "",
                                                      t("gui.dialog.all_files"))
        if not files:
            return []
        return self.add_paths([Path(f) for f in files], target=tool.target, op=tool.op,
                              combine=tool.combine)

    # ================================================================= presets
    def _refresh_presets(self) -> None:
        pinned = self.session.presets.pinned(self.session.settings.pinned_presets)
        self.drop_zone.set_presets(pinned)
        if self.preset_bar is not None:
            setter = getattr(self.preset_bar, "set_presets", None)
            if setter is not None:
                setter(self.session.presets.all(), list(self.session.settings.pinned_presets))

    def apply_preset_hotkey(self, number: int) -> None:
        preset = self.session.presets.by_hotkey(number)
        if preset is not None:
            self.apply_preset_to_queue(preset.id)

    def apply_preset_to_queue(self, preset_id: str) -> int:
        """Re-target every queued job to the preset's target (and apply its options)."""
        preset = self.session.presets.get(preset_id)
        if preset is None:
            return 0
        job_ids = [s.id for s in self.model.snapshots() if not s.state.terminal]
        if not job_ids:
            return 0
        self.model.set_job_targets(job_ids, preset.target, preset.op)
        if preset.options:
            self.session.engine.set_options(job_ids, preset.options)
        return len(job_ids)

    # ================================================================= dialogs
    def open_dialog(self, name: str, **kw: Any) -> Any:
        """Open one of the other half's dialogs; ``None`` when it is not available."""
        target = DIALOG_CLASSES.get(name)
        if target is None:
            return None
        cls = load_widget_class(*target)
        if cls is None or not hasattr(cls, "open"):
            if name == "about":
                QMessageBox.about(self, APP_NAME, t("gui.about.text", app=APP_NAME, version=__version__))
                return True
            return None
        try:
            return cls.open(self, self.session, **kw)
        except Exception:
            log.exception("dialog %s failed", name)
            return None

    def open_settings(self) -> None:
        """Ctrl+, - the settings dialog, with its Integration tab wired to ``gui.integration``."""
        cls = load_widget_class(*DIALOG_CLASSES["settings"])
        if cls is None:
            self.open_dialog("settings")
        else:
            dialog = None
            try:
                dialog = cls(self, self.session)
                self.wire_settings_dialog(dialog)
                dialog.exec()
            except Exception:
                log.exception("dialog settings failed")
            finally:
                if dialog is not None:
                    dialog.deleteLater()
        self.set_language(self.session.settings.language)
        self.set_theme(self.session.settings.theme)
        self._refresh_presets()
        self._refresh_backends()

    # ============================================================ integration
    def run_first_run(self) -> Any:
        """First start: show the first-run dialog, keep its language, install the chosen items.

        Cancelling keeps the previous language (the dialog switches it live while open) and
        installs nothing.
        """
        previous = self.session.settings.language
        result = self.open_dialog("first_run")
        if not isinstance(result, dict):
            self.set_language(previous)
            return None
        language = str(result.get("language") or previous)
        self.set_language(language if language in i18n.LANGUAGES else previous)
        try:
            self.session.save_settings()
        except OSError as exc:
            log.warning("settings could not be saved after the first run: %s", exc)
        chosen = [key for key, on in dict(result.get("integration") or {}).items() if on]
        if chosen:
            self.install_integration(chosen, announce=True)
        return result

    def _integration_presets(self) -> list[Any]:
        """Pinned presets: they get their own Send To entry and context-menu sub-command."""
        try:
            return list(self.session.presets.pinned(self.session.settings.pinned_presets))
        except Exception as exc:
            log.warning("pinned presets unavailable for the integration: %s", exc)
            return []

    def _integration_problem(self, text: str) -> None:
        """Non-blocking: a warning banner in the window (and the log), never a crash."""
        log.warning("%s", text)
        self.banner.show_message(text, warning=True)

    def integration_status(self) -> dict[str, bool]:
        """``integration.status()``; empty when it cannot be read."""
        try:
            return {str(k): bool(v) for k, v in integration.status().items()}
        except Exception:
            log.exception("integration status unavailable")
            return {}

    def install_integration(self, items: Iterable[str], *, announce: bool = False) -> Any:
        """Install *items* (with the pinned presets); failures end up in the banner."""
        wanted = [item for item in dict.fromkeys(items) if item]
        if not wanted:
            return None
        try:
            report = integration.install(wanted, presets=self._integration_presets())
        except Exception as exc:
            log.exception("integration install failed")
            self._integration_problem(t("gui.integration.error", message=str(exc)))
            return None
        problems: list[str] = []
        if report.failed:
            items_text = ", ".join(f"{integration.item_label(item)} ({message})"
                                   for item, message in report.failed.items())
            problems.append(t("gui.integration.failed", items=items_text))
        if report.refused:
            labels = ", ".join(integration.item_label(item) for item in report.refused)
            problems.append(t("gui.integration.refused", items=labels,
                              reason=next(iter(report.refused.values()))))
        if problems:
            self._integration_problem(" ".join(problems))
        elif announce and report.installed:
            labels = ", ".join(integration.item_label(item) for item in report.installed)
            self.banner.show_message(t("gui.integration.installed", items=labels))
        return report

    def remove_integration(self, items: Iterable[str]) -> list[str]:
        try:
            return list(integration.remove(list(items)))
        except Exception as exc:
            log.exception("integration remove failed")
            self._integration_problem(t("gui.integration.error", message=str(exc)))
            return []

    def remove_all_integration(self) -> int:
        """Settings > Integration > Remove all: undo everything ``integration.json`` records."""
        try:
            count = int(integration.remove_all())
        except Exception as exc:
            log.exception("integration remove_all failed")
            self._integration_problem(t("gui.integration.error", message=str(exc)))
            return 0
        self.banner.show_message(t("gui.integration.removed", count=count))
        return count

    def apply_integration(self, wanted: dict[str, Any]) -> None:
        """Install the newly checked items and remove the unchecked ones that are installed."""
        current = self.integration_status()
        to_remove = [item for item, on in wanted.items() if not on and current.get(item)]
        to_install = [item for item, on in wanted.items() if on and not current.get(item)]
        if to_remove:
            self.remove_integration(to_remove)
        if to_install:
            self.install_integration(to_install)

    def wire_settings_dialog(self, dialog: Any) -> None:
        """Pre-fill the Integration tab and act on it.

        Like every other setting, the checkboxes take effect on Apply / OK (Cancel changes
        nothing); "Remove all" is a button and acts at once.  After either, the tab is refreshed
        from what is really installed.
        """
        setter = getattr(dialog, "set_integration", None)

        def refresh() -> None:
            if setter is not None:
                setter(self.integration_status())

        pending: dict[str, dict] = {}

        def changed(state: dict) -> None:
            pending["state"] = dict(state)

        def applied() -> None:
            state = pending.pop("state", None)
            if state is not None:
                self.apply_integration(state)
                refresh()

        def remove_all() -> None:
            pending.pop("state", None)
            self.remove_all_integration()
            refresh()

        refresh()
        for name, slot in (("integrationChanged", changed), ("settingsApplied", applied),
                           ("integrationRemoveAllRequested", remove_all)):
            signal = getattr(dialog, name, None)
            if signal is not None:
                signal.connect(slot)

    def show_shortcuts(self) -> None:
        rows = [
            (self.act_add_files, "gui.action.add_files"), (self.act_add_folder, "gui.action.add_folder"),
            (self.act_paste, "gui.action.paste"), (self.act_remove, "gui.action.remove"),
            (self.act_select_all, "gui.action.select_all"), (self.act_rename, "gui.action.rename_output"),
            (self.act_start, "gui.action.start"), (self.act_cancel, "gui.action.cancel"),
            (self.act_retry_failed, "gui.action.retry_failed"),
            (self.act_open_output, "gui.action.open_output"), (self.act_history, "gui.action.history"),
            (self.act_settings, "gui.action.settings"), (self.act_log, "gui.action.log"),
            (self.act_options_pane, "gui.action.options_pane"),
            (self.act_clear_finished, "gui.action.clear_finished"),
            (self.act_formats, "gui.action.formats"),
            (self.act_everything_pdf, "gui.action.everything_pdf"),
        ]
        text = "\n".join(f"{action.shortcut().toString():<18} {t(key)}" for action, key in rows)
        QMessageBox.information(self, t("gui.shortcuts.title"), text)

    def open_output_folder(self) -> bool:
        folder = self._last_output_dir
        if folder is None:
            policy = self.session.settings.output
            folder = Path(policy.base_dir) if policy.base_dir else None
        if folder is None:
            snapshot = next((s for s in self.model.snapshots() if s.planned_outputs), None)
            folder = Path(snapshot.planned_outputs[0]).parent if snapshot is not None else None
        if folder is None or not folder.exists():
            return False
        self.session.history.record_output_dir(folder)
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))

    def _fill_recent_menu(self) -> None:
        self.menu_recent.clear()
        try:
            folders = self.session.history.output_dirs(10)
        except Exception as exc:  # pragma: no cover - a broken history must not block the menu
            log.debug("recent output folders unavailable: %s", exc)
            folders = []
        if not folders:
            action = self.menu_recent.addAction(t("gui.menu.recent_empty"))
            action.setEnabled(False)
            return
        for folder in folders:
            action = self.menu_recent.addAction(str(folder))
            action.triggered.connect(
                lambda _checked=False, f=folder: QDesktopServices.openUrl(QUrl.fromLocalFile(str(f))))

    # ================================================================ backends
    def _refresh_backends(self) -> None:
        """Short captions in the bar, the full identity in the tooltip (Section 6.4).

        The badge itself says "PowerPoint"; hovering it spells out "Microsoft PowerPoint 16" and
        the executable path, or - when the probe failed - the translated reason and the install
        hint.  ``ProbeResult.reason`` is an i18n *key*, so it has to go through ``t()``.
        """
        badges: list[BackendBadge] = []
        for backend_id in BADGE_BACKENDS:
            try:
                status = self.session.backends.status(backend_id)
                label = self.session.backends.label(backend_id)
            except KeyError:
                continue
            lines = [f"{label} {status.version}".strip()]
            if status.available:
                if status.path:
                    lines.append(status.path)
            else:
                reason = t(status.reason) if status.reason else ""
                hint = self.session.backends.install_hint(backend_id)
                lines.extend(line for line in (reason, hint) if line)
            badges.append(BackendBadge(backend_id, badge_label(backend_id), status.available,
                                       "\n".join(lines)))
        self.status.set_backends(badges)

    # =================================================================== view
    def _update_stack(self) -> None:
        empty = self.model.is_empty()
        self.stack.setCurrentWidget(self.drop_zone if empty else self.view)
        # The hero says everything while the queue is empty; the title row belongs to the queue.
        self.queue_header.setVisible(not empty)
        self._update_run_actions()

    def set_options_pane_visible(self, visible: bool) -> None:
        self.options_pane.setVisible(bool(visible))

    def set_theme(self, mode: str) -> None:
        if self.theme is None:
            return
        self.theme.set_mode(mode)
        self.session.settings.theme = self.theme.mode
        action = self.theme_actions.get(self.theme.mode)
        if action is not None and not action.isChecked():
            action.setChecked(True)
        theme.set_icon(self.act_theme, THEME_ICONS.get(self.theme.mode, "auto"), "text", TOOLBAR_ICON)
        self.act_theme.setToolTip(f'{t("gui.action.theme")}: {t(f"gui.theme.{self.theme.mode}")}')

    def cycle_theme(self) -> str:
        self.set_theme(self.theme.next_mode())
        return self.theme.mode

    def _on_theme_changed(self) -> None:
        theme.dark_title_bar(self, self.theme.dark)
        self.view.viewport().update()
        self._refresh_backends()

    def set_language(self, lang: str) -> None:
        """Switch language and retranslate every open widget."""
        if lang not in i18n.LANGUAGES:
            return
        i18n.set_language(lang)
        self.session.settings.language = lang
        action = self.lang_actions.get(lang)
        if action is not None and not action.isChecked():
            action.setChecked(True)
        self.retranslate()
        self.languageChanged.emit(lang)

    # ==================================================================== i18n
    def retranslate(self) -> None:
        """Re-apply every user-visible string (Section 6.9)."""
        self.setWindowTitle(APP_NAME)
        for action in self.findChildren(QAction):
            key = action.property("labelKey")
            if key:
                action.setText(t(key))
        self.menu_file.setTitle(t("gui.menu.file"))
        self.menu_edit.setTitle(t("gui.menu.edit"))
        self.menu_convert.setTitle(t("gui.menu.convert"))
        self.menu_tools.setTitle(t("gui.menu.tools"))
        self.menu_view.setTitle(t("gui.menu.view"))
        self.menu_help.setTitle(t("gui.menu.help"))
        self.menu_recent.setTitle(t("gui.menu.recent_outputs"))
        self.menu_theme.setTitle(t("gui.action.theme"))
        self.menu_sort.setTitle(t("gui.action.sort"))
        self.menu_language.setTitle(t("gui.action.language"))
        self._apply_pause_label(self.act_pause.isChecked())
        for name, key in (("act_add_files", "gui.toolbar.add_files"),
                          ("act_add_folder", "gui.toolbar.add_folder"),
                          ("act_settings", "gui.toolbar.settings"),
                          ("act_theme", "gui.toolbar.theme"),
                          ("act_formats", "gui.toolbar.help"),
                          ("act_presets", "gui.toolbar.presets")):
            getattr(self, name).setIconText(t(key))
        self.queue_title.setText(t("gui.queue.title"))
        self.queue_hint.setText(t("gui.queue.hint"))
        self.everything_pdf_button.setText(t("gui.action.everything_pdf"))
        self.everything_pdf_button.setToolTip(
            f'{t("gui.action.everything_pdf")}  {self.act_everything_pdf.shortcut().toString()}')
        self._apply_toolbar_tooltips()
        if self.theme is not None:
            self.act_theme.setToolTip(f'{t("gui.action.theme")}: {t(f"gui.theme.{self.theme.mode}")}')
        self.select_group(self._current_group)
        self.log_dock.setWindowTitle(t("gui.log.title"))
        placeholder = getattr(self, "options_placeholder", None)
        if placeholder is not None:
            placeholder.setText(t("gui.pane.no_selection"))
        self.model.retranslate()
        for widget in (self.view, self.drop_zone, self.status, self.log_panel, self.banner,
                       self.preset_bar, self.target_picker, self.options_form, self.output_panel):
            retranslate = getattr(widget, "retranslate", None)
            if retranslate is not None:
                retranslate()
        self._refresh_backends()
        self._refresh_status()
        self._update_stack()

    # ================================================================ lifecycle
    def apply_launch(self, files: Sequence[Path] = (), *, target: str | None = None,
                     preset: str | None = None, start: bool = False) -> None:
        """Apply the command line (or a forwarded second launch)."""
        if files:
            self.add_paths([Path(f) for f in files], target=target, preset_id=preset, start=start)
        elif start:
            self.start_batch()

    def on_instance_message(self, payload: dict) -> None:
        """A second launch forwarded its argv over the local socket."""
        from offconv.gui.single_instance import raise_window

        raise_window(self)
        self.apply_launch([Path(f) for f in payload.get("files") or []],
                          target=payload.get("to"), preset=payload.get("preset"),
                          start=bool(payload.get("start")))

    def _restore_geometry(self) -> None:
        from PySide6.QtCore import QByteArray

        settings = self.session.settings
        if settings.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(settings.window_geometry.encode("ascii")))
        if settings.window_state:
            self.restoreState(QByteArray.fromBase64(settings.window_state.encode("ascii")))
        if settings.splitter_sizes:
            self.splitter.setSizes([int(x) for x in settings.splitter_sizes])
        else:
            self.splitter.setSizes(self.default_splitter_sizes())

    def default_splitter_sizes(self) -> list[int]:
        """The 62/38 split of Section 6.1 for the window's current width."""
        total = max(self.width(), MINIMUM_SIZE.width())
        left = int(total * 0.62)
        return [left, total - left]

    def _save_geometry(self) -> None:
        settings = self.session.settings
        settings.window_geometry = bytes(self.saveGeometry().toBase64()).decode("ascii")
        settings.window_state = bytes(self.saveState().toBase64()).decode("ascii")
        settings.splitter_sizes = list(self.splitter.sizes())

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self.overlay.isVisible():
            self.overlay.show_over(self)

    def closeEvent(self, event: Any) -> None:
        if (self.session.engine.running and self.session.settings.confirm_close_while_running
                and QMessageBox.question(self, t("gui.confirm.close.title"),
                                         t("gui.confirm.close.text"))
                != QMessageBox.StandardButton.Yes):
            event.ignore()
            return
        self._refresh_timer.stop()
        self._drop_tray()
        self._save_geometry()
        try:
            self.session.save_settings()
        except OSError as exc:
            log.warning("cannot save settings: %s", exc)
        super().closeEvent(event)
