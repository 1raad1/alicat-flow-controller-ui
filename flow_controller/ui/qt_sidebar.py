"""The sidebar: what has to stay in reach whichever page is showing.

Four things, top to bottom.  A small camera view, shut until asked for.  The
saved sequences, which can be opened or run from here.  The state of each
link the run depends on.  And the two stops, at the bottom edge where they do
not move when the list above them grows.

It owns no behaviour of its own.  Running a sequence goes through the
Operation tab, which already knows how to check the opening flows and ask
about the monitor; the stops are the Operation module's ``SafetyBar``; the
camera is the window's one camera object.  The sidebar is a second place to
reach those things, so the two can never come to disagree about what a click
does.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .. import APP_VERSION
from ..core.sequence import Sequence
from ..core.session import SEQ_IDLE, SEQ_REPLAYING
from . import qt_icons
from . import qt_motion as motion
from . import qt_theme as theme
from .qt_camera import CameraImage
from .qt_operation_tab import SEQUENCE_SUFFIX
from .qt_widgets import StatusDot

#: Narrowest and widest the sidebar may be dragged.  It never collapses: the
#: stops live here.
MIN_WIDTH = 216
MAX_WIDTH = 460
DEFAULT_WIDTH = 248


def clock(seconds):
    """``75.4`` -> ``'1:15'``."""
    seconds = max(0, int(round(float(seconds or 0.0))))
    return f'{seconds // 60}:{seconds % 60:02d}'


def hairline():
    line = QFrame()
    line.setObjectName('TitleDivider')
    line.setFixedHeight(1)
    return line


def _text(text, object_name):
    widget = QLabel(text)
    widget.setObjectName(object_name)
    return widget


def _heading(text, *right):
    holder = QWidget()
    line = QHBoxLayout(holder)
    line.setContentsMargins(theme.PAD_SM, theme.PAD_MD, theme.PAD_SM,
                            theme.PAD_XS + 1)
    line.setSpacing(theme.PAD_SM)
    line.addWidget(_text(text, 'SideHeading'))
    line.addStretch(1)
    for widget in right:
        line.addWidget(widget)
    return holder


class _ElidedLabel(QLabel):
    """A one-line label that shortens itself instead of widening its parent."""

    def __init__(self, text, object_name, mode=Qt.TextElideMode.ElideRight):
        super().__init__(text)
        self.setObjectName(object_name)
        self._full = text
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)

    def full_text(self):
        """What the label says in full, however much of it fits."""
        return self._full

    def set_full_text(self, text):
        if text != self._full:
            self._full = text
            self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(
            self._full, self._mode, max(12, self.width())))


class SequenceRow(QFrame):
    """One saved sequence: a button that runs it, and a name that opens it.

    Rename and delete show while the row is pointed at, and are on its
    right-click menu with the other two actions.
    """

    run = Signal(str)
    stop = Signal()
    opened = Signal(str)
    rename = Signal(str)
    remove = Signal(str)

    def __init__(self, path, summary, parent=None):
        super().__init__(parent)
        self.path = str(path)
        try:
            self.resolved_path = str(Path(path).resolve())
        except OSError:
            self.resolved_path = self.path
        self._summary = summary
        self._running = False
        self._idle = True
        self.setObjectName('SideRow')
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        name = Path(path).name[:-len(SEQUENCE_SUFFIX)]
        self.setToolTip(f'{path}\n\nClick the name to open it in the editor '
                        'without changing any flow. ▶ loads and runs it once. '
                        'Right-click to rename or delete it.')

        line = QHBoxLayout(self)
        line.setContentsMargins(theme.PAD_XS + 2, theme.PAD_XS + 2,
                                theme.PAD_SM, theme.PAD_XS + 2)
        line.setSpacing(theme.PAD_SM + 1)
        self.button = QPushButton()
        self.button.setObjectName('IconButton')
        self.button.setFixedSize(theme.scale(28), theme.scale(28))
        self.button.setIconSize(QSize(theme.scale(14), theme.scale(14)))
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.clicked.connect(self._clicked)
        line.addWidget(self.button)

        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(2)
        self.name = _ElidedLabel(name, 'SideRowName',
                                 Qt.TextElideMode.ElideMiddle)
        self.sub = _ElidedLabel(summary, 'SideRowSub')
        words.addWidget(self.name)
        words.addWidget(self.sub)
        line.addLayout(words, 1)

        self._tools = QWidget()
        tools = QHBoxLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(2)
        self.rename_button = self._tool(
            'pencil', 'Rename this sequence', self.rename)
        self.delete_button = self._tool(
            'trash', 'Delete this sequence', self.remove, danger=True)
        tools.addWidget(self.rename_button)
        tools.addWidget(self.delete_button)
        self._tools.hide()
        line.addWidget(self._tools)
        self._paint_button()

    def _tool(self, icon, tip, signal, danger=False):
        button = QPushButton()
        button.setObjectName('RowTool')
        if danger:
            button.setProperty('danger', '1')
        button.setFixedSize(theme.scale(22), theme.scale(22))
        button.setIconSize(QSize(theme.scale(13), theme.scale(13)))
        button.setIcon(qt_icons.icon(icon, theme.TEXT_MUTED, 13))
        button.setToolTip(tip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda: signal.emit(self.path))
        return button

    def enterEvent(self, event):
        self._tools.setVisible(not self._running)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._tools.hide()
        super().leaveEvent(event)

    def contextMenuEvent(self, event):
        menu = motion.fade_in(QMenu(self))
        opening = menu.addAction('Open in the editor')
        opening.triggered.connect(lambda: self.opened.emit(self.path))
        if self._running:
            menu.addAction('Stop').triggered.connect(self.stop.emit)
        else:
            running = menu.addAction('Run once')
            running.setEnabled(self._idle)
            running.triggered.connect(lambda: self.run.emit(self.path))
        menu.addSeparator()
        for text, signal in (('Rename…', self.rename),
                             ('Delete…', self.remove)):
            action = menu.addAction(text)
            action.setEnabled(self._idle)
            action.triggered.connect(
                lambda _checked=False, chosen=signal: chosen.emit(self.path))
        menu.exec(event.globalPos())

    def _clicked(self):
        if self._running:
            self.stop.emit()
        else:
            self.run.emit(self.path)

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.opened.emit(self.path)
        super().mouseReleaseEvent(event)

    def _paint_button(self):
        self.button.setIcon(qt_icons.icon(
            'square' if self._running else 'play', theme.TEXT_BRIGHT, 14))
        self.button.setToolTip(
            'Stop this sequence. Flows stay where they are.'
            if self._running else
            'Load and run this sequence once, from the top.')

    def set_state(self, running, idle, progress=''):
        """Dress the row for what the session is doing."""
        if running != self._running:
            self._running = running
            self.setProperty('on', '1' if running else '0')
            # A property the sheet selects on is read at polish time.
            for widget in (self, self.sub):
                widget.style().unpolish(widget)
                widget.style().polish(widget)
            self._paint_button()
        self._idle = bool(idle)
        self.button.setEnabled(running or idle)
        for tool in (self.rename_button, self.delete_button):
            tool.setEnabled(self._idle)
        if running:
            self._tools.hide()
        self.sub.set_full_text(progress if running and progress
                               else self._summary)


class FlowRow(QFrame):
    """One controller in the sidebar: unit, gas, live flow and set point.

    The row is shaded from the left by the flow as a share of the meter's
    span, with a mark at the set point -- the reading the bar on the
    controller's card gives, drawn behind the figures.  The field is the
    card's own field under another roof: a number typed in either appears in
    both, Enter sends it by the card's route, so the ceiling, the ramp and
    Set all flows treat it exactly as they treat the card.
    """

    def __init__(self, unit, card, span=None, parent=None):
        super().__init__(parent)
        self.unit = unit
        self._card = card
        self._span_for = span or (lambda _flow, _setpoint: card.bar_scale())
        gas, caption = card.title()
        self._colour = QColor(theme.GAS_COLORS.get(gas, theme.TEXT))
        self._flow = None
        self._setpoint = None
        self._span = 1.0
        self.setToolTip(f'{gas} · {caption}')

        line = QHBoxLayout(self)
        line.setContentsMargins(theme.PAD_SM, 3, 3, 3)
        line.setSpacing(theme.PAD_SM)
        line.addWidget(_text(str(unit), 'SideFlowId'))
        name = _text(gas, 'SideFlowGas')
        name.setStyleSheet(f'color: {self._colour.name()};')
        line.addWidget(name)
        line.addStretch(1)
        self.reading = _text('—', 'SideFlowValue')
        self.reading.setAlignment(Qt.AlignmentFlag.AlignRight
                                  | Qt.AlignmentFlag.AlignVCenter)
        line.addWidget(self.reading)
        self.entry = QLineEdit(card.entry.text())
        self.entry.setObjectName('SideFlowEntry')
        self.entry.setAlignment(Qt.AlignmentFlag.AlignRight
                                | Qt.AlignmentFlag.AlignVCenter)
        self.entry.setFixedWidth(theme.scale(62))
        self.entry.setAccessibleName(f'Set point for unit {unit}, {gas}')
        self.entry.setToolTip('Set point in SLPM. Enter sends it.')
        line.addWidget(self.entry)

        self.entry.textEdited.connect(self._typed)
        self.entry.returnPressed.connect(self._send)
        card.entry.textChanged.connect(self._card_typed)
        card.unsent_changed.connect(self._paint_unsent)
        card.sent.connect(self._flash_sent)
        self._paint_unsent()

    def _flash_sent(self):
        motion.flash(self.entry)

    # -- the field ------------------------------------------------------
    def _typed(self, text):
        self._card.entry.setText(text)
        self._paint_unsent()

    def _card_typed(self, text):
        if self.entry.text() != text:
            self.entry.setText(text)
        self._paint_unsent()

    def _send(self):
        if self._card.typed_setpoint() is None:
            self._edge(theme.DANGER)
            return
        self._card.send_typed()
        self._paint_unsent()

    def _paint_unsent(self):
        typed = self._card.typed_setpoint()
        if typed is None:
            return              # a bad number keeps its red edge
        self._edge(theme.WARN if self._card.has_unsent() else None)

    def _edge(self, colour):
        """Colour the field's edge, or give it back to the sheet.

        Asked on every pass of readings, so the widget is only restyled when
        the answer changes: setting a sheet, even the same one, makes Qt
        polish the widget again.
        """
        sheet = f'border-color: {colour};' if colour else ''
        if self.entry.styleSheet() != sheet:
            self.entry.setStyleSheet(sheet)

    # -- the reading ----------------------------------------------------
    def set_reading(self, flow, setpoint):
        """Show one pass.  ``None`` means the controller did not answer."""
        sp_changed = setpoint != self._setpoint
        self._card.note_held(setpoint)
        text = '—' if flow is None else f'{float(flow):.2f}'
        if self.reading.text() != text:
            self.reading.setText(text)
        span = max(self._span_for(flow, setpoint), float(flow or 0.0),
                   float(setpoint or 0.0))
        if (flow, setpoint, span) != (self._flow, self._setpoint, self._span):
            self._flow, self._setpoint, self._span = flow, setpoint, span
            self.update()
        if sp_changed:
            self._paint_unsent()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        shape = QPainterPath()
        shape.addRoundedRect(rect, theme.RADIUS_CONTROL, theme.RADIUS_CONTROL)
        painter.fillPath(shape, QColor(*theme.veil(11)))
        painter.setClipPath(shape)
        # The shading stops short of the field, which is a control of its
        # own and should not look part filled.
        track = max(1.0, self.entry.geometry().left() - 4.0)
        flow = float(self._flow or 0.0)
        if flow > 0:
            width = track * min(1.0, flow / self._span)
            fill = QColor(self._colour)
            fill.setAlpha(64 if theme.DARK else 58)
            # No line down the leading edge: it would cross the figure.
            painter.fillRect(QRectF(0, 0, width, rect.height()), fill)
        setpoint = float(self._setpoint or 0.0)
        if setpoint > 0:
            x = track * min(1.0, setpoint / self._span)
            painter.fillRect(QRectF(max(0.0, x - 1.5), rect.height() - 4,
                                    1.5, 4), QColor(theme.TEXT_BRIGHT))


class Sidebar(QWidget):
    """Brand, controllers, camera, saved sequences, links and the stops."""

    #: ``'operation'``, ``'camera'``, ``'connection'`` or ``'mexa'``.
    page_requested = Signal(str)

    def __init__(self, session, camera, operation_tab, stops, *,
                 row_height, camera_open=False, parent=None):
        super().__init__(parent)
        self.session = session
        self.camera = camera
        self.operation_tab = operation_tab
        self._rows = []
        self._running_row = None
        # Share the summary cache on the session so theme rebuilds do not re-parse every file.
        summaries = getattr(session, '_sequence_summaries', None)
        if summaries is None:
            summaries = {}
            try:
                session._sequence_summaries = summaries
            except AttributeError:
                pass
        self._summaries = summaries
        self._progress = ''
        self._link_state = {}
        self.setMinimumWidth(theme.scale(MIN_WIDTH))
        self.setMaximumWidth(theme.scale(MAX_WIDTH))

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_brand(row_height))

        middle = QWidget()
        inner = QVBoxLayout(middle)
        inner.setContentsMargins(theme.PAD_SM, 0, theme.PAD_SM, theme.PAD_SM)
        inner.setSpacing(0)
        inner.addWidget(self._build_flows())
        inner.addWidget(self._build_camera(camera_open))
        self._count = _text('', 'SideMeta')
        inner.addWidget(_heading('Sequences', self._count))
        self._list = QVBoxLayout()
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(1)
        inner.addLayout(self._list)
        inner.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(middle)
        column.addWidget(scroll, 1)

        column.addWidget(hairline())
        column.addWidget(self._build_links())
        column.addWidget(hairline())
        column.addWidget(self._build_stops(stops))

        # Bound methods, not lambdas: the connection then goes when this
        # widget does, and a rebuild of the window leaves nothing calling
        # into a sidebar that has been thrown away.
        operation_tab.saved_changed.connect(self.refresh_sequences)
        operation_tab.cards_changed.connect(self.refresh_flows)
        session.samples_updated.connect(self._paint_flows)
        session.connection_changed.connect(self._paint_flows)
        session.monitoring_changed.connect(self._paint_flows)
        session.sequence_state_changed.connect(self._on_sequence_state)
        session.sequence_progress.connect(self._on_sequence_progress)
        session.sequence_changed.connect(self._on_sequence_changed)
        session.connection_changed.connect(self._paint_links)
        session.connecting_changed.connect(self._paint_links)
        session.udp_changed.connect(self._paint_links)
        session.mexa.changed.connect(self._paint_links)
        camera.state_changed.connect(self._on_camera)
        camera.previewing_changed.connect(self._on_camera)
        camera.busy_changed.connect(self._on_camera)

        self.refresh_flows()
        self.refresh_sequences()
        self._paint_links()
        self._on_camera()

    # ------------------------------------------------------------------ #
    #  Brand                                                              #
    # ------------------------------------------------------------------ #
    def _build_brand(self, row_height):
        brand = QWidget()
        brand.setFixedHeight(row_height)
        line = QHBoxLayout(brand)
        line.setContentsMargins(theme.PAD_LG - 2, 0, theme.PAD_LG - 2, 0)
        line.setSpacing(theme.PAD_SM + 1)
        flame = QLabel()
        flame.setPixmap(qt_icons.pixmap('flame', theme.TEXT_BRIGHT,
                                        theme.scale(17), stroke=2))
        line.addWidget(flame)
        line.addWidget(_text('Flow Controller', 'TitleName'))
        line.addStretch(1)
        line.addWidget(_text(f'v{APP_VERSION}', 'TitleSub'))
        return brand

    # ------------------------------------------------------------------ #
    #  Controllers                                                        #
    # ------------------------------------------------------------------ #
    def _build_flows(self):
        """The assigned controllers, shown while the bus is connected."""
        box = QWidget()
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(_heading('Controllers', _text('SLPM', 'SideMeta')))
        self._flow_list = QVBoxLayout()
        self._flow_list.setContentsMargins(0, 0, 0, 0)
        self._flow_list.setSpacing(2)
        column.addLayout(self._flow_list)
        self._flows_box = box
        self._flow_rows = {}
        return box

    def refresh_flows(self):
        """Rebuild the rows from the Operation page's cards.

        Grouped as that page groups them: under a heading per burner stage
        in staged mode, and as one plain list otherwise.
        """
        while self._flow_list.count():
            widget = self._flow_list.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._flow_rows = {}
        groups = self.operation_tab.card_groups()
        for title, cards in groups:
            if len(groups) > 1:
                self._flow_list.addWidget(_text(title.upper(), 'SideGroup'))
            for unit, card in cards:
                row = FlowRow(unit, card, span=partial(
                    self.operation_tab.bar_span, unit))
                self._flow_list.addWidget(row)
                self._flow_rows[unit] = row
        self._paint_flows()

    def flow_rows(self):
        """The rows by unit, for the window and the tests."""
        return dict(self._flow_rows)

    def _paint_flows(self, *_args):
        shown = bool(self._flow_rows) and bool(
            self.session.controllers_connected)
        if self._flows_box.isVisible() != shown:
            self._flows_box.setVisible(shown)
        if not shown:
            return
        samples = self.session.displayed_samples()
        for unit, row in self._flow_rows.items():
            sample = samples.get(unit) or {}
            row.set_reading(sample.get('flow'), sample.get('sp'))

    # ------------------------------------------------------------------ #
    #  Saved sequences                                                    #
    # ------------------------------------------------------------------ #
    def _summary(self, path):
        """``'6:00 · 6 keyframes'`` for one file, read once per change."""
        target = Path(path)
        try:
            stamp = target.stat().st_mtime_ns
        except OSError:
            return ''
        cached = self._summaries.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        try:
            sequence = Sequence.load(target)
            frames = max((len(track.keyframes) for track in sequence.tracks),
                         default=0)
            text = (f'{clock(sequence.duration)} · {frames} '
                    f"keyframe{'' if frames == 1 else 's'}")
        except Exception:
            # A file that will not load is still listed -- the Operation tab
            # says why when it is opened -- but it has no length to show.
            text = 'cannot be read'
        self._summaries[path] = (stamp, text)
        return text

    def refresh_sequences(self):
        """Rebuild the rows from the Operation tab's own list of files."""
        while self._list.count():
            item = self._list.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._rows = []
        paths = self.operation_tab.saved_paths()
        self._count.setText(f'{len(paths)} saved' if paths else '')
        for path in paths:
            row = SequenceRow(path, self._summary(path))
            row.run.connect(self._run)
            row.stop.connect(self._stop)
            row.opened.connect(self._open)
            row.rename.connect(self.operation_tab.rename_saved)
            row.remove.connect(self.operation_tab.delete_saved)
            self._list.addWidget(row)
            self._rows.append(row)
        if not paths:
            note = _text('No saved sequences yet', 'SideNote')
            note.setContentsMargins(theme.PAD_SM, theme.PAD_XS, theme.PAD_SM,
                                    theme.PAD_SM)
            self._list.addWidget(note)
        self._paint_rows()

    def _running_path(self):
        if self.session.sequence_state != SEQ_REPLAYING:
            return None
        path = getattr(self.session.sequence, 'path', None)
        if path is None:
            return None
        try:
            return str(Path(path).resolve())
        except OSError:
            return str(path)

    def _paint_rows(self):
        running = self._running_path()
        idle = self.session.sequence_state == SEQ_IDLE
        self._running_row = None
        for row in self._rows:
            is_running = running is not None and row.resolved_path == running
            if is_running:
                self._running_row = row
            row.set_state(is_running, idle, self._progress)

    def _on_sequence_state(self, _state):
        self._progress = ''
        self._paint_rows()

    def _on_sequence_changed(self, _sequence):
        self._paint_rows()

    def _on_sequence_progress(self, position, duration):
        if self.session.sequence_state != SEQ_REPLAYING:
            return
        progress = (f'running · {clock(position)} / {clock(duration)}'
                    if duration > 0 else f'running · {clock(position)}')
        if progress == self._progress:
            return
        self._progress = progress
        if self._running_row is not None:
            self._running_row.sub.set_full_text(progress)
        else:
            self._paint_rows()

    def _run(self, path):
        # The page first, so the timeline and its Stop are on screen before
        # anything is asked or written.
        self.page_requested.emit('operation')
        self.operation_tab.play_saved(path)

    def _stop(self):
        self.session.stop_replay()

    def _open(self, path):
        if self.operation_tab.open_saved(path):
            self.page_requested.emit('operation')

    # ------------------------------------------------------------------ #
    #  Camera                                                             #
    # ------------------------------------------------------------------ #
    def _build_camera(self, opened):
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.camera_toggle = QPushButton('Open')
        self.camera_toggle.setObjectName('MiniButton')
        self.camera_toggle.setCheckable(True)
        self.camera_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.camera_toggle.setToolTip('Show a small camera view here')
        self.camera_toggle.toggled.connect(self._set_camera_open)
        column.addWidget(_heading('Camera', self.camera_toggle))

        self._camera_view = QWidget()
        view = QVBoxLayout(self._camera_view)
        view.setContentsMargins(theme.PAD_XS, 0, theme.PAD_XS, theme.PAD_XS)
        view.setSpacing(theme.PAD_SM - 2)
        self.camera_image = CameraImage(self.camera)
        view.addWidget(self.camera_image)
        self._camera_note = _text('', 'SideNote')
        self._camera_note.setWordWrap(True)
        view.addWidget(self._camera_note)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(theme.PAD_SM - 2)
        self.live_button = QPushButton('Live view')
        self.live_button.setObjectName('MiniButton')
        self.live_button.clicked.connect(self._toggle_preview)
        buttons.addWidget(self.live_button)
        buttons.addStretch(1)
        full = QPushButton('Camera tab')
        full.setObjectName('MiniButton')
        full.setProperty('variant', 'quiet')
        full.clicked.connect(lambda: self.page_requested.emit('camera'))
        buttons.addWidget(full)
        view.addLayout(buttons)
        column.addWidget(self._camera_view)
        self._camera_view.setVisible(False)
        self.camera_toggle.setChecked(bool(opened))
        return holder

    def camera_open(self):
        return self.camera_toggle.isChecked()

    def _set_camera_open(self, opened):
        self._camera_view.setVisible(opened)
        self.camera_toggle.setText('Close' if opened else 'Open')

    def _toggle_preview(self):
        if self.camera.previewing:
            self.camera.stop_preview()
        else:
            self.camera.start_preview()

    def _on_camera(self, *_args):
        state = dict(getattr(self.camera, 'state', {}) or {})
        selected = bool(state.get('selected'))
        previewing = bool(self.camera.previewing)
        can_live = selected and 'LiveView' in state.get('capabilities', [])
        blocked = (bool(self.camera.busy) or bool(state.get('busy'))
                   or bool(state.get('workflow')))
        self.live_button.setText('Stop live view' if previewing
                                 else 'Live view')
        self.live_button.setEnabled(can_live and (previewing or not blocked))
        if not selected:
            note = 'No camera selected. Choose one on the Camera tab.'
        elif not can_live:
            note = 'This camera has no live view.'
        else:
            note = ''
        self._camera_note.setText(note)
        self._camera_note.setVisible(bool(note))
        self._paint_links()

    # ------------------------------------------------------------------ #
    #  Links                                                              #
    # ------------------------------------------------------------------ #
    def _build_links(self):
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(theme.PAD_SM, 0, theme.PAD_SM, theme.PAD_SM)
        column.setSpacing(0)
        column.addWidget(_heading('Links'))
        self._links = {}
        for key, page in (('bus', 'connection'), ('mexa', 'mexa'),
                          ('udp', 'operation'), ('camera', 'camera')):
            row = QFrame()
            row.setObjectName('SideRow')
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            line = QHBoxLayout(row)
            line.setContentsMargins(theme.PAD_XS, 3, theme.PAD_SM, 3)
            line.setSpacing(theme.PAD_XS + 1)
            dot = StatusDot(theme.TEXT_DIM, 6)
            name = _ElidedLabel('', 'SideText')
            meta = _text('', 'SideMeta')
            line.addWidget(dot)
            line.addWidget(name, 1)
            line.addWidget(meta)
            # Clicking a link goes to the page that manages it.
            row.mouseReleaseEvent = (
                lambda _event, target=page: self.page_requested.emit(target))
            column.addWidget(row)
            self._links[key] = (dot, name, meta, row)
        return holder

    def _set_link(self, key, kind, name, meta, tip=''):
        state = (kind, name, meta, tip)
        if self._link_state.get(key) == state:
            return
        self._link_state[key] = state
        dot, name_label, meta_label, row = self._links[key]
        dot.set_color({'ok': theme.OK, 'busy': theme.WARN,
                       'bad': theme.DANGER_HOVER}.get(kind, theme.TEXT_DIM))
        name_label.set_full_text(name)
        meta_label.setText(meta)
        row.setToolTip(tip)

    def _paint_links(self, *_args):
        if not getattr(self, '_links', None):
            return
        session = self.session
        port = getattr(session, 'port', None)
        if session.controllers_connected:
            count = len(session.assigned_units())
            self._set_link('bus', 'ok', f"Alicat bus · {port or '—'}",
                           f'{session.baudrate}',
                           f"{count} controller{'' if count == 1 else 's'} "
                           'assigned')
        elif getattr(session, 'is_connecting', False):
            self._set_link('bus', 'busy', 'Alicat bus', 'connecting…')
        else:
            self._set_link('bus', 'idle', 'Alicat bus', 'off',
                           'Not connected. Open the Connection tab.')

        mexa = session.mexa
        mexa_state = getattr(mexa, 'connection_state', None)
        if mexa_state is None:
            linked = getattr(mexa, 'client', None) is not None
            mexa_kind, mexa_meta = ('ok', 'on') if linked else ('idle', 'off')
        else:
            mexa_kind, mexa_meta = {
                'live': ('ok', 'live'),
                'simulated': ('ok', 'sim'),
                'warning': ('busy', 'not ready'),
                'authenticated': ('busy', 'waiting'),
                'waiting_peer': ('busy', 'waiting'),
                'connecting': ('busy', 'connecting…'),
                'starting_host': ('busy', 'starting…'),
                'host_ready': ('busy', 'paused'),
                'error': ('bad', 'error'),
                'disconnected': ('idle', 'off'),
            }.get(mexa_state, ('idle', 'off'))
        self._set_link('mexa', mexa_kind, 'MEXA analyser', mexa_meta,
                       str(getattr(mexa, 'status', '')))

        udp = getattr(session, '_udp', None)
        listening = bool(getattr(udp, 'listening', False))
        self._set_link('udp', 'ok' if listening else 'idle', 'LabVIEW UDP',
                       f':{udp.port}' if listening else 'off',
                       f'Listening on {udp.host}:{udp.port}' if listening
                       else 'The listener is stopped.')

        state = dict(getattr(self.camera, 'state', {}) or {})
        if not state.get('selected'):
            self._set_link('camera', 'idle', 'Camera', 'none')
        elif self.camera.previewing:
            self._set_link('camera', 'ok', 'Camera', 'live view')
        else:
            self._set_link('camera', 'ok', 'Camera', 'ready')

    # ------------------------------------------------------------------ #
    #  Stops                                                              #
    # ------------------------------------------------------------------ #
    def _build_stops(self, stops):
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(theme.PAD_SM + 2, theme.PAD_SM + 2,
                                  theme.PAD_SM + 2, theme.PAD_MD)
        column.setSpacing(theme.PAD_SM - 2)
        column.addWidget(_text('Send and stop', 'SideHeading'))
        column.addWidget(stops)
        return holder
