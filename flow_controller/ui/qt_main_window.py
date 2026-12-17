"""Main window and Qt entry point.

The window has no title bar.  A sidebar runs down the left edge -- saved
sequences, a camera view, the links, the stops -- and the first row of the
rest carries the tabs, the run controls and the window's own three buttons.
Session signals supply the state; nothing here owns any of it.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor, QGuiApplication, QIcon, QKeySequence, QPainter, QPainterPath,
    QPen, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy, QSlider,
    QSplitter, QSplitterHandle, QStackedWidget, QTabBar, QTabWidget,
    QVBoxLayout, QWidget, QWidgetAction,
)

from .. import APP_VERSION
from ..core.optimiser_controller import OptimiserController
from ..core.session import (
    FlowSession, MANUAL_RAMP_S, SEQ_IDLE, SEQ_RECORDING, SEQ_REPLAYING)
from . import qt_config
from . import qt_icons
from . import qt_motion as motion
from . import qt_shortcuts
from . import qt_theme as theme
from .qt_connection_tab import ConnectionTab
from .qt_logging_tab import LoggingTab
from .qt_mexa import MexaTab
from .qt_operation_tab import (ClickLabel, OperationTab, RampOptions,
                               SafetyBar, SendPreview, row_changes,
                               typed_values)
from .qt_optimiser import OptimiserTab
from ..core.camera import DirectCamera
from ..core.recording_photo import RecordingPhoto
from .qt_camera import CameraTab
from .qt_sidebar import DEFAULT_WIDTH as SIDEBAR_WIDTH, Sidebar, hairline
from .qt_toast import ToastStack
from .qt_widgets import GlassBackdrop, GlassBar, StatusDot, label
from . import qt_win_frame

#: Time before a one-off status message clears.
MESSAGE_MS = 12000

#: Status fields and their initial text, in display order.
STATUS_FIELDS = (
    ('poll', 'poll  —'),
    ('log', 'log  OFF'),
    ('udp', 'LabVIEW  off'),
    ('seq', 'seq  idle'),
    ('graphs', 'graphs  idle'),
)

SEQ_WORDS = {SEQ_IDLE: 'idle', SEQ_RECORDING: 'RECORDING',
             SEQ_REPLAYING: 'REPLAYING'}

#: The key each batch command has until another is chosen in the settings
#: menu, by the name ``SafetyBar`` gives its button.
SAFETY_KEYS = dict(qt_shortcuts.DEFAULT_KEYS)

#: How long the send preview stays once nothing is holding it open: long
#: enough to read after one tap of the key.
PREVIEW_LINGER_MS = 2500

#: Height of the first row, and so of the sidebar's brand row beside it.
ROW_HEIGHT = 48

#: Width of each window button -- the width Windows gives its own.
WINDOW_BUTTON_WIDTH = 46

#: Icon and short label for each page, in tab order.  The tab widget keeps
#: the full names; these are what there is room for in the first row.
NAV = (('plug', 'Connection'), ('gauge', 'Operation'), ('chart', 'Graphs'),
       ('flask', 'NO Analyser'), ('camera', 'Camera'),
       ('sparkles', 'Bayesian Optimiser'))


class WindowButton(QAbstractButton):
    """Minimise, maximise / restore or close, drawn the way Windows draws them.

    Painted rather than styled so the marks are one crisp pixel wide at any
    display scaling, which a glyph from an icon font is not.  Close turns red
    under the pointer, as it does on every other window.
    """

    TIPS = {'minimise': 'Minimise', 'maximise': 'Maximise',
            'restore': 'Restore down', 'close': 'Close'}

    def __init__(self, kind, slot, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._top = 0
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip(self.TIPS[kind])
        self.clicked.connect(slot)
        self.pad(0)

    def kind(self):
        return self._kind

    def set_kind(self, kind):
        if kind != self._kind:
            self._kind = kind
            self.setToolTip(self.TIPS[kind])
            self.update()

    def pad(self, top, right=0):
        """Grow over the strip a maximised window hangs off the screen.

        The mark stays where it was; the button reaches the very corner, so
        throwing the pointer into the corner of the screen still closes.
        """
        self._top = top
        self.setFixedSize(theme.scale(WINDOW_BUTTON_WIDTH) + right,
                          theme.scale(ROW_HEIGHT) + top)

    def paintEvent(self, _event):
        painter = QPainter(self)
        hot = self.underMouse() and self.isEnabled()
        closing = self._kind == 'close'
        if hot and closing:
            painter.fillRect(self.rect(), QColor(
                '#a52619' if self.isDown() else '#c42b1c'))
        elif hot:
            painter.fillRect(self.rect(), QColor(
                255, 255, 255, 18 if self.isDown() else 26))
        painter.setPen(QPen(QColor('#ffffff') if hot and closing
                            else QColor(theme.TEXT_BRIGHT), 1))
        x = theme.scale(WINDOW_BUTTON_WIDTH) // 2 - 5 + 0.5
        y = self._top + theme.scale(ROW_HEIGHT) // 2 - 5 + 0.5
        if self._kind == 'minimise':
            painter.drawLine(QPointF(x, y + 5), QPointF(x + 10, y + 5))
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._kind == 'maximise':
            painter.drawRoundedRect(QRectF(x, y, 10, 10), 1.5, 1.5)
        elif self._kind == 'restore':
            painter.drawRoundedRect(QRectF(x, y + 2, 8, 8), 1.5, 1.5)
            back = QPainterPath()
            back.moveTo(x + 2.5, y)
            back.lineTo(x + 8, y)
            back.quadTo(x + 10, y, x + 10, y + 2)
            back.lineTo(x + 10, y + 7.5)
            painter.drawPath(back)
        else:
            painter.drawLine(QPointF(x, y), QPointF(x + 10, y + 10))
            painter.drawLine(QPointF(x + 10, y), QPointF(x, y + 10))


class MainWindow(QMainWindow):
    """Application shell, tabs and shutdown handling."""

    def __init__(self, session=None, parent=None):
        super().__init__(parent)
        self.session = session if session is not None else FlowSession(self)
        # Whether the window can be frosted depends on the platform, which is
        # only known once an application exists -- so the theme, built at
        # import, is asked again here.
        theme.apply()
        self.setWindowTitle(f'Alicat Flow Controller v{APP_VERSION}')
        self.setWindowIcon(QIcon(qt_icons.pixmap('flame', '#f5f5f5', 64,
                                                 stroke=2)))
        # Where Windows manages the window it has no title bar: the first row
        # does that job, and qt_win_frame keeps snapping and resizing native.
        # Anywhere else the window keeps the frame the platform gives it.
        self._native = qt_win_frame.is_native()
        if self._native:
            self.setWindowFlags(Qt.WindowType.Window
                                | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowSystemMenuHint
                                | Qt.WindowType.WindowMinMaxButtonsHint)
            if qt_win_frame.can_frost():
                # Has to be decided before the window exists and cannot be
                # changed afterwards, so it is set whenever frosting is
                # possible; the opaque look simply paints over it.
                self.setAttribute(
                    Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._resize_to_screen()

        # Keep chrome state outside widgets because re-theming replaces them.
        self._status_text = dict(STATUS_FIELDS)
        self._link_kind = 'idle'
        self._link_text = 'not connected'
        self._message = ''
        self._optimiser_text = ''
        #: A mode chosen during a run, waiting for the run to stop.
        self._pending_config = None
        self._theme_pending = False
        self._native_frame = False
        self._inset = 0
        self._sidebar_width = theme.scale(SIDEBAR_WIDTH)
        self._sidebar_camera = False
        self._camera_close_pending = False
        #: The key of each batch command, by button name.  Read from the
        #: config file here and changed by ``set_keys``; the theme's copy of
        #: the file is as old as the last change of appearance.
        self._keys = qt_shortcuts.from_config(qt_config.load()[0])
        #: Set all flows' own ramp: whether it is on, and its two figures.
        self._batch_ramp = qt_config.batch_ramp(qt_config.load()[0])
        self._send_unsent = 0
        #: What the fields held when the hold in progress began.
        self._send_snapshot = None
        #: The rows read when a hold was accepted, for the preview that follows.
        self._send_pending_rows = None
        #: Whether the hold in progress was started by the key.
        self._key_hold = False
        # The campaign and fitting worker outlive widgets replaced by a theme
        # rebuild. No embedded agent, live-control authority or IPC server is
        # started by the desktop application.
        self.optimiser = OptimiserController(
            self.session, self, preferences=QSettings('FlowController', 'Optimiser'))
        self.camera = DirectCamera(self)
        self.session.recording_photo = RecordingPhoto(self.session, self.camera)
        self.camera_tab = CameraTab(self.camera)

        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.setInterval(MESSAGE_MS)
        self._message_timer.timeout.connect(lambda: self.show_message(''))

        self._build_ui()
        self._build_shortcuts()
        # Window-level connections survive UI rebuilds without duplication.
        self._connect_session()
        self._sync_from_session()
        # Start once per window, after subscribers exist. UI rebuilds do not
        # restart a listener the operator has deliberately stopped.
        if not self.session._udp.listening:
            self.session.start_udp('127.0.0.1', 5056)

        if theme.CONFIG_ERROR:
            self.show_message(f'Appearance config ignored ({theme.CONFIG_ERROR}) '
                              '— using defaults.')

    def _resize_to_screen(self):
        """Open at the design size, or as much of it as the screen has."""
        width, height = theme.scale(1560), theme.scale(940)
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            room = screen.availableGeometry()
            width = min(width, room.width() - 48)
            height = min(height, room.height() - 48)
            self.resize(width, height)
            self.move(room.x() + (room.width() - width) // 2,
                      room.y() + (room.height() - height) // 2)
        else:
            self.resize(width, height)

    # ================================================================== #
    #  Construction                                                      #
    # ================================================================== #
    def _build_ui(self):
        """Rebuild the view from the current theme."""
        self.setStyleSheet(theme.STYLESHEET)
        # Prevent session updates from painting widgets being replaced.
        self._status_labels = None
        self._status_bar = None
        self._window_buttons = None

        # The one background everything sits on: left to the system's blur
        # when the look is frosted, one plain colour when it is opaque.
        root = GlassBackdrop(see_through=True)
        self._root_layout = QVBoxLayout(root)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(0)

        main = QWidget()
        column = QVBoxLayout(main)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_title_bar())
        column.addWidget(hairline())
        pages = self._build_tabs()
        column.addWidget(self._build_layout_bar())
        column.addWidget(pages, 1)
        column.addWidget(self._build_status_bar())

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setObjectName('ShellSplit')
        split.setHandleWidth(5)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_sidebar())
        split.addWidget(main)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([self._sidebar_width,
                        max(1, self.width() - self._sidebar_width)])
        split.splitterMoved.connect(self._remember_sidebar)
        self._split = split
        self._root_layout.addWidget(split, 1)

        self._window_buttons = self._build_window_buttons(root)
        # Confirmations of finished jobs stack above the status bar's
        # right-hand end.  Pages reach the stack through qt_toast.post.
        self.toasts = ToastStack(root)
        self.toasts.anchor_above(self._status_bar)
        # What a send would change, above the send button while it is
        # pointed at or held.
        self.send_preview = SendPreview(root)
        # setCentralWidget destroys the previous root and all it held.
        self.setCentralWidget(root)
        self._inset = -1
        self._fit_frame()
        # The toast of an export still being written went with the old root.
        self.logging_tab.restore_toasts()

        self._paint_link()
        self._paint_status()
        self._paint_run_buttons()

    def _build_title_bar(self):
        """The first row: tabs, the run controls, room for the window buttons."""
        bar = GlassBar(None)
        self.title_bar = bar
        bar.setObjectName('TitleBar')
        bar.setFixedHeight(theme.scale(ROW_HEIGHT))
        row = QHBoxLayout(bar)
        row.setContentsMargins(theme.PAD_MD, 0, 0, 0)
        row.setSpacing(theme.PAD_SM - 2)

        self._nav_tabs = motion.SlidingTabBar()
        self._nav_tabs.setObjectName('TitleTabs')
        self._nav_tabs.setDocumentMode(True)
        self._nav_tabs.setExpanding(False)
        self._nav_tabs.setDrawBase(False)
        self._nav_tabs.setUsesScrollButtons(False)
        self._nav_tabs.setIconSize(QSize(theme.scale(15), theme.scale(15)))
        self._nav_tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._nav_tabs.setAccessibleName('Application tabs')
        row.addWidget(self._nav_tabs)
        row.addStretch(1)

        self._log_button = QPushButton('Not logging')
        self._log_button.setObjectName('LogButton')
        self._log_button.setIconSize(QSize(theme.scale(13), theme.scale(13)))
        self._log_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._log_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._log_button.clicked.connect(self._toggle_logging)
        row.addWidget(self._log_button)

        # Settings: light or dark, frosted or opaque, how frosted, and the
        # keys of the batch commands.
        mode = QPushButton()
        mode.setObjectName('IconButton')
        mode.setIconSize(QSize(theme.scale(15), theme.scale(15)))
        mode.setFixedSize(theme.scale(30), theme.scale(28))
        mode.setCursor(Qt.CursorShape.PointingHandCursor)
        mode.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        mode.clicked.connect(self._show_appearance_menu)
        self._mode_button = mode
        self._paint_mode_button()
        row.addWidget(mode)
        # The window buttons float above this row (see _build_window_buttons);
        # this keeps the row's own controls out from under them.
        row.addSpacing(theme.PAD_SM + (3 * theme.scale(WINDOW_BUTTON_WIDTH)
                                       if self._native else theme.PAD_XS))
        return bar

    def _build_window_buttons(self, root):
        """Minimise, maximise and close, at the right-hand end of the first row.

        Children of the root rather than of the row, and raised, so they stay
        on top of anything that later covers the working area.
        """
        holder = QWidget(root)
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        self._min_btn = WindowButton('minimise', self.minimise)
        self._max_btn = WindowButton('maximise', self.toggle_maximised)
        self._close_btn = WindowButton('close', self.close)
        for button in (self._min_btn, self._max_btn, self._close_btn):
            line.addWidget(button)
        holder.setVisible(self._native)
        return holder

    def minimise(self):
        if not qt_win_frame.system_command(self, 'minimise'):
            self.showMinimized()

    def toggle_maximised(self):
        """Toggle maximised state.

        Handed to Windows where it manages the window, so the animation plays
        and the shell knows the window is maximised; Qt's own call moves a
        frameless window to the work area by hand.
        """
        zoomed = qt_win_frame.is_zoomed(self)
        if qt_win_frame.system_command(self, 'restore' if zoomed
                                       else 'maximise'):
            return
        if zoomed:
            self.showNormal()
        else:
            self.showMaximized()

    def _fit_frame(self):
        """Keep the content on the screen and the buttons in their corner.

        Maximised, Windows hangs the window's border off the screen on every
        side.  The content is padded by that much rather than the window
        shrunk, because a see-through window is painted at its full size.
        """
        holder = getattr(self, '_window_buttons', None)
        if holder is None:
            return
        zoomed = qt_win_frame.is_zoomed(self)
        inset = qt_win_frame.overhang(self)
        if inset != self._inset:
            self._inset = inset
            self._root_layout.setContentsMargins(inset, inset, inset, inset)
            self._min_btn.pad(inset)
            self._max_btn.pad(inset)
            self._close_btn.pad(inset, inset)
            holder.setFixedSize(
                3 * theme.scale(WINDOW_BUTTON_WIDTH) + inset,
                theme.scale(ROW_HEIGHT) + inset)
        self._max_btn.set_kind('restore' if zoomed else 'maximise')
        holder.move(self.width() - holder.width(), 0)
        holder.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_frame()

    def changeEvent(self, event):
        """Update custom chrome after any system window-state change."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._fit_frame()

    def showEvent(self, event):
        """Enable native behaviour after Qt creates the window handle."""
        super().showEvent(event)
        if self._native and not self._native_frame:
            self._native_frame = qt_win_frame.enable(self)
            qt_win_frame.set_backdrop(self, theme.FROSTED, theme.DARK)
            self._fit_frame()

    def _over_caption(self, x, y):
        """Whether client pixel ``(x, y)`` is an empty part of the first row.

        Dragging there moves the window and a double click maximises it, as
        on a title bar.  Anything that takes a click of its own -- a tab, a
        button, the edge of the sidebar -- is left alone.
        """
        ratio = self.devicePixelRatioF() or 1.0
        point = QPoint(int(x / ratio), int(y / ratio))
        if not 0 <= point.y() < theme.scale(ROW_HEIGHT) + max(self._inset, 0):
            return False
        widget = self.childAt(point)
        while widget is not None and widget is not self:
            if isinstance(widget, (QAbstractButton, QTabBar, QLineEdit,
                                   QSplitterHandle)):
                return False
            widget = widget.parentWidget()
        return True

    def nativeEvent(self, event_type, message):
        """Answer for the frame and the title bar the window does not have."""
        if self._native:
            answer = qt_win_frame.handle_native_event(
                self, event_type, message, self._over_caption)
            if answer is not None:
                return answer
        return super().nativeEvent(event_type, message)

    def _build_tabs(self):
        tabs = QTabWidget()
        tabs.setDocumentMode(True)

        self.connection_tab = ConnectionTab(self.session)
        self.operation_tab = OperationTab(self.session, optimiser=self.optimiser,
                                          camera=self.camera)
        self.optimiser_tab = OptimiserTab(self.optimiser)
        self.optimiser_pane = self.optimiser_tab.pane
        self.logging_tab = LoggingTab(self.session)
        self.mexa_tab = MexaTab(self.session.mexa)
        # '&&' because QTabBar reads a single '&' as a mnemonic marker and
        # renders it as an underline on the following letter.
        tabs.addTab(self.connection_tab, 'Connection && Assignment')
        tabs.addTab(self.operation_tab, 'Operation && Monitoring')
        tabs.addTab(self.logging_tab, 'Logging && Graphs')
        tabs.addTab(self.mexa_tab, 'NO Analyser')
        tabs.addTab(self.camera_tab, 'Camera')
        tabs.addTab(self.optimiser_tab, 'Bayesian Optimiser')
        self.operation_tab.camera_card.settings_requested.connect(
            lambda: tabs.setCurrentWidget(self.camera_tab))

        self.operation_tab.status.connect(self.show_message)
        self.operation_tab.unsent_changed.connect(self._paint_send_button)
        self.logging_tab.status.connect(self.show_message)
        # Seed graph state because its initial signal predates this connection.
        self.logging_tab.graphs_status.connect(
            lambda text: self._set_field('graphs', f'graphs  {text}'))
        self._set_field('graphs', f'graphs  {self.logging_tab.graphs_text()}')

        for index in range(tabs.count()):
            icon_name, short = NAV[index]
            icon = QIcon()
            icon.addPixmap(qt_icons.pixmap(icon_name, theme.TEXT_MUTED, 15),
                           QIcon.Mode.Normal, QIcon.State.Off)
            icon.addPixmap(qt_icons.pixmap(icon_name, theme.TEXT_BRIGHT, 15),
                           QIcon.Mode.Normal, QIcon.State.On)
            self._nav_tabs.addTab(icon, short)
            self._nav_tabs.setTabToolTip(
                index, tabs.tabText(index).replace('&&', '&'))
        tabs.tabBar().hide()
        self._nav_tabs.currentChanged.connect(tabs.setCurrentIndex)
        tabs.currentChanged.connect(self._nav_tabs.setCurrentIndex)
        self._tabs = tabs
        return tabs

    def _build_layout_bar(self):
        bar = GlassBar('bottom')
        self.layout_bar = bar
        row = QHBoxLayout(bar)
        row.setContentsMargins(theme.PAD_XS, 0, theme.PAD_MD, 0)
        self._layout_stack = QStackedWidget()
        self._layout_stack.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Maximum)
        for index in range(self._tabs.count()):
            page = self._tabs.widget(index)
            controls = getattr(page, 'panel_bar', None)
            if controls is None:
                controls = QWidget()
            else:
                page.layout().removeWidget(controls)
            self._layout_stack.addWidget(controls)
        row.addWidget(self._layout_stack, 1)
        self._tabs.currentChanged.connect(self._layout_stack.setCurrentIndex)
        self._tabs.currentChanged.connect(self._paint_layout_bar)
        self._layout_stack.setCurrentIndex(self._tabs.currentIndex())
        self._paint_layout_bar()
        return bar

    def _paint_layout_bar(self, *_args):
        """Hide the second row on a page that puts nothing in it."""
        page = self._tabs.currentWidget()
        self.layout_bar.setVisible(getattr(page, 'panel_bar', None) is not None)

    def _build_sidebar(self):
        """The sidebar, with the three batch buttons at its foot.

        The buttons are built together by ``SafetyBar`` so they share one
        arming rule, and stay in its order: the send, which has to be held,
        above the two stops.  Each carries its key.
        """
        stops = SafetyBar(self.session, self._send_held, vertical=True)
        self._safety = stops
        self._key_hints = {}
        self._key_tips = {}
        send = stops.buttons['SET ALL FLOWS']
        send.setText(' Set all flows')
        send.setObjectName('SideSend')
        send.setProperty('variant', 'plain')
        send.setIcon(qt_icons.icon('send', theme.ACCENT_LINE, 13))
        send.setIconSize(QSize(theme.scale(13), theme.scale(13)))
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._key_tips['SET ALL FLOWS'] = (
            'Hold to send every setpoint field to its controller. What '
            'would change is listed above the button while it is held')
        send.ready = self._send_ready
        send.hold_started.connect(self._on_send_hold)
        send.hold_cancelled.connect(self._on_send_release)
        send.hovered.connect(self._on_send_hover)
        self._send_button = send
        self._send_hint = self._key_hint(send, 'SET ALL FLOWS', 'plain')
        self._build_batch_ramp(stops, send)
        for key, text, name, icon_color in (
                ('ZERO FUEL', 'Zero fuel', 'StopFuel', theme.STOP_FUEL),
                ('ZERO ALL', 'Zero all', 'StopAll', '#ffffff')):
            button = stops.buttons[key]
            button.setText(f'  {text}')
            button.setObjectName(name)
            button.setIcon(qt_icons.icon('octagon', icon_color, 15))
            button.setIconSize(QSize(theme.scale(15), theme.scale(15)))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._key_tips[key] = button.toolTip().rstrip('.')
            self._key_hint(button, key, name)
        self._paint_keys()

        sidebar = Sidebar(self.session, self.camera, self.operation_tab, stops,
                          row_height=theme.scale(ROW_HEIGHT),
                          camera_open=self._sidebar_camera)
        sidebar.page_requested.connect(self._show_page)
        self.sidebar = sidebar
        return sidebar

    def _build_batch_ramp(self, stops, send):
        """Give the send its own ramp: a word on the button, figures beside.

        "Ramp off" or "Ramp on" is written before the button's key and is
        clicked to change.  While it is on the button gives up the right of
        its row to the figure and its unit, which lie in the tray the button
        sits in.  The row is no taller either way, so the stops do not move.
        """
        word = ClickLabel('', send)
        word.setObjectName('RampHint')
        word.setProperty('on', 'plain')
        word.clicked.connect(self._toggle_batch_ramp)
        send.layout().setSpacing(theme.scale(8))
        send.layout().insertWidget(1, word)
        self._ramp_hint = word

        tray = QFrame()
        tray.setObjectName('SendTray')
        line = QHBoxLayout(tray)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        column = stops.layout()
        place = column.indexOf(send)
        column.removeWidget(send)
        column.insertWidget(place, tray)
        # Narrow enough to leave the figures their room in the slimmest
        # sidebar; what the button says is fitted to the width it is given.
        send.setMinimumWidth(theme.scale(56))
        line.addWidget(send, 1)
        options = RampOptions(
            self._batch_ramp,
            {RampOptions.DURATION: qt_config.BATCH_RAMP_SECONDS,
             RampOptions.RATE: qt_config.BATCH_RAMP_RATE})
        options.changed.connect(self._on_batch_ramp_changed)
        line.addWidget(options)
        self._send_tray = tray
        self._ramp_options = options
        send.resized.connect(self._fit_send_text)
        self._paint_batch_ramp()

    def _paint_batch_ramp(self):
        """Dress the send's row for its ramp being on or off."""
        on = self._batch_ramp['on']
        self._ramp_hint.setText('Ramp on' if on else 'Ramp off')
        self._ramp_hint.setToolTip(
            'Set all flows ramps every line by the figure beside it, whatever '
            'each controller\'s own ramp setting. Click to turn this off.'
            if on else
            'Set all flows uses each controller\'s own ramp setting. Click to '
            'ramp every line together instead.')
        self._ramp_options.setVisible(on)
        for widget, name in ((self._ramp_hint, 'lit'),
                             (self._send_tray, 'open')):
            if widget.property(name) != on:
                widget.setProperty(name, on)
                widget.style().unpolish(widget)
                widget.style().polish(widget)
        self._fit_send_text()

    def _toggle_batch_ramp(self):
        self._send_button.cancel_hold()
        self.send_preview.hide()
        self._batch_ramp['on'] = not self._batch_ramp['on']
        self._paint_batch_ramp()
        self._save_batch_ramp()
        pace = self._ramp_pace()
        self.show_message(
            f'Set all flows will ramp every line {pace}, whatever each '
            'controller\'s own ramp setting.' if pace else
            'Set all flows uses each controller\'s own ramp setting again.')

    def _on_batch_ramp_changed(self):
        self._send_button.cancel_hold()
        self._batch_ramp.update(self._ramp_options.ramp())
        self._save_batch_ramp()

    def _save_batch_ramp(self):
        error = qt_config.save_batch_ramp(self._batch_ramp)
        if error:
            self.show_message(f'Could not save the ramp setting: {error}')

    def _ramp_args(self):
        """What ``send_all`` is told about the ramp: nothing while it is off."""
        ramp = self._batch_ramp
        if not ramp['on']:
            return {}
        if ramp['mode'] == RampOptions.RATE:
            return {'rate': ramp['rate']}
        return {'seconds': ramp['seconds']}

    def _ramp_pace(self):
        """``'over 10 s'`` or ``'at 0.5 SLPM/s'``, or ``''`` while it is off."""
        args = self._ramp_args()
        if 'seconds' in args:
            return f"over {args['seconds']:g} s"
        if 'rate' in args:
            return f"at {args['rate']:g} SLPM/s"
        return ''

    def _present_send(self, rows, state=SendPreview.IDLE):
        """Show the send's preview, saying how it would be ramped if it is."""
        args = self._ramp_args()
        if not args:
            self.send_preview.present(rows, self._send_button, state)
            return
        note = ('Every line arrives together. ' if 'seconds' in args else '')
        note += 'Each controller\'s own ramp setting is not used.'
        fast = self.operation_tab.lines_ramped_faster_than_protected(**args)
        if fast:
            note += (f" {', '.join(fast)} would move faster than the "
                     f'{MANUAL_RAMP_S:g} s a pilot or air line otherwise '
                     'takes.')
        self.send_preview.present(rows, self._send_button, state,
                                  ramp=self._ramp_pace(), ramp_note=note)

    def _fit_send_text(self):
        """Write as much of the send's name as its width has room for.

        Only while its ramp is on, when the button has given part of its row
        away.  Otherwise it says what it has always said.
        """
        button = getattr(self, '_send_button', None)
        if button is None or not hasattr(self, '_ramp_hint'):
            return
        count = f' · {self._send_unsent}' if self._send_unsent else ''
        text = f' Set all flows{count}'
        if self._batch_ramp['on']:
            line = button.layout()
            taken = (self._ramp_hint.sizeHint().width()
                     + self._send_hint.sizeHint().width() + line.spacing()
                     + line.contentsMargins().right()
                     + button.iconSize().width() + theme.scale(12 + 10))
            room = button.width() - taken
            metrics = button.fontMetrics()
            for name in (' Set all flows', ' Set all', ' Set', ''):
                text = (f'{name}{count}' if name
                        else f' {self._send_unsent}' if count else '')
                if metrics.horizontalAdvance(text) <= room:
                    break
        if button.text() != text:
            button.setText(text)

    def _key_hint(self, button, name, kind):
        """Write a batch button's key at its right-hand edge.

        A label inside the button, which lets clicks through.  ``kind`` picks
        its colour: a faint tone of whatever the button's own text is.
        """
        hint = QLabel('', button)
        hint.setObjectName('KeyHint')
        hint.setProperty('on', kind)
        hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        line = QHBoxLayout(button)
        line.setContentsMargins(0, 0, theme.scale(11), 0)
        line.addStretch(1)
        line.addWidget(hint)
        self._key_hints[name] = hint
        return hint

    def _paint_keys(self):
        """Write each command's key on its button and in its tooltip."""
        for name, hint in self._key_hints.items():
            key = qt_shortcuts.shown(self._keys.get(name, ''))
            hint.setText(key)
            tip = self._key_tips[name]
            self._safety.buttons[name].setToolTip(
                f'{tip} ({key}).' if key else f'{tip}.')

    def _remember_sidebar(self, *_args):
        self._sidebar_width = self._split.sizes()[0]

    def _show_page(self, name):
        page = {'connection': self.connection_tab,
                'operation': self.operation_tab,
                'logging': self.logging_tab, 'mexa': self.mexa_tab,
                'camera': self.camera_tab,
                'optimiser': self.optimiser_tab}.get(name)
        if page is not None:
            self._tabs.setCurrentWidget(page)

    # ================================================================== #
    #  Set all flows                                                     #
    # ================================================================== #
    def _send_rows(self):
        return self.operation_tab.send_rows()

    def _send_ready(self):
        """Asked by the send button as a hold begins: is there a change?

        Either way the preview goes up above the button, saying what would
        change or that nothing would.  What the fields hold is noted, so the
        send at the end of the hold is the one that was shown.
        """
        rows = self._send_rows()
        ready = any(row_changes(row) for row in rows)
        self._send_snapshot = typed_values(rows) if ready else None
        if ready:
            self._send_pending_rows = rows
        else:
            self._send_pending_rows = None
            self._present_send(rows)
            if not self._send_button.underMouse():
                self.send_preview.leave_after(PREVIEW_LINGER_MS)
        return ready

    def _on_send_hold(self):
        rows = self._send_pending_rows
        self._send_pending_rows = None
        if rows is None:
            rows = self._send_rows()
        self._present_send(rows, SendPreview.HOLDING)

    def _on_send_release(self):
        """Let go early: nothing is sent, and the preview stays to be read."""
        self._end_key_hold()
        self._send_snapshot = None
        self._present_send(self._send_rows())
        if not self._send_button.underMouse():
            self.send_preview.leave_after(PREVIEW_LINGER_MS)

    def _on_send_hover(self, over):
        """Pointing at the send button shows what it would change."""
        button = self._send_button
        if button.is_holding():
            return
        if over and button.isEnabled():
            self._present_send(self._send_rows())
        elif not over:
            self.send_preview.hide()

    def _send_held(self):
        """Held all the way across: send what the preview showed.

        If a field has changed since the hold began -- the calculator, a
        sequence step -- the preview was of something else, so nothing is
        sent and the preview shows the fields as they are now.
        """
        self._end_key_hold()
        snapshot, self._send_snapshot = self._send_snapshot, None
        rows = self._send_rows()
        if snapshot is None or typed_values(rows) != snapshot:
            self.send_preview.present(rows, self._send_button,
                                      SendPreview.STALE)
            self.send_preview.leave_after(PREVIEW_LINGER_MS)
            self.show_message('A setpoint field changed while Set all flows '
                              'was held. Nothing was sent.')
            return
        self.send_preview.hide()
        self.operation_tab.send_all(**self._ramp_args())

    # ================================================================== #
    #  Keys                                                              #
    # ================================================================== #
    def _build_shortcuts(self):
        """Give each batch command its key.

        Built once and kept through every rebuild.  A stop's key is a click
        on its button.  The send's key is a hold of its button: pressing it
        starts the bar, and letting go before the bar has crossed sends
        nothing.  All three have the buttons' arming rule.  The keys answer
        on every page and in every window of the application that is not
        shut out by a dialog; while a dialog is open they do nothing, as the
        buttons under it do nothing.
        """
        self._shortcuts = {}
        for name in SAFETY_KEYS:
            shortcut = QShortcut(QKeySequence(self._keys[name]), self)
            shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
            shortcut.setAutoRepeat(False)
            if name == 'SET ALL FLOWS':
                shortcut.activated.connect(self._key_send)
            else:
                shortcut.activated.connect(
                    lambda name=name: self._safety.buttons[name].click())
            self._shortcuts[name] = shortcut

    def _key_send(self):
        """The send's key has gone down: hold the button for as long.

        A shortcut says when its key goes down and not when it comes up, so
        for the length of the hold every event of the application is watched
        for the release that ends it.
        """
        if self._send_button.begin_hold():
            self._key_hold = True
            QApplication.instance().installEventFilter(self)

    def _end_key_hold(self):
        if self._key_hold:
            self._key_hold = False
            QApplication.instance().removeEventFilter(self)

    def eventFilter(self, watched, event):
        if self._key_hold:
            kind = event.type()
            if kind == QEvent.Type.KeyRelease:
                if (not event.isAutoRepeat() and event.key()
                        == qt_shortcuts.key_code(self._keys['SET ALL FLOWS'])):
                    self._send_button.cancel_hold()
            elif kind in (QEvent.Type.ApplicationDeactivate,
                          QEvent.Type.WindowBlocked):
                # The release would go somewhere else and never be seen.
                self._send_button.cancel_hold()
        return super().eventFilter(watched, event)

    def keys(self):
        """The key of each batch command, by button name."""
        return dict(self._keys)

    def set_keys(self, keys):
        """Change the batch commands' keys, at once, and remember them.

        Returns what is wrong with ``keys``, in which case nothing changes,
        or ``None``.
        """
        wrong = qt_shortcuts.check(keys)
        if wrong:
            return wrong
        self._send_button.cancel_hold()
        self._keys = {name: qt_shortcuts.normalise(keys.get(name, ''))
                      for name in SAFETY_KEYS}
        for name, shortcut in self._shortcuts.items():
            shortcut.setKey(QKeySequence(self._keys[name]))
        self._paint_keys()
        error = qt_config.save_keys(qt_shortcuts.to_config(self._keys))
        self.show_message(f'Could not save the keys: {error}' if error
                          else 'Keyboard shortcuts updated.')
        return None

    def edit_shortcuts(self):
        """Open the dialog that changes the batch commands' keys."""
        dialog = qt_shortcuts.ShortcutsDialog(self._keys, self)
        dialog.exec()
        if dialog.saved:
            self.set_keys(dialog.keys())

    def _toggle_logging(self):
        """Start or stop the log, exactly as the Operation page's button does."""
        self.operation_tab.logging_btn.click()

    def _build_status_bar(self):
        """Build persistent run status and a separate transient message line."""
        bar = GlassBar('top')
        bar.setObjectName('StatusBar')
        column = QVBoxLayout(bar)
        column.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.setContentsMargins(theme.PAD_MD, theme.PAD_SM - 1,
                               theme.PAD_LG, theme.PAD_SM - 1)
        row.setSpacing(theme.PAD_MD)
        self._link_dot = StatusDot(theme.TEXT_DIM, 6)
        row.addWidget(self._link_dot)
        self._link_label = label('', color=theme.TEXT_MUTED, size=8)
        row.addWidget(self._link_label)
        row.addSpacing(theme.PAD_SM)
        self._status_labels = {}
        for key, _default in STATUS_FIELDS:
            widget = QLabel(self._status_text[key])
            widget.setObjectName('TitleStatus')
            widget.setMinimumWidth(0)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            row.addWidget(widget, 1)
            self._status_labels[key] = widget
        # What the optimiser is doing, when it is doing anything: a campaign
        # runs for minutes from a pane that may be folded away.
        self._optimiser_icon = QLabel()
        self._optimiser_icon.setPixmap(qt_icons.pixmap(
            'sparkles', theme.TEXT_MUTED, theme.scale(12)))
        row.addWidget(self._optimiser_icon)
        self._optimiser_label = QLabel(self._optimiser_text)
        self._optimiser_label.setObjectName('TitleStatus')
        self._optimiser_label.setMaximumWidth(theme.scale(420))
        row.addWidget(self._optimiser_label)
        column.addLayout(row)
        self._message_label = QLabel(self._message)
        self._message_label.setWordWrap(True)
        self._message_label.setContentsMargins(theme.PAD_MD, 0, theme.PAD_LG, theme.PAD_SM)
        self._message_label.setVisible(bool(self._message))
        column.addWidget(self._message_label)
        self._status_bar = bar
        self._paint_optimiser()
        return bar

    # ================================================================== #
    #  Chrome state                                                      #
    # ================================================================== #
    def _set_field(self, key, text):
        if self._status_text.get(key) == text:
            return
        self._status_text[key] = text
        labels = getattr(self, '_status_labels', None)
        if labels is None:
            return
        widget = labels.get(key)
        if widget is not None:
            widget.setText(text)
            widget.setToolTip(text)

    def _paint_status(self):
        # Tabs may report state before the message line has been built.
        labels = getattr(self, '_status_labels', None)
        if labels is None:
            return
        for key, widget in labels.items():
            widget.setText(self._status_text[key])
            widget.setToolTip(self._status_text[key])
        bar = getattr(self, '_status_bar', None)
        if bar is not None:
            self._message_label.setText(self._message)
            self._message_label.setVisible(bool(self._message))

    def show_message(self, text):
        """Put a one-off line in the status bar, or clear it with ``''``."""
        self._message = text
        self._paint_status()
        self._message_timer.stop()
        if text:
            self._message_timer.start()

    def _paint_link(self):
        dot = getattr(self, '_link_dot', None)
        if dot is None:
            return
        color = {'ok': theme.OK, 'busy': theme.WARN}.get(self._link_kind,
                                                         theme.TEXT_DIM)
        dot.set_color(color)
        self._link_label.setText(self._link_text)

    def _set_link(self, kind, text):
        self._link_kind = kind
        self._link_text = text
        self._paint_link()

    def _paint_run_buttons(self):
        """Dress the first row's two run controls for the session as it is."""
        self._paint_log_button()
        self._paint_send_button(self.operation_tab.unsent_count())

    def _paint_log_button(self):
        """Not logging is the state that has to be loud.

        A run that was never logged cannot be recovered afterwards, so the
        button goes amber as soon as the monitor is running with no log open,
        and red with the file's name while one is being written.
        """
        button = getattr(self, '_log_button', None)
        if button is None:
            return
        session = self.session
        if session.logging_active:
            state, colour = 'rec', theme.DANGER_TEXT
            name = Path(session.log_path).name if session.log_path else ''
            text = f' REC  {name}' if name else ' REC'
            tip = 'Logging. Click to stop the log.'
        elif session.is_monitoring:
            state, colour, text = 'off', theme.WARN, ' Not logging'
            tip = ('The monitor is running and nothing is being recorded. '
                   'Click to start the log.')
        else:
            state, colour, text = 'idle', theme.TEXT_MUTED, ' Not logging'
            tip = 'Click to start the log.'
        metrics = button.fontMetrics()
        button.setText(metrics.elidedText(
            text, Qt.TextElideMode.ElideMiddle, theme.scale(230)))
        button.setIcon(qt_icons.icon('rec', colour, 13, fill=colour))
        button.setToolTip(tip)
        if button.property('state') != state:
            button.setProperty('state', state)
            button.style().unpolish(button)
            button.style().polish(button)

    def _paint_send_button(self, unsent=0):
        """Say how many setpoint fields are waiting, and fill in if any are."""
        button = getattr(self, '_send_button', None)
        if button is None:
            return
        self._send_unsent = int(unsent or 0)
        self._fit_send_text()
        variant = 'accent' if unsent else 'plain'
        if button.property('variant') == variant:
            return

        def change():
            button.setProperty('variant', variant)
            button.setIcon(qt_icons.icon(
                'send', theme.ON_ACCENT if unsent else theme.ACCENT_LINE, 13))
            self._send_hint.setProperty('on', variant)
            self._ramp_hint.setProperty('on', variant)
            for widget in (button, self._send_hint, self._ramp_hint):
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        # The outline and the filled button cross-fade into each other.
        button.restyle(change)

    def _on_optimiser_progress(self, text):
        cleaned = str(text or '')
        if cleaned == self._optimiser_text:
            return
        self._optimiser_text = cleaned
        self._paint_optimiser()

    def _paint_optimiser(self):
        widget = getattr(self, '_optimiser_label', None)
        if widget is None or self._status_labels is None:
            return
        shown = bool(self._optimiser_text)
        metrics = widget.fontMetrics()
        widget.setText(metrics.elidedText(
            self._optimiser_text, Qt.TextElideMode.ElideRight,
            theme.scale(410)))
        widget.setToolTip(self._optimiser_text)
        widget.setVisible(shown)
        self._optimiser_icon.setVisible(shown)

    # ================================================================== #
    #  Session                                                           #
    # ================================================================== #
    def _connect_session(self):
        session = self.session
        session.connection_changed.connect(self._on_connection)
        session.connecting_changed.connect(self._on_connecting)
        session.monitoring_changed.connect(self._on_monitoring)
        session.poll_rate.connect(self._on_poll_rate)
        session.logging_changed.connect(self._on_logging)
        session.udp_changed.connect(self._on_udp)
        session.sequence_state_changed.connect(self._on_sequence_state)
        session.sequence_progress.connect(self._on_sequence_progress)
        self.optimiser.progress.connect(self._on_optimiser_progress)

    def _sync_from_session(self):
        """Open showing the run as it stands, not as it started."""
        session = self.session
        self._on_connection(session.controllers_connected)
        self._on_logging(session.logging_active, session.log_path)
        self._on_sequence_state(session.sequence_state)
        if session._udp.listening:
            self._on_udp(True, f'Listening on {session._udp.host}:{session._udp.port}')

    def _on_connection(self, connected):
        if connected:
            count = len(self.session.assigned_units())
            port = self.session.port or '—'
            self._set_link('ok', f"{count} controller{'' if count == 1 else 's'}"
                                 f" · {port} · {self.session.baudrate} baud")
        else:
            self._set_link('idle', 'not connected')
            self._set_field('poll', 'poll  —')
        self._settle_pending_theme()

    def _on_connecting(self, busy):
        if busy:
            self._set_link('busy', 'connecting…')

    def _on_monitoring(self, active):
        if not active:
            self._set_field('poll', 'poll  —')
        self._paint_log_button()
        self._settle_pending_theme()

    def _on_poll_rate(self, hz, ms):
        self._set_field('poll', f'poll  {hz:.1f} Hz  ({ms:.0f} ms/pass)')

    def _on_logging(self, active, path):
        name = Path(path).name if path else ''
        self._set_field('log', f'log  REC  {name}' if active else 'log  OFF')
        self._paint_log_button()
        self._settle_pending_theme()

    def _on_udp(self, active, message):
        failed = not active and 'error' in message.lower()
        self._set_field('udp', f"LabVIEW  {message if active or failed else 'off'}")
        if failed:
            self.show_message(message)

    def _on_sequence_state(self, state):
        word = SEQ_WORDS.get(state, state)
        self._set_field('seq', f'seq  {word}')
        self._settle_pending_theme()

    def _on_sequence_progress(self, position, duration):
        word = SEQ_WORDS.get(self.session.sequence_state, '')
        span = f'{position:.1f} s' if duration <= 0 else \
               f'{position:.1f} / {duration:.1f} s'
        self._set_field('seq', f'seq  {word}  {span}')

    # ================================================================== #
    #  Re-theming                                                        #
    # ================================================================== #
    def _wanted_mode(self):
        """The mode in force, or the one waiting for the run to stop."""
        config = self._pending_config or theme.CONFIG
        return 'light' if config.get('mode') == 'light' else 'dark'

    def _wanted_opaque(self):
        """Whether the window is opaque, now or once the run has stopped."""
        return bool((self._pending_config or theme.CONFIG).get('opaque'))

    def _paint_mode_button(self):
        button = getattr(self, '_mode_button', None)
        if button is None:
            return
        button.setIcon(qt_icons.icon('settings', theme.TEXT_BRIGHT, 15))
        button.setToolTip('Settings: appearance and keyboard shortcuts')

    def appearance_menu(self):
        """The menu under the appearance button, ticked as things stand."""
        # A child of the window, not of the button: choosing from it can
        # rebuild the first row, and the button with it.
        menu = motion.fade_in(QMenu(self))
        wanted = self._wanted_mode()
        for mode, text in (('dark', 'Dark'), ('light', 'Light')):
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(mode == wanted)
            action.triggered.connect(
                lambda _checked=False, mode=mode: self.set_mode(mode))
        menu.addSeparator()
        can_frost = qt_win_frame.can_frost()
        opaque = menu.addAction('Opaque window')
        opaque.setCheckable(True)
        # Where Windows cannot blur behind the window there is no choice.
        opaque.setChecked(self._wanted_opaque() or not can_frost)
        opaque.setEnabled(can_frost)
        opaque.triggered.connect(self.set_opaque)
        menu.blur_slider = None
        if can_frost and not self._wanted_opaque():
            menu.addAction(self._blur_row(menu))
        menu.addSeparator()
        menu.addAction('Keyboard shortcuts…').triggered.connect(
            lambda _checked=False: self.edit_shortcuts())
        return menu

    def _blur_row(self, menu):
        """The Tint slider, as an entry of the appearance menu."""
        row = QWidget()
        row.setObjectName('MenuRow')
        line = QHBoxLayout(row)
        # The text of a menu entry starts past the column of ticks.
        line.setContentsMargins(theme.scale(30), theme.PAD_XS,
                                theme.scale(12), theme.PAD_XS)
        line.setSpacing(theme.PAD_MD)
        line.addWidget(label('Tint', size=10,
                             object_name='MenuRowLabel'))
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setPageStep(10)
        slider.setFixedWidth(theme.scale(120))
        slider.setCursor(Qt.CursorShape.PointingHandCursor)
        slider.setAccessibleName('Tint')
        slider.setValue(self._wanted_blur())
        slider.valueChanged.connect(self.set_blur)
        line.addWidget(slider)
        menu.blur_slider = slider
        # Dragging changes the window as it goes; the file is written once.
        before = slider.value()
        menu.aboutToHide.connect(
            lambda: self._save_blur() if slider.value() != before else None)
        action = QWidgetAction(menu)
        action.setDefaultWidget(row)
        return action

    def _show_appearance_menu(self):
        menu = self.appearance_menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        button = self._mode_button
        corner = button.mapToGlobal(
            QPoint(button.width(), button.height() + theme.PAD_XS))
        menu.popup(QPoint(corner.x() - menu.sizeHint().width(), corner.y()))

    def set_mode(self, mode):
        """Light or dark, remembered."""
        self._choose(mode='light' if mode == 'light' else 'dark')

    def toggle_mode(self):
        """Switch between light and dark, and remember the choice."""
        self.set_mode('dark' if self._wanted_mode() == 'light' else 'light')

    def set_opaque(self, opaque):
        """An opaque window, or the frosted one, remembered."""
        self._choose(opaque=bool(opaque))

    def _wanted_blur(self):
        """Where the Tint slider stands, from 0 to 100."""
        config = self._pending_config
        if config is None:
            return theme.BLUR
        return theme.blur_strength(qt_config.resolved(config)['glass'],
                                   qt_win_frame.frost_method(),
                                   config.get('blur'))

    def set_blur(self, strength):
        """How much the frosted window hides, changed without a rebuild.

        Nothing but the window's tint depends on it, so unlike the other
        choices it is applied at once, during a run as well.
        """
        strength = max(0, min(100, int(strength)))
        if self._pending_config is not None:
            self._pending_config['blur'] = strength
        theme.set_blur(strength)
        self.centralWidget().update()

    def _save_blur(self):
        error = qt_config.save_appearance(blur=theme.CONFIG.get('blur'))
        if error:
            self.show_message(f'Could not save the choice: {error}')

    def _choose(self, **choice):
        config = copy.deepcopy(self._pending_config or theme.CONFIG)
        if all(config.get(key) == value for key, value in choice.items()):
            return
        config.update(choice)
        error = qt_config.save_appearance(**choice)
        self._retheme(config)
        if error:
            self.show_message(f'Could not save the choice: {error}')

    def _retheme(self, config):
        """Rebuild the window in ``config``, now or once the run has stopped.

        A rebuild replaces every widget, and with them anything typed and not
        yet used, so it waits for a run to end.  The whole change waits with
        it: a window half in one mode and half in the other cannot be read.
        """
        if self._run_is_live():
            changes = config != theme.CONFIG
            self._pending_config = config if changes else None
            self._theme_pending = changes
            self._paint_mode_button()
            self.show_message(
                'Saved. The appearance changes when the controllers are '
                'disconnected, or the next time the application starts.'
                if changes else 'The appearance stays as it is.')
            return
        self._pending_config = config
        self._rebuild()
        self.show_message('Appearance updated.')

    def _rebuild(self):
        self._theme_pending = False
        # Before its preview goes: a hold must not outlive the button.
        self._send_button.cancel_hold()
        if self._pending_config is not None:
            theme.apply(self._pending_config)
            self._pending_config = None
            qt_win_frame.set_backdrop(self, theme.FROSTED, theme.DARK)
            self.update()
        index = self._tabs.currentIndex()
        self._sidebar_camera = self.sidebar.camera_open()
        self._remember_sidebar()
        self.operation_tab.camera_card.shutdown()
        # Keep camera controls and their unsaved settings while replacing tabs.
        self.camera_tab.setParent(self)
        self._build_ui()
        self._tabs.setCurrentIndex(index)

    def _settle_pending_theme(self):
        """Take a deferred re-theme once the run that blocked it has stopped."""
        if not self._theme_pending or self._run_is_live():
            return
        # Wait until the current session signal finishes dispatching.
        QTimer.singleShot(0, self._rebuild_if_still_idle)

    def _rebuild_if_still_idle(self):
        if self._theme_pending and not self._run_is_live():
            self._rebuild()
            self.show_message('Appearance updated.')

    # ================================================================== #
    #  Shutdown                                                          #
    # ================================================================== #
    def _run_is_live(self):
        session = self.session
        return bool(session.controllers_connected or session.is_monitoring
                    or session.logging_active
                    or session.sequence_state != SEQ_IDLE)

    def closeEvent(self, event):
        if (not self._camera_close_pending
                and self._run_is_live() and not self._confirm_close()):
            event.ignore()
            return
        if not self.optimiser.shutdown():
            QMessageBox.critical(
                self, 'Optimiser calculation finishing',
                'Cancellation requested. Wait for the optimiser calculation '
                'to finish, then close again. Flow control is unchanged.')
            event.ignore()
            return
        if self.camera.shutdown() is False:
            self.show_message('Camera is releasing the USB connection…')
            if not self._camera_close_pending:
                self._camera_close_pending = True
                self._camera_close_timer = QTimer(self)
                self._camera_close_timer.setInterval(100)
                self._camera_close_timer.timeout.connect(self._finish_camera_close)
                self._camera_close_timer.start()
            event.ignore()
            return
        if self.session.shutdown() is False:
            self.show_message('Cancelling history export. Close again when it finishes.')
            event.ignore()
            return
        self.operation_tab.camera_card.shutdown()
        self.camera_tab.shutdown()
        super().closeEvent(event)

    def _finish_camera_close(self):
        if self.camera.shutdown():
            self._camera_close_timer.stop()
            self.close()

    def _confirm_close(self):
        """Ask before closing on a live run, and say what closing does not do."""
        session = self.session
        running = []
        if session.is_monitoring:
            running.append('the live monitor is running')
        if session.controllers_connected:
            running.append('the controllers are connected')
        if session.logging_active:
            running.append('a log file is open')
        if session.sequence_state != SEQ_IDLE:
            running.append('a sequence is '
                           + SEQ_WORDS.get(session.sequence_state, 'running'))

        box = motion.fade_in(QMessageBox(self))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('Close Flow Controller?')
        box.setText('Close while ' + ', '.join(running) + '?')
        box.setInformativeText(
            'Closing stops monitoring, logging and any sequence, and releases '
            'the serial port.\n\nIt does NOT zero the controllers: whatever '
            'setpoint each one is holding, it keeps holding. Use ZERO ALL '
            'first if the rig should be shut down.')
        box.setStandardButtons(QMessageBox.StandardButton.Cancel
                               | QMessageBox.StandardButton.Close)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Close


def main(argv=None):
    """Run the Qt application.  Returns the process exit code."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName('Alicat Flow Controller')
    app.setApplicationVersion(APP_VERSION)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
