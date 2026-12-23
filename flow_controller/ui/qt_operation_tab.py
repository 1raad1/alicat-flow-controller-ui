"""The Operation & Monitoring tab: the screen a run is actually driven from.

Two columns over a collapsible sequence panel.  The left column holds the
things the operator sets up -- the mode switch, logging, targets, and saved
sequences -- and the right column holds what the rig is doing about it.  They are separated
because they change on completely different timescales: the left column is
touched a handful of times per run, the right column changes ten times a
second, and interleaving them would put a live number next to every button.

**Progressive disclosure by operating mode.**  Staged (RQL) mode shows the
auto-calculation and stage grouping.  Standard mode uses the same saved-
sequence workflow but hides staged arithmetic that has no meaning without
two zones and a pilot.

Nothing here writes to hardware directly.  Every setpoint goes out through
:meth:`FlowSession.set_role_setpoint`, which ramps the lines that must be
ramped and honours the zero lock.
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import (QCoreApplication, QEvent, QPoint, QRectF, Qt,
                            QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog,
                               QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit,
                               QInputDialog, QMenu, QMessageBox, QPlainTextEdit,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox,
                               QVBoxLayout, QWidget, QWidgetAction)

from ..core.combustion_prefs import (
    GEOMETRY_AREA, GEOMETRY_DIAMETER, MAX_INLET_COUNT, SCOPE_ALL,
    SCOPE_STAGE1, SCOPE_STAGE2,
)
from ..core.sequence import Sequence, opening_mismatches
from ..core.session import (DEFAULT_LOG_DIR, MANUAL_RAMP_S, MODE_STAGED,
                           MODE_STANDARD, SEQ_IDLE)
from ..domain import roles, rql
from ..domain.graphing import auto_bar_span
from . import qt_motion as motion
from . import qt_theme as theme
from ..core.optimiser_controller import OptimiserController
from .qt_motion_panels import MotionSplitter
from .qt_sequence_panel import SequencePanel
from .qt_widgets import (Card, MetricTile, StageHeader, UnitCard,
                         divider, field_grid, label, mono, paint_glass, row,
                         set_text_color, set_variant)

#: Roles the auto-calculation produces a target for, in tile order.
TARGET_KEYS = ('nh3_rich', 'h2_rich', 'nh3_lean',
               'h2_lean', 'rich_air', 'lean_air')

#: Short captions for the tiles, where the full role label is too wide.
SHORT_LABELS = {
    'nh3_rich': 'NH3-1', 'h2_rich': 'H2-1', 'rich_air': 'AIR-1',
    'nh3_lean': 'NH3-2', 'h2_lean': 'H2-2', 'lean_air': 'AIR-2',
    'nh3_pilot': 'NH3', 'h2_pilot': 'H2',
    'ch4_pilot': 'CH4',
}

#: How often the combustion estimate may refresh, as (caption, passes).  In
#: acquisition passes rather than seconds, because that is the thing being
#: skipped: at the rig's usual rate "every 10th" is about once a second.
COMBUSTION_RATES = (('every pass', 1), ('every 2nd pass', 2),
                    ('every 5th pass', 5), ('every 10th pass', 10),
                    ('every 25th pass', 25), ('every 50th pass', 50))

OPERATION_LEFT_START_WIDTH = 640
OPERATION_RIGHT_START_WIDTH = 920


def _fmt(value, decimals=2, dash='--'):
    """A derived number for a tile, or a dash where there is no answer.

    ``None`` and zero both mean "not computable" for everything on these
    cards -- an undeclared bore, no fuel to divide by, no air to burn in --
    and printing 0.00 for any of them would look like a measurement.
    """
    if value is None or value <= 0.0:
        return dash
    return f'{value:.{decimals}f}'


def _area_from_diameter(diameter_mm):
    """Cross-sectional area in mm² for a stored inlet diameter."""
    if diameter_mm is None:
        return None
    return math.pi * float(diameter_mm) ** 2 / 4.0


SEQUENCE_SUFFIX = '.fcseq.json'
_WINDOWS_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{number}' for number in range(1, 10)),
    *(f'LPT{number}' for number in range(1, 10)),
}


def _sequence_stem(value):
    """A safe display name and filename stem for a saved sequence."""
    name = str(value).strip()
    if name.casefold().endswith(SEQUENCE_SUFFIX):
        name = name[:-len(SEQUENCE_SUFFIX)].rstrip()
    if not name:
        raise ValueError('Enter a name for the sequence.')
    if len(name) > 96:
        raise ValueError('Sequence names must be 96 characters or fewer.')
    if any(character in name for character in '<>:"/\\|?*'):
        raise ValueError('Sequence names cannot contain < > : " / \\ | ? or *.')
    if name.endswith(('.', ' ')):
        raise ValueError('Sequence names cannot end with a dot or space.')
    if name.split('.', 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"'{name}' is reserved by Windows.")
    return name

UNAVAILABLE_NOTE = ('This assignment does not cover the RQL roles, so targets '
                    'cannot be calculated from power and φ. Set flows '
                    'directly on the controller cards.')


def _number(entry, fallback=0.0):
    try:
        return float(entry.text())
    except (TypeError, ValueError):
        return fallback


# ---------------------------------------------------------------------- #
#  Hold to send                                                           #
# ---------------------------------------------------------------------- #
class HoldButton(motion.FadeButton):
    """A button that acts only after it has been held down for ``HOLD_MS``.

    A bar crosses the button from the left while it is held, and ``held`` is
    emitted when the bar reaches the other side.  Letting go, sliding off the
    button, or the button being disabled before then takes the bar back and
    nothing happens.  A plain click does nothing at all.

    ``ready`` is asked as a hold is about to start and can refuse it: there
    may be nothing to do.  ``begin_hold`` and ``cancel_hold`` are the press
    and the release, for a key that stands in for the pointer.

    The time is a guard, not decoration, so it is kept when the Windows
    "Animation effects" setting is off.
    """

    HOLD_MS = 1000

    hold_started = Signal()
    hold_cancelled = Signal()
    #: Held all the way across: do it.
    held = Signal()
    #: The pointer has come onto the button, or left it.
    hovered = Signal(bool)
    #: The button has been given a different width.
    resized = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ready = lambda: True
        self._holding = False
        self._progress = 0.0
        self._sweep = QVariantAnimation(self)
        self._sweep.setStartValue(0.0)
        self._sweep.setEndValue(1.0)
        self._sweep.valueChanged.connect(self._swept)
        self._sweep.finished.connect(self._crossed)

    def is_holding(self):
        return self._holding

    def progress(self):
        """How far across the bar is, 0 to 1."""
        return self._progress

    def begin_hold(self):
        """Start a hold.  Returns whether one started."""
        if self._holding or not self.isEnabled() or not self.ready():
            return False
        self._holding = True
        self._progress = 0.0
        self._sweep.setDuration(max(1, int(self.HOLD_MS)))
        self._sweep.start()
        self.hold_started.emit()
        return True

    def cancel_hold(self):
        """Let go before the bar has crossed.  Nothing is done."""
        if not self._holding:
            return
        self._holding = False
        self._sweep.stop()
        self._progress = 0.0
        self.update()
        self.hold_cancelled.emit()

    def _swept(self, value):
        if self._holding:
            self._progress = float(value)
            self.update()

    def _crossed(self):
        if not self._holding:
            return
        self._holding = False
        self._progress = 0.0
        self.update()
        self.held.emit()

    # -- the pointer ------------------------------------------------------ #
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.begin_hold()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._holding and not self.rect().contains(
                event.position().toPoint()):
            self.cancel_hold()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.cancel_hold()
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.hovered.emit(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.hovered.emit(False)

    def hideEvent(self, event):
        self.cancel_hold()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()

    def changeEvent(self, event):
        if (event.type() == QEvent.Type.EnabledChange
                and not self.isEnabled()):
            self.cancel_hold()
        super().changeEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._progress <= 0.0 or self._taking:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), theme.RADIUS_CONTROL,
                             theme.RADIUS_CONTROL)
        painter.setClipPath(shape)
        # On the filled button the bar is the dark of its text; on the
        # outlined one, the accent of its outline.
        filled = self.property('variant') == 'accent'
        colour = QColor(theme.ON_ACCENT if filled else theme.ACCENT_LINE)
        width = self.width() * self._progress
        colour.setAlpha(64 if filled else 84)
        painter.fillRect(QRectF(0, 0, width, self.height()), colour)
        colour.setAlpha(190)
        painter.fillRect(QRectF(max(0.0, width - 2.0), 0, 2.0, self.height()),
                         colour)


# ---------------------------------------------------------------------- #
#  Set all flows' own ramp                                                #
# ---------------------------------------------------------------------- #
class ClickLabel(QLabel):
    """A word that is clicked: written like a key hint, and acts on a click.

    It takes the press, so one that sits inside the hold button does not
    start a hold.
    """

    clicked = Signal()

    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            event.accept()
            self.clicked.emit()
        else:
            super().mouseReleaseEvent(event)


class RampOptions(QWidget):
    """How Set all flows ramps, written beside its button as plain words.

    A figure and its unit.  The figure is typed over where it stands; the
    unit is clicked to change between a time every line takes (``s``) and a
    pace every line moves at (``SLPM/s``).  Each keeps its own figure.
    ``changed`` says the operator altered one; ``ramp`` is what they hold.
    """

    DURATION, RATE = 'duration', 'rate'
    UNITS = {DURATION: 's', RATE: 'SLPM/s'}

    changed = Signal()

    def __init__(self, ramp, limits, parent=None):
        super().__init__(parent)
        self._limits = dict(limits)
        self._mode = ramp['mode']
        self._figures = {self.DURATION: float(ramp['seconds']),
                         self.RATE: float(ramp['rate'])}
        line = QHBoxLayout(self)
        line.setContentsMargins(theme.PAD_XS + 2, 0, theme.PAD_SM, 0)
        line.setSpacing(theme.PAD_XS)
        self.entry = QLineEdit()
        self.entry.setObjectName('RampValue')
        self.entry.setFrame(False)
        self.entry.setAlignment(Qt.AlignmentFlag.AlignRight
                                | Qt.AlignmentFlag.AlignVCenter)
        self.entry.setFixedWidth(theme.scale(40))
        self.entry.setAccessibleName('Set all flows ramp')
        self.entry.editingFinished.connect(self._typed)
        line.addWidget(self.entry)
        self.unit = ClickLabel()
        self.unit.setObjectName('RampUnit')
        self.unit.clicked.connect(self._flip)
        line.addWidget(self.unit)
        self._paint()

    def ramp(self):
        """``{'mode', 'seconds', 'rate'}`` as they stand."""
        return {'mode': self._mode, 'seconds': self._figures[self.DURATION],
                'rate': self._figures[self.RATE]}

    def _paint(self):
        self.entry.setText(f'{self._figures[self._mode]:g}')
        self.unit.setText(self.UNITS[self._mode])
        low, high = self._limits[self._mode]
        self.entry.setToolTip(
            (f'Every line takes this long to reach its new set point '
             if self._mode == self.DURATION else
             f'Every line moves to its new set point at this pace ')
            + f'({low:g} to {high:g} {self.UNITS[self._mode]}).')
        self.unit.setToolTip('Click to ramp by a pace in SLPM/s instead.'
                             if self._mode == self.DURATION else
                             'Click to ramp by a time in seconds instead.')

    def _typed(self):
        low, high = self._limits[self._mode]
        try:
            value = float(self.entry.text())
        except ValueError:
            value = None
        if value is not None and math.isfinite(value):
            value = max(low, min(high, value))
            if value != self._figures[self._mode]:
                self._figures[self._mode] = value
                self.changed.emit()
        # Whatever was typed, the field shows the figure in force.
        self._paint()

    def _flip(self):
        self._mode = (self.RATE if self._mode == self.DURATION
                      else self.DURATION)
        self._paint()
        self.changed.emit()


# ---------------------------------------------------------------------- #
#  Safety bar                                                             #
# ---------------------------------------------------------------------- #
class SafetyBar(QWidget):
    """Batch send and zero commands, built into the tab strip's corner.

    It lives in this module because it is part of the operation surface, but
    it is mounted by the main window rather than by the tab: an emergency
    control that is only reachable from the tab you happen to be on is not an
    emergency control.

    ``vertical`` stacks the buttons for the sidebar.  All three share the one
    arming rule.  The two stops act on a click.  The send is a ``HoldButton``:
    ``send_all`` is called once it has been held all the way across.
    """

    def __init__(self, session, send_all, parent=None, *, vertical=False):
        super().__init__(parent)
        self.session = session
        layout = QVBoxLayout(self) if vertical else QHBoxLayout(self)
        if vertical:
            layout.setContentsMargins(0, 0, 0, 0)
        else:
            layout.setContentsMargins(theme.PAD_MD, theme.PAD_XS,
                                      theme.PAD_LG, theme.PAD_XS)
        layout.setSpacing(theme.PAD_SM)

        self.buttons = {}
        for text, handler, variant, tip in (
                ('SET ALL FLOWS', send_all, 'accent',
                 "Hold to send every controller card's SP together."),
                ('ZERO FUEL', session.zero_fuel, None,
                 'Zero every assigned non-air controller.'),
                ('ZERO ALL', session.zero_all, None,
                 'Zero every assigned controller.')):
            if variant:
                # Held, not clicked, and a ``FadeButton`` underneath so the
                # window can fade it between its two looks.
                button = HoldButton(text)
                button.setProperty('variant', variant)
                button.held.connect(handler)
            else:
                # The stops never change look, never fade and never wait.
                button = motion.FadeButton(text)
                button.setObjectName('SafetyButton')
                # Wrapped rather than connected straight through: ``clicked``
                # carries a checked flag and these commands take no argument.
                button.clicked.connect(
                    lambda _checked=False, call=handler: call())
            button.setToolTip(tip)
            layout.addWidget(button)
            self.buttons[text] = button

        session.estop_armed_changed.connect(self._set_armed)
        self._set_armed(session.estop_armed)

    def _set_armed(self, armed):
        for button in self.buttons.values():
            button.setEnabled(bool(armed))
        self.setToolTip('' if armed else
                        'Connect the flow meters to arm these controls.')


# ---------------------------------------------------------------------- #
#  What a send would change                                               #
# ---------------------------------------------------------------------- #
def row_changes(row):
    """Whether sending ``row`` would give its controller a new set point.

    ``row`` is ``(gas, caption, colour, held, typed, zone)``, as
    ``OperationTab.send_rows`` returns them.  A field that is not a number is
    not sent, so it changes nothing.
    """
    held, typed = row[3], row[4]
    return typed is not None and (held is None or abs(typed - held) > 5e-4)


def typed_values(rows):
    """What the fields held when ``rows`` was read, to compare two readings."""
    return tuple(row[4] for row in rows)


class SendPreview(QFrame):
    """What Set all flows is about to change, shown above its button.

    Typed is not sent, and the batch button sends every field at once -- so
    after a ZERO ALL, for instance, it would put every line back to whatever
    its field still says.  This lists the lines that would change before the
    hold completes, under the zone each is in: what each controller holds
    now, and what its field would make it.  A line that would not change is
    not listed.

    A child of the window's root, raised, and let through by the pointer, so
    it never takes the press it is describing.  ``present`` fills and places
    it; it leaves when told to, or by itself after ``leave_after``.
    """

    IDLE, HOLDING, STALE = 'idle', 'holding', 'stale'

    WIDTH = 360

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName('SendPreview')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedWidth(theme.scale(self.WIDTH))
        self._rows = []
        self._anchor = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.PAD_MD, theme.PAD_SM + 2,
                                 theme.PAD_MD, theme.PAD_SM + 2)
        outer.setSpacing(theme.PAD_XS)
        self.title = label('', color=theme.TEXT_BRIGHT, size=10, bold=True)
        outer.addWidget(self.title)
        self.note = label('', color=theme.TEXT_MUTED, size=8)
        self.note.setWordWrap(True)
        outer.addWidget(self.note)
        self._body = None
        self._leave = QTimer(self)
        self._leave.setSingleShot(True)
        self._leave.timeout.connect(self.hide)
        self.hide()

    def rows(self):
        """The rows last presented."""
        return list(self._rows)

    def present(self, rows, anchor, state=IDLE, ramp='', ramp_note=''):
        """Show ``rows`` above ``anchor``, worded for ``state``.

        ``ramp`` is how the send would be ramped -- ``'over 10 s'`` -- when
        Set all flows has its own ramp on, and ``ramp_note`` what else is to
        be said about that.
        """
        self._leave.stop()
        self._rows = list(rows)
        self._anchor = anchor
        changing = [row for row in rows if row_changes(row)]
        invalid = sum(1 for row in rows if row[4] is None)
        count = len(changing)
        flows = f"{count} flow{'' if count == 1 else 's'}"
        if state == self.STALE:
            title = 'Not sent: the fields changed'
            note = 'A field changed while the button was held. Hold again.'
        elif not rows:
            title, note = 'Nothing to send', 'No controllers are assigned.'
        elif not changing:
            title = 'Nothing to send'
            note = ('Every set-point field already matches what its '
                    'controller holds.' if not invalid else '')
        elif state == self.HOLDING:
            title = (f'Ramping {flows} {ramp}: keep holding' if ramp
                     else f'Setting {flows}: keep holding')
            note = ramp_note
        else:
            title = (f'Hold to ramp {flows} {ramp}' if ramp
                     else f'Hold to set {flows}')
            note = ramp_note
        if invalid:
            # Not a row -- it changes nothing -- but not left unsaid either.
            note = (note + ' ' if note else '') + (
                f"{invalid} field{' is' if invalid == 1 else 's are'} not a "
                'number and will not be sent.')
        self.title.setText(title)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self._fill(changing)
        self._place()
        self.show()
        self.raise_()

    def leave_after(self, ms):
        """Stay ``ms`` longer, long enough to be read, then go."""
        if self.isVisible():
            self._leave.start(int(ms))

    def hideEvent(self, event):
        self._leave.stop()
        super().hideEvent(event)

    def _fill(self, rows):
        if self._body is not None:
            old, self._body = self._body, None
            self.layout().removeWidget(old)
            # Hide and clear pending events before detaching: a child shown
            # on an already-visible preview can still hold a queued Show
            # event, which after setParent(None) would raise it as a top-level
            # window and steal activation from the main window.
            old.hide()
            QCoreApplication.removePostedEvents(old)
            old.setParent(None)
            old.deleteLater()
        if not rows:
            return
        body = QWidget(self)
        grid = QGridLayout(body)
        grid.setContentsMargins(0, theme.PAD_XS, 0, 0)
        grid.setHorizontalSpacing(theme.PAD_SM)
        grid.setVerticalSpacing(2)
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        # Zones in the order the page has them, each under its own heading.
        zones = list(dict.fromkeys(row[5] for row in rows))
        line = 0
        for zone in zones:
            if zone:
                heading = label(zone.upper(), object_name='SideGroup')
                grid.addWidget(heading, line, 0, 1, 5)
                line += 1
            for gas, caption, color, held, typed, _zone in (
                    row for row in rows if row[5] == zone):
                name = QHBoxLayout()
                name.setSpacing(theme.PAD_XS + 1)
                name.addWidget(label(gas, color=color, size=9, bold=True))
                name.addWidget(label(caption, color=theme.TEXT_DIM, size=8,
                                     monospace=True))
                name.addStretch(1)
                grid.addLayout(name, line, 0)
                grid.addWidget(label('—' if held is None else f'{held:.3f}',
                                     color=theme.TEXT_MUTED, size=9,
                                     monospace=True), line, 1, right)
                grid.addWidget(label('→', color=theme.TEXT_DIM, size=9),
                               line, 2)
                grid.addWidget(label(f'{typed:.3f}', color=theme.TEXT_BRIGHT,
                                     size=9, bold=True, monospace=True),
                               line, 3, right)
                grid.addWidget(label(
                    'SLPM' if held is None else f'{typed - held:+.3f}',
                    color=theme.TEXT_DIM if held is None else theme.WARN,
                    size=8, monospace=True), line, 4, right)
                line += 1
        grid.setColumnStretch(0, 1)
        self.layout().addWidget(body)
        # Said outright: a child added to a widget already on screen is
        # otherwise shown a turn of the event loop later, and until then the
        # layout gives it no room.
        body.show()
        self._body = body

    def _place(self):
        parent, anchor = self.parentWidget(), self._anchor
        self.layout().activate()
        self.setFixedHeight(max(
            self.layout().totalHeightForWidth(self.width()),
            self.layout().totalMinimumSize().height()))
        if parent is None or anchor is None or not parent.isAncestorOf(anchor):
            return
        corner = anchor.mapTo(parent, QPoint(0, 0))
        self.move(max(0, min(corner.x(), parent.width() - self.width())),
                  max(0, corner.y() - self.height() - theme.PAD_SM))

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Solid under the sheet, as a menu is: it lies over the sidebar and
        # the page, and neither must read through its figures.
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BG_CARD_ALT))
        painter.drawRoundedRect(rect, theme.RADIUS_CARD, theme.RADIUS_CARD)
        paint_glass(self, tint=theme.veil(8), rim=theme.veil(34),
                    rim_high=theme.veil(58), painter=painter)
        painter.end()


# ---------------------------------------------------------------------- #
#  Operation tab                                                          #
# ---------------------------------------------------------------------- #
class OperationTab(QWidget):
    """Everything an operator touches between connecting and shutting down."""

    #: Emitted when the operator asks for a log file that does not resolve,
    #: so the window can put it in the status bar rather than a dialog.
    status = Signal(str)
    #: How many setpoint fields hold a value that has not been sent.
    unsent_changed = Signal(int)
    #: The saved-sequence folder has been re-read.
    saved_changed = Signal()
    #: The controller cards have been rebuilt from the assignment.
    cards_changed = Signal()

    def __init__(self, session, parent=None, *, optimiser=None, camera=None):
        super().__init__(parent)
        self.session = session
        self.camera = camera
        if optimiser is None:
            optimiser = getattr(session, '_optimiser_controller', None)
            if optimiser is None:
                optimiser = OptimiserController(session, session)
                session._optimiser_controller = optimiser
        self.optimiser = optimiser
        self._cards = {}
        self._card_keys = {}
        #: Unit to the largest figure that line has been asked for, and unit to
        #: the span its bar is currently drawn against.  Two dictionaries
        #: because the span is a rounded figure *above* the peak: feeding it
        #: back in as the next peak would make every pass inflate the bar.
        self._peaks = {}
        self._scales = {}
        self._stage_headers = {}
        self._target_tiles = {}
        self._combustion = {}
        self._combustion_std = {}
        #: Scope -> geometry selector, value entry, and unit label widgets. A
        #: list per scope because both mode-specific cards are built.
        self._combustion_geometry_combos = {}
        self._combustion_geometry_entries = {}
        self._combustion_geometry_units = {}
        #: Scope -> labels displaying the effective inlet area.
        self._combustion_area_labels = {}
        self._combustion_inlet_spins = {}
        self._combustion_live_boxes = []
        self._combustion_rate_combos = []
        self._combustion_menus = []
        #: Acquisition passes seen, and whether the cards are currently
        #: showing the paused state -- so pausing repaints once rather than
        #: on every pass it then declines to draw.
        self._combustion_tick = 0
        self._combustion_paused = False
        self._pending_generation = None
        # Kept on the session so an appearance re-theme, which rebuilds this
        # tab, does not unexpectedly put the operator back into list view.
        self._cards_view = getattr(session, 'controller_cards_view', 'list')
        if self._cards_view not in ('list', 'grid'):
            self._cards_view = 'list'

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._split = MotionSplitter(Qt.Orientation.Vertical)
        self._split.addWidget(self._build_columns())
        self.sequence_panel = SequencePanel(session)
        self._split.addWidget(self.sequence_panel)
        self._split.configure_panel(1, 'Sequence')
        self._split.setStretchFactor(0, 1)
        self._split.setStretchFactor(1, 0)
        self._split.set_default_sizes([520, 480])
        self._split.set_panel_collapsed(1, True, animate=False)
        self.panel_bar = self._build_panel_bar()
        outer.addWidget(self.panel_bar)
        outer.addWidget(self._split, 1)
        self._split.panelCollapsedChanged.connect(self._panel_collapsed)
        self._columns_splitter.panelCollapsedChanged.connect(
            self._controls_collapsed)

        session.mode_changed.connect(self._on_mode)
        session.connection_changed.connect(self._on_connection)
        session.monitoring_changed.connect(self._on_monitoring)
        session.assignments_changed.connect(self._rebuild_cards)
        session.autocalc_changed.connect(self._on_autocalc)
        session.targets_changed.connect(self._on_targets)
        session.samples_updated.connect(self._on_samples)
        session.logging_changed.connect(self._on_logging)
        session.udp_changed.connect(self._on_udp)
        session.logged.connect(self._on_logged)
        session.ramp_progress.connect(self._on_ramp)
        # A sequence just saved has to appear in the quick-play list without the
        # operator hunting for a refresh, and the list must not offer a second
        # run while one is already going out.
        session.sequence_saved.connect(self._refresh_saved)
        session.combustion_changed.connect(self._apply_combustion_prefs)

        self._apply_combustion_prefs()
        self._on_mode(session.operating_mode)
        self._on_connection(session.controllers_connected)
        self._on_monitoring(session.is_monitoring)
        # Assessed rather than read off the session: the cached pair is only
        # written when an assignment change is announced, and a tab built
        # after that has already happened would start out of step with it.
        config, problems = session.check_autocalc()
        self._on_autocalc(not problems, config)
        # The rest of the screen is signal-driven, which is only enough for a
        # tab that existed when the signal went out.  A tab built later — a
        # re-theme rebuilds the whole window — has to catch up from the state
        # the session is holding, or it opens claiming the run is idle while
        # the rig is running.
        self._on_targets(dict(session.target_flows))
        self._on_logging(session.logging_active, session.log_path)
        udp = session._udp
        self._on_udp(
            udp.listening,
            (f'Listening on {udp.host}:{udp.port}'
             if udp.listening else 'listener off'))
        self.optimiser.targets_ready.connect(self._load_optimiser_targets)

    # ------------------------------------------------------------------ #
    #  Mode strip                                                         #
    # ------------------------------------------------------------------ #
    def _build_monitor_strip(self):
        """Keep monitoring pinned above the left column's scroll area."""
        holder = QWidget()
        holder.setObjectName('Row')
        bar = QHBoxLayout(holder)
        bar.setContentsMargins(theme.PAD_LG, theme.PAD_SM,
                               theme.PAD_SM + 2, theme.PAD_SM)
        bar.setSpacing(theme.PAD_SM)

        bar.addStretch(1)
        self.monitor_btn = QPushButton('Start Monitoring')
        self.monitor_btn.setProperty('variant', 'accent')
        self.monitor_btn.setProperty('density', 'compact')
        self.monitor_btn.clicked.connect(
            lambda: self.session.toggle_monitoring())
        bar.addWidget(self.monitor_btn)
        return holder

    def _toggle_sequence(self, shown):
        self._split.set_panel_collapsed(1, not shown)

    def _build_panel_bar(self):
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(theme.PAD_LG, theme.PAD_XS,
                                  theme.PAD_LG, theme.PAD_XS)
        layout.setSpacing(theme.PAD_SM)
        # Pressed in means the setup controls are folded away.
        self.controllers_only_btn = QPushButton('Controller only view')
        self.controllers_only_btn.setCheckable(True)
        self.controllers_only_btn.setToolTip('Fold the setup controls and show only the controllers')
        self.controllers_only_btn.toggled.connect(
            lambda only: self._columns_splitter.set_panel_collapsed(0, only))
        self.sequence_panel_btn = QPushButton('Sequence')
        # The one switch for the record and replay panel, under the name
        # the rest of the module has always used for it.
        self.sequence_btn = self.sequence_panel_btn
        self.sequence_panel_btn.setCheckable(True)
        self.sequence_panel_btn.setToolTip('Show or fold the record / replay panel')
        self.sequence_panel_btn.toggled.connect(self._toggle_sequence)
        for button in (self.controllers_only_btn, self.sequence_panel_btn):
            button.setObjectName('PanelToggle')
            button.setProperty('density', 'compact')
            layout.addWidget(button)
        reset = QPushButton('Reset layout')
        reset.setProperty('density', 'compact')
        reset.setToolTip('Restore the default columns and fold the sequence panel')
        reset.clicked.connect(self._reset_panel_layout)
        layout.addWidget(reset)
        for button in self._cards_view_buttons.values():
            layout.addWidget(button)
        layout.addSpacing(theme.PAD_MD)
        layout.addWidget(label('MODE', color=theme.TEXT_DIM, size=7, bold=True))
        self._mode_buttons = {}
        for mode, text in ((MODE_STANDARD, 'Standard'),
                           (MODE_STAGED, 'Staged (RQL)')):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setProperty('density', 'compact')
            button.clicked.connect(
                lambda _checked=False, value=mode:
                self.session.set_operating_mode(value))
            layout.addWidget(button)
            self._mode_buttons[mode] = button
        layout.addStretch(1)
        return bar

    def _controls_collapsed(self, index, collapsed):
        if index == 0:
            self.controllers_only_btn.blockSignals(True)
            self.controllers_only_btn.setChecked(collapsed)
            self.controllers_only_btn.blockSignals(False)

    def _panel_collapsed(self, index, collapsed):
        if index != 1:
            return
        self.sequence_panel_btn.blockSignals(True)
        self.sequence_panel_btn.setChecked(not collapsed)
        self.sequence_panel_btn.blockSignals(False)
        if not collapsed:
            # Refresh whichever way the panel opens: button, keyboard or drag.
            self._refresh_saved()

    def _reset_panel_layout(self):
        self._columns_splitter.reset_layout()
        self._toggle_sequence(False)

    # ------------------------------------------------------------------ #
    #  Columns                                                            #
    # ------------------------------------------------------------------ #
    def _build_columns(self):
        splitter = MotionSplitter(Qt.Orientation.Horizontal)
        self._columns_splitter = splitter
        splitter.addWidget(self._build_left_column())
        splitter.addWidget(self._build_right_column())
        splitter.configure_panel(0, 'Controls')
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.set_default_sizes([
            theme.scale(OPERATION_LEFT_START_WIDTH),
            theme.scale(OPERATION_RIGHT_START_WIDTH),
        ])
        return splitter

    @staticmethod
    def _scroll_column():
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The viewport would otherwise fill itself opaquely and mask the
        # backdrop the cards are supposed to be floating over.
        scroll.viewport().setAutoFillBackground(False)
        return scroll

    def _build_left_column(self):
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_monitor_strip())
        column.addWidget(self._build_left_cards(), 1)
        return holder

    def _build_left_cards(self):
        scroll = self._scroll_column()
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(theme.PAD_LG, theme.PAD_LG,
                                  theme.PAD_SM + 2, theme.PAD_LG)
        column.setSpacing(theme.CARD_GAP)
        if self.camera is not None:
            from .qt_camera import BurnerCameraCard
            self.camera_card = BurnerCameraCard(self.camera)
            column.addWidget(self.camera_card)
        column.addWidget(self._card_logging())
        self._autocalc_card = self._card_autocalc()
        column.addWidget(self._autocalc_card)
        # Saved sequences are listed in the window's sidebar, which reads
        # them from here.
        self._refresh_saved()
        column.addWidget(self._card_syslog())
        column.addStretch(1)
        scroll.setWidget(holder)
        # Wide enough that the fixed-width entry fields never force a clip;
        # the splitter can still be dragged wider.  The layout's minimum, not
        # its preferred width: the sidebar took a share of the window, and
        # this column asking for its comfortable width as well left the
        # controller cards beside it too little to show their readings.
        scroll.setMinimumWidth(holder.minimumSizeHint().width() + 26)
        return scroll

    # -- logging --------------------------------------------------------- #
    def _card_logging(self):
        card = Card(
            'Logging & Acquisition',
            help_text=('Write one CSV row per completed monitoring pass. The '
                       'columns are fixed from the assignment present when '
                       'logging starts, so zones cannot move while a log is '
                       'open. The LabVIEW UDP listener accepts "log" to open '
                       'a timestamped copy and "stop" to close it; rows are '
                       'written only while monitoring is running.'))

        self.log_path = QLineEdit(str(DEFAULT_LOG_DIR / 'run.csv'))
        self.log_path.setMaximumWidth(theme.scale(280))
        self.log_path.setMinimumWidth(theme.scale(100))
        self.log_path.setToolTip(self.log_path.text())
        self.log_path.textChanged.connect(self.log_path.setToolTip)
        # textEdited, not textChanged: the field is also written to from
        # ``_on_logging`` to show the file actually opened, and a LabVIEW run
        # opens a timestamped sibling.  Feeding that back would stamp the
        # stamp, and every unattended trigger would lengthen the name again.
        self.log_path.textEdited.connect(self._remember_log_destination)
        self._remember_log_destination(self.log_path.text())
        browse = QPushButton('Browse…')
        browse.setProperty('variant', 'quiet')
        browse.clicked.connect(self._browse_log)
        caption = QLabel('Log file')
        caption.setObjectName('FieldLabel')
        card.add(row(caption, self.log_path, browse, None))

        self.logging_btn = QPushButton('Start Logging')
        self.logging_btn.setProperty('variant', 'accent')
        self.logging_btn.clicked.connect(self._toggle_logging)
        # Compatibility for callers which used the old start-button name.
        # This is the same widget, not a second visible action.
        self.start_log_btn = self.logging_btn
        self.log_state = label('OFF', color=theme.TEXT_DIM, size=9,
                               monospace=True)
        card.add(row(self.logging_btn, self.log_state, None))

        self.recording_photo_toggle = QCheckBox('Take a burner photo when recording starts')
        self.recording_photo_toggle.setToolTip(
            'Take one photo for each manual or LabVIEW-triggered data recording. '
            'Photos use the output folder in the Camera tab. '
            'Changes apply to the next recording; camera failures do not stop data logging.')
        photo = getattr(self.session, 'recording_photo', None)
        self.recording_photo_toggle.setEnabled(photo is not None)
        if photo is not None:
            self.recording_photo_toggle.setChecked(photo.enabled)
            self.recording_photo_toggle.toggled.connect(photo.set_enabled)
        card.add(self.recording_photo_toggle)

        udp = self.session._udp
        self._udp_listening = bool(udp.listening)
        initial_host = udp.host if udp.listening else '127.0.0.1'
        initial_port = udp.port if udp.listening else 5056
        grid, entries = field_grid([('LabVIEW UDP host', initial_host),
                                    ('LabVIEW UDP port', initial_port)],
                                   columns=1, width=96)
        self.udp_host = entries['LabVIEW UDP host']
        self.udp_port = entries['LabVIEW UDP port']
        card.add_layout(grid)

        self.udp_btn = QPushButton('Start Listener')
        self.udp_btn.setProperty('variant', 'quiet')
        self.udp_btn.clicked.connect(self._toggle_udp)
        self.udp_state = label('listener off', color=theme.TEXT_DIM, size=8,
                               monospace=True)
        card.add(row(self.udp_btn, self.udp_state, None))

        return card

    def _remember_log_destination(self, text):
        """Tell the session where an unattended log should be written.

        A LabVIEW ``log`` datagram opens a file with nobody at the keyboard,
        so the destination cannot be read off this field at the moment it
        arrives — the tab that owns the field is thrown away and rebuilt on a
        re-theme.  It is pushed across as it is typed instead.
        """
        self.session.log_destination = text
        self.session.log_dir = DEFAULT_LOG_DIR

    def _browse_log(self):
        DEFAULT_LOG_DIR.mkdir(parents=True, exist_ok=True)
        path, _filter = QFileDialog.getSaveFileName(
            self, 'Log file', self.log_path.text() or str(DEFAULT_LOG_DIR),
            'CSV files (*.csv);;Excel workbooks (*.xlsx);;All files (*)')
        if path:
            self.log_path.setText(path)
            self._remember_log_destination(path)

    def _start_logging(self):
        # ``resolve_log_path`` answers with two paths: the destination to show
        # the operator, and the file actually opened.  They differ for LabVIEW
        # runs, which get a timestamped sibling per session.
        shown, actual = self.session.resolve_log_path(
            self.log_path.text(), DEFAULT_LOG_DIR)
        self.log_path.setText(str(shown))
        self.session.start_logging(actual)

    def _toggle_logging(self):
        if self._logging_active:
            self.session.stop_logging()
        else:
            self._start_logging()

    def _toggle_udp(self):
        if self._udp_listening:
            self.session.stop_udp()
        else:
            self.session.start_udp(self.udp_host.text().strip() or '127.0.0.1',
                                   int(_number(self.udp_port, 5056)))

    # -- auto-calculate --------------------------------------------------- #
    def _card_autocalc(self):
        card = Card(
            'Auto-Calculate Flows', index=1,
            help_text=('Calculate and store controller targets from firing '
                       'power, hydrogen fraction, stage split, and equivalence '
                       'ratios. Calculation alone never sends a flow command.'))
        grid, entries = field_grid([
            ('Power (kW)', 10), ('H₂ percentage (%)', 30),
            ('Stage 1 split (%)', 99.99), ('φ stage 1', 1.1),
            ('φ global', 0.6),
        ])
        self._calc_fields = entries
        card.add_layout(grid)

        calculate = QPushButton('Calculate && Store Targets   (no flows sent)')
        calculate.setProperty('variant', 'accent')
        calculate.clicked.connect(self._calculate)
        card.add(calculate)

        self.calc_status = QLabel('No targets stored yet.')
        self.calc_status.setObjectName('Hint')
        self.calc_status.setWordWrap(True)
        card.add(self.calc_status)

        tiles = QGridLayout()
        tiles.setSpacing(theme.PAD_SM)
        for index, key in enumerate(TARGET_KEYS):
            tile = MetricTile(SHORT_LABELS[key])
            tile.set_value('—')
            tiles.addWidget(tile, index // 3, index % 3)
            self._target_tiles[key] = tile
        card.add_layout(tiles)
        return card

    def _calculate(self):
        fields = self._calc_fields
        request = rql.AutoCalcRequest(
            power_kw=_number(fields['Power (kW)']),
            h2_fraction=_number(fields['H₂ percentage (%)']) / 100.0,
            phi_stage1=_number(fields['φ stage 1']),
            phi_global=_number(fields['φ global']),
            split_rich=_number(fields['Stage 1 split (%)']) / 100.0)
        config = self.session.autocalc_config or rql.FULL_RQL
        try:
            targets = rql.auto_calc(request, config=config,
                                    calculator=self.session.calc)
        except rql.AutoCalcError as exc:
            self.calc_status.setText(str(exc))
            self.calc_status.setStyleSheet(f'color: {theme.DANGER_HOVER};')
            return
        self.session.set_autocalc_request(request)
        self.calc_status.setStyleSheet('')
        stored = self.session.set_targets(targets)
        dropped = len(targets) - len(stored)
        summary = (f"Targets stored for {request.power_kw:g} kW · "
                   f"{request.h2_fraction * 100:g}% H₂ · "
                   f"φ global {request.phi_global:g}.")
        if dropped:
            summary += (f"  {dropped} target(s) had no assigned controller "
                        "and were discarded.")
        self.calc_status.setText(summary)

    def _on_targets(self, targets):
        for key, tile in self._target_tiles.items():
            value = targets.get(key)
            tile.set_value('—' if value is None else f'{value:.2f}')
        # New targets change what the bars are measured against.
        self._refresh_readings(force=True)

    def _load_optimiser_targets(self, targets):
        """Populate fields only; never emit a setpoint request here."""
        for unit, card in self._cards.items():
            card.entry.setText(f"{targets.get(self._card_keys[unit], 0.0):.2f}")
        request = self.session.autocalc_request
        for name, value in (
                ('Power (kW)', request.power_kw),
                ('H₂ percentage (%)', request.h2_fraction * 100),
                ('Stage 1 split (%)', request.split_rich * 100),
                ('φ stage 1', request.phi_stage1), ('φ global', request.phi_global)):
            self._calc_fields[name].setText(f'{value:.8g}')
        self.calc_status.setText('Optimiser targets loaded into controller fields, including zero '
                                'for pilot/unused lines. No commands sent; review before applying.')

    def _on_autocalc(self, available, config):
        """Reflect what the current assignment can actually calculate."""
        split = self._calc_fields.get('Stage 1 split (%)')
        if split is not None:
            # No assessment yet means nothing has ruled the second stage out.
            staged_split = (config or rql.FULL_RQL) == rql.FULL_RQL
            split.setEnabled(staged_split)
            split.setToolTip('' if staged_split else
                             'This assignment has no second fuel zone, so all '
                             'the fuel goes through stage 1.')
        if not available:
            self.calc_status.setText(UNAVAILABLE_NOTE)
        elif self.calc_status.text() == UNAVAILABLE_NOTE:
            # The assignment that made it unavailable has been repaired; a
            # refusal left on screen after the reason is gone is worse than
            # no message, because the operator stops reading the line.
            self.calc_status.setText('No targets stored yet.')

    def _on_ramp(self, key, percent):
        self.status.emit(
            f'{roles.ROLE_LABELS.get(key, key)}: ramping {percent}%')

    def send_all(self, *, seconds=None, rate=None):
        """Send every card's field together.

        ``seconds`` or ``rate`` (SLPM/s) ramps every line that way instead of
        by its own controller's ramp setting.
        """
        if seconds is None and rate is None:
            for card in self._cards.values():
                card._emit_setpoint()
            self.status.emit(
                f'{len(self._cards)} controller setpoint(s) queued together.')
            return
        self._batch_ramp = ({'seconds': seconds} if seconds is not None
                            else {'rate': rate})
        try:
            for card in self._cards.values():
                card._emit_setpoint()
        finally:
            self._batch_ramp = {}
        pace = (f'over {seconds:g} s' if seconds is not None
                else f'at {rate:g} SLPM/s')
        self.status.emit(
            f'{len(self._cards)} controller setpoint(s) ramped together '
            f'{pace}.')

    def lines_ramped_faster_than_protected(self, *, seconds=None, rate=None):
        """The lines a batch ramp would move quicker than they otherwise may.

        A pilot or air line is never moved in less than ``MANUAL_RAMP_S`` by
        its own card.  The batch ramp can ask for less, and these are the
        gases of the lines it would do that to.
        """
        names = []
        for unit, card in self._cards.items():
            key = self._card_keys.get(unit)
            typed = card.typed_setpoint()
            if key not in roles.RAMP_KEYS or typed is None:
                continue
            journey = abs(typed - self.session.flow_for_role(key))
            if journey <= 5e-4:
                continue
            took = seconds if seconds is not None else journey / rate
            if took < MANUAL_RAMP_S:
                names.append(card.title()[0])
        return names

    def unsent_count(self):
        """How many setpoint fields hold something that has not been sent."""
        return sum(1 for card in self._cards.values() if card.has_unsent())

    def _announce_unsent(self):
        self.unsent_changed.emit(self.unsent_count())

    def send_rows(self):
        """What Set all flows would write, one row per controller.

        Each row is ``(gas, caption, colour, held, typed, zone)``.  ``held``
        is ``None`` for a controller that has not reported a set point, and
        ``typed`` is ``None`` for a field that is not a number, which is not
        sent.  ``zone`` is the zone the controller is assigned to, ``''`` for
        none.  ``send_all`` stays the plain, immediate batch write; the
        window shows these rows while its button is held, before it calls it.
        """
        # The cards are only repainted while this page is showing, so what
        # each controller holds is read again here rather than trusted.
        self._refresh_readings(force=True)
        rows = []
        for unit, card in self._cards.items():
            gas, _caption = card.title()
            _gas, zone = self.session.selection.get(unit, ('', ''))
            rows.append((gas, f'Unit {unit}', card._accent.name(),
                         card.held_setpoint(), card.typed_setpoint(),
                         str(zone or '')))
        return rows

    # -- sequence --------------------------------------------------------- #
    def _refresh_saved(self, *_args):
        """Re-read the sequence folder, newest first, and say it changed.

        Cheap enough to do on every relevant event rather than watching the
        directory: it is one ``glob`` of a folder holding a handful of files,
        and a list that quietly disagrees with the disk is worse than a
        ``glob``.
        """
        try:
            paths = sorted(Path(self.session.sequence_dir).glob('*.fcseq.json'),
                           key=lambda path: path.stat().st_mtime, reverse=True)
        except OSError:
            # No folder yet, or one we cannot read.  Nothing has been saved that
            # we could offer, which is not an error worth a dialog.
            paths = []
        self._saved_paths = [str(path) for path in paths[:20]]
        self.saved_changed.emit()

    def saved_paths(self):
        """The files the quick list is showing, newest first."""
        return list(getattr(self, '_saved_paths', ()))

    def open_saved(self, path):
        """Load one saved sequence into the editor.  Nothing moves."""
        return self._open_saved(path)

    def play_saved(self, path):
        """Load one saved sequence and run it once, after the usual checks."""
        return self._play_saved(path)

    def rename_saved(self, path):
        """Ask for a new name for one saved sequence."""
        return self._rename_saved(path)

    def delete_saved(self, path):
        """Delete one saved sequence, once the operator confirms."""
        return self._delete_saved(path)

    def _open_saved(self, path):
        if not self._load_saved(path):
            return False
        # Shown, because a sequence that has been loaded and is nowhere to be
        # seen is indistinguishable from a click that did nothing.
        self.sequence_btn.setChecked(True)
        self.status.emit(f"Loaded '{self.session.sequence.name}' — press "
                         'Replay on the panel, or ▶ beside its name, to '
                         'run it.')
        return True

    def _load_saved(self, path):
        """Read the file onto the session, or say what stopped it."""
        if self.session.sequence_state != SEQ_IDLE:
            self.status.emit('Finish the recording or replay in progress first.')
            return False
        # ``load_sequence`` has already said why when it answers None.
        return self.session.load_sequence(Path(path)) is not None

    def _play_saved(self, path):
        """Load one saved sequence and run it once, if the rig is where it starts.

        The check is on the *measured* flows rather than on the commanded ones.
        What matters is where the rig actually is: a replay primes by writing the
        opening setpoints, so starting one from somewhere else means every line
        jumps at t=0, and on the air and pilot lines that is a transient into the
        burner rather than a transition.
        """
        if not self._load_saved(path):
            return False
        sequence = self.session.sequence
        flows = {track.key: self.session.flow_for_role(track.key)
                 for track in sequence.tracks}
        mismatches = opening_mismatches(sequence, flows)
        if mismatches and not self._confirm_start(sequence, mismatches):
            return False
        # Shown before it runs: a sequence started from a one-line list still
        # deserves the timeline, the curves and the Stop button.
        self.sequence_btn.setChecked(True)
        return bool(self.sequence_panel.request_replay(repeats=1))

    def _rename_saved(self, path):
        """Ask for a new saved-sequence name, then rename file and metadata."""
        target = Path(path)
        current = target.name[:-len(SEQUENCE_SUFFIX)]
        name, accepted = QInputDialog.getText(
            self, 'Rename saved sequence', 'New name:', text=current)
        if not accepted:
            return
        if not self._rename_saved_to(target, name):
            return

    def _rename_saved_to(self, path, name):
        """Rename one sequence without overwriting another saved run."""
        target = Path(path)
        try:
            clean_name = _sequence_stem(name)
        except ValueError as exc:
            self.status.emit(f'Could not rename sequence: {exc}')
            return False

        destination = target.with_name(clean_name + SEQUENCE_SUFFIX)
        if destination == target:
            return True
        if destination.exists():
            self.status.emit(
                f"Could not rename sequence: '{clean_name}' already exists.")
            return False

        try:
            renamed = Sequence.load(target)
            renamed.name = clean_name
            renamed.path = None
            renamed.save(destination)
        except Exception as exc:
            self.status.emit(f'Could not rename {target.name}: {exc}')
            return False

        try:
            target.unlink()
        except OSError as exc:
            # The old file is still the authoritative copy.  Remove the newly
            # written sibling so a failed rename never leaves two entries.
            try:
                destination.unlink()
            except OSError:
                self.status.emit(
                    f'Could not remove {target.name} after writing '
                    f'{destination.name}: {exc}. Both files remain.')
            else:
                self.status.emit(f'Could not rename {target.name}: {exc}')
            self._refresh_saved()
            return False

        current = self.session.sequence
        if current is not None and current.path is not None:
            try:
                same_sequence = current.path.resolve() == target.resolve()
            except OSError:
                same_sequence = current.path == target
            if same_sequence:
                # Preserve edits currently open on the panel; renaming a saved
                # file must not reload its older on-disk curve over that work.
                current.name = clean_name
                current.path = destination
                self.session.set_sequence(current)

        self.status.emit(
            f"Renamed '{target.name[:-len(SEQUENCE_SUFFIX)]}' to "
            f"'{clean_name}'.")
        self._refresh_saved()
        return True

    def _delete_saved(self, path):
        """Remove one saved sequence from disk, once the operator confirms.

        The file goes for good -- there is no undo and nothing is moved to the
        recycle bin, because the sequence folder is the app's own and a
        half-deleted entry sitting in it would still be listed.  So the name is
        put in front of the operator first.

        What is on the panel is left exactly as it is, even when it was loaded
        from the file just deleted.  The curves on screen are the operator's
        working copy; discarding them because their origin was removed would
        throw away editing they may be about to save under another name.
        """
        target = Path(path)
        box = motion.fade_in(QMessageBox(self))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('Delete this sequence?')
        box.setText(f"Delete '{target.name[:-len('.fcseq.json')]}'?")
        box.setInformativeText(
            f'{target}\n\nThe file is removed from disk and cannot be '
            'recovered from here. Anything already loaded onto the panel '
            'stays there and can be saved again under a new name.')
        delete = box.addButton('Delete', QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is not delete:
            return

        try:
            target.unlink()
        except OSError as exc:
            # Open in another program, or on a share that has gone away.  The
            # list is re-read anyway: if it went despite the error, saying it
            # did not would be worse than the error.
            self.status.emit(f'Could not delete {target.name}: {exc}')
        else:
            self.status.emit(f'Deleted {target.name}.')
        self._refresh_saved()

    def _confirm_start(self, sequence, mismatches):
        """Name the lines that disagree, and let the operator overrule it."""
        lines = '\n'.join(
            f"    {track.label}:  starts at {wanted:.3f} — now {actual:.3f} SLPM"
            for track, wanted, actual in mismatches[:8])
        more = ('\n    …and '
                f'{len(mismatches) - 8} more') if len(mismatches) > 8 else ''
        box = motion.fade_in(QMessageBox(self))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('Flows do not match the start of this sequence')
        box.setText(f"'{sequence.name}' does not open where the rig is standing.")
        box.setInformativeText(
            f"{lines}{more}\n\nRunning it now writes those opening setpoints "
            "immediately, so each line above moves in one step at t = 0. Set "
            "the flows to match first, or run it anyway if the jump is "
            "acceptable.")
        play = box.addButton('Run anyway', QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is play

    # -- system log ------------------------------------------------------- #
    def _card_syslog(self):
        card = Card(
            'System Log', collapsed=True,
            help_text=('Show recent connection, control, logging, sequence, '
                       'and safety events. The newest 2,000 lines are kept.'))
        self.syslog = QPlainTextEdit()
        self.syslog.setReadOnly(True)
        self.syslog.setFixedHeight(theme.scale(140))
        # A run can log thousands of lines; without a cap the widget grows
        # without bound behind a collapsed header where nobody would see it.
        self.syslog.setMaximumBlockCount(2000)
        card.add(self.syslog)
        return card

    def _on_logged(self, channel, text):
        if channel == 'system':
            self.syslog.appendPlainText(text)

    # ------------------------------------------------------------------ #
    #  Right column                                                       #
    # ------------------------------------------------------------------ #
    def _build_right_column(self):
        # Scrolled, like the left column.  Readings are the one thing on this
        # screen that must never be squeezed: raise the base font and a plain
        # layout answers the shortfall by compressing every widget that will
        # allow it, which clips the setpoint entries rather than whitespace.
        scroll = self._scroll_column()
        # Sideways too, where the window is too narrow for a full controller
        # row: a reading that has to be scrolled to is still there, and one
        # cut off by the edge of the column is not.
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Before it comes to scrolling, the rows give up a column: see
        # ``_fit_cards``.
        self._cards_scroll = scroll
        self._cards_full_width = None
        scroll.viewport().installEventFilter(self)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(theme.PAD_SM + 2, theme.PAD_LG,
                                  theme.PAD_LG, theme.PAD_LG)
        column.setSpacing(theme.CARD_GAP)

        self._cards_card = Card(
            'Controllers', collapsible=False,
            help_text=('View readings and enter setpoints. Use each controller\'s '
                       'menu to set its display scale, command limit and ramp rate.'))
        self._cards_view_buttons = {}
        for view, text in (('list', 'List'), ('grid', 'Grid')):
            button = QPushButton(text)
            button.setObjectName(
                'ControllerListView' if view == 'list'
                else 'ControllerGridView')
            button.setAccessibleName(f'Show controllers in {view} view')
            button.setCheckable(True)
            button.setProperty('density', 'compact')
            button.clicked.connect(
                lambda _checked=False, selected=view:
                self._set_cards_view(selected))
            self._cards_view_buttons[view] = button
        self._sync_cards_view_buttons()
        self._empty_note = label(
            'Connect and assign controllers in Connection & Assignment.',
            color=theme.TEXT_DIM, size=9)
        self._empty_note.setWordWrap(True)
        self._cards_card.add(self._empty_note)

        # The cards live in their own holder rather than directly in the card
        # body, so a rebuild can empty one layout instead of picking the
        # controllers back out of a layout that also holds the empty note and
        # the trailing stretch.
        self._cards_holder = QWidget()
        self._cards_layout = QGridLayout(self._cards_holder)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setHorizontalSpacing(theme.PAD_SM)
        self._cards_layout.setVerticalSpacing(theme.PAD_SM)
        self._cards_layout.setColumnStretch(0, 1)
        self._cards_layout.setColumnStretch(1, 1)
        self._cards_card.add(self._cards_holder)
        self._cards_card.body_layout.addStretch(1)
        column.addWidget(self._cards_card, 1)

        self._combustion_card = self._build_combustion_staged()
        column.addWidget(self._combustion_card)
        self._combustion_std_card = self._build_combustion_standard()
        column.addWidget(self._combustion_std_card)
        scroll.setWidget(holder)
        return scroll

    # -- combustion estimate ---------------------------------------------- #
    #
    # Two cards, built once and shown one at a time.  They answer the same
    # question from the two shapes the rig comes in: the staged card reads the
    # RQL roles, so its numbers agree stage by stage with the ignition
    # sequence and the CSV; the standard card reads the assigned *gas* of
    # every controller, because a burner that is not staged has no roles and
    # three NH₃ lines into one inlet are simply three NH₃ lines.
    #
    # Everything on both is derived from flows the meters are already
    # reporting.  Nothing here is written to hardware, and nothing here
    # touches acquisition, logging or the ramps -- which is what makes it safe
    # to pause.

    def _tile_strip(self, specs, store, *, size=10):
        """A row of tiles from ``[(key, caption, colour)]``, kept in ``store``."""
        strip = QHBoxLayout()
        strip.setSpacing(theme.PAD_SM + 1)
        for key, caption, color in specs:
            if key is None:
                # A hairline between the measured flows and what was worked
                # out from them: two different kinds of number, and the eye
                # should not have to be told which is which.
                separator = QWidget()
                separator.setFixedWidth(1)
                separator.setStyleSheet(theme.in_mode(
                    'background-color: rgba(255, 255, 255, 24);'))
                strip.addSpacing(theme.PAD_XS)
                strip.addWidget(separator)
                strip.addSpacing(theme.PAD_XS)
                continue
            tile = MetricTile(caption, color=color, size=size)
            tile.setSizePolicy(QSizePolicy.Policy.Preferred,
                               QSizePolicy.Policy.Preferred)
            strip.addWidget(tile, 1)
            store[key] = tile
        return strip

    def _build_combustion_staged(self):
        card = Card(
            'Combustion — Staged', collapsible=False,
            help_text=('The pilot share of Stage 1 fuel by volume, plus each '
                       "stage's live φ, power, and inlet bulk velocity. Enter "
                       'the two inlet cross-sectional areas to calculate '
                       'velocity. Nothing here is sent to the controllers.'))

        # Three compact columns preserve the original card height while still
        # giving each part of the burner a clear visual boundary.  The pilot
        # is deliberately separate from Stage 1 even though its methane is
        # included in the Stage 1 and global combustion balances.
        groups = QHBoxLayout()
        groups.setSpacing(theme.PAD_MD)
        groups.addWidget(self._combustion_group(
            'PILOT', 'SHARE OF STAGE 1 FUEL', (
                ('pilot_split', 'PILOT SPLIT  %', theme.TEXT_BRIGHT),
            )), 2)
        groups.addWidget(self._combustion_group(
            'STAGE 1', 'PILOT INCLUDED', (
                ('phi1', 'φ', theme.TEXT_BRIGHT),
                ('vel1', 'INLET VEL  m/s', theme.TEXT_BRIGHT),
                ('power1', 'POWER  kW', theme.TEXT_BRIGHT),
            )), 3)
        groups.addWidget(self._combustion_group(
            'STAGE 2', '', (
                ('phi2', 'φ', theme.TEXT_BRIGHT),
                ('vel2', 'INLET VEL  m/s', theme.TEXT_BRIGHT),
                ('power2', 'POWER  kW', theme.TEXT_BRIGHT),
            )), 3)
        card.add_layout(groups)

        for key in ('phi1', 'phi2'):
            self._combustion[key].value.setFont(mono(16, True))
        self._attach_combustion_menu(card, (
            (SCOPE_STAGE1, 'Stage 1 inlet'),
            (SCOPE_STAGE2, 'Stage 2 inlet'),
        ))
        return card

    def _combustion_group(self, title, subtitle, specs):
        """A compact horizontal group of the few values used during a run."""
        group = QFrame()
        group.setObjectName('CombustionStageCard')
        layout = QVBoxLayout(group)
        layout.setContentsMargins(theme.PAD_MD, theme.PAD_SM + 2,
                                  theme.PAD_MD, theme.PAD_MD)
        layout.setSpacing(theme.PAD_SM)

        heading = QHBoxLayout()
        heading.setSpacing(theme.PAD_SM)
        heading.addWidget(label(title, color=theme.TEXT_BRIGHT, size=9, bold=True,
                                object_name='CombustionGroupTitle'))
        if subtitle:
            # Free to break over two lines, so the longest subtitle does not
            # set the narrowest the three groups can be drawn side by side.
            note = label(subtitle, color=theme.TEXT_MUTED, size=7,
                         object_name='CombustionGroupSubtitle')
            note.setWordWrap(True)
            heading.addWidget(note, 1)
        else:
            heading.addStretch(1)
        layout.addLayout(heading)
        # The tiles sit on the bottom edge, so they stay level across the
        # groups when one heading has broken onto a second line.
        layout.addStretch(1)

        layout.addLayout(self._tile_strip(specs, self._combustion, size=12))
        return group

    def _build_combustion_standard(self):
        card = Card(
            'Combustion', collapsible=False,
            help_text=('Live φ, power, and inlet bulk velocity for the gases '
                       'assigned to the standard single-inlet rig. Use the '
                       'menu to set inlet diameter and estimate refresh.'))
        strip = self._tile_strip((
            ('phi', 'φ', theme.TEXT_BRIGHT),
            ('vel', 'INLET VEL  m/s', theme.TEXT_BRIGHT),
            ('power', 'POWER  kW', theme.TEXT_BRIGHT),
        ), self._combustion_std, size=12)
        self._combustion_std['phi'].value.setFont(mono(16, True))
        card.add_layout(strip)
        self._attach_combustion_menu(card, ((SCOPE_ALL, 'Inlet'),))
        return card

    def _attach_combustion_menu(self, card, scopes):
        """Put inlet geometry and refresh controls behind a header menu."""
        button = QPushButton('☰')
        button.setObjectName('CardMenuButton')
        button.setAccessibleName('Combustion estimate settings')
        button.setToolTip('Inlet geometry and live-estimate settings')
        button.setFixedSize(theme.scale(30), theme.scale(26))

        menu = motion.fade_in(QMenu(button))
        menu.setObjectName('CombustionSettingsMenu')
        panel = QWidget()
        panel.setObjectName('CombustionMenuPanel')
        panel.setMinimumWidth(theme.scale(360))
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(theme.PAD_MD, theme.PAD_MD,
                                  theme.PAD_MD, theme.PAD_MD)
        layout.setSpacing(theme.PAD_SM)
        layout.addWidget(label('ESTIMATE SETTINGS', color=theme.TEXT_BRIGHT,
                               size=8, bold=True))

        for scope, caption in scopes:
            geometry_mode = QComboBox()
            geometry_mode.setObjectName('CombustionGeometryMode')
            geometry_mode.addItem('Diameter', GEOMETRY_DIAMETER)
            geometry_mode.addItem('Area', GEOMETRY_AREA)
            geometry_mode.setFixedWidth(theme.scale(98))
            geometry_mode.setToolTip(
                'Use diameter for a circular inlet, or enter the actual '
                'cross-sectional area for square and other inlet shapes.')
            geometry_mode.currentIndexChanged.connect(
                lambda _index, scope=scope, combo=geometry_mode:
                self._on_combustion_geometry(scope, combo.currentData()))
            self._combustion_geometry_combos.setdefault(scope, []).append(geometry_mode)
            entry = QLineEdit()
            entry.setObjectName('CombustionGeometryInput')
            entry.setProperty('scope', scope)
            entry.setFixedWidth(theme.scale(72))
            entry.setAlignment(Qt.AlignmentFlag.AlignRight)
            entry.setPlaceholderText('—')
            entry.setToolTip(
                'Circular diameter in mm, or actual cross-sectional area in '
                'mm². This value is used only for the bulk-velocity estimate.')
            entry.editingFinished.connect(
                lambda scope=scope, entry=entry:
                self._on_combustion_geometry_value(scope, entry.text()))
            self._combustion_geometry_entries.setdefault(scope, []).append(entry)
            units = label('mm', color=theme.TEXT_MUTED, size=8)
            units.setFixedWidth(theme.scale(30))
            self._combustion_geometry_units.setdefault(scope, []).append(units)
            layout.addWidget(row(label(caption, color=theme.TEXT_MUTED, size=8),
                                 geometry_mode, None, entry, units))
            if scope == SCOPE_STAGE2:
                count = QSpinBox()
                count.setObjectName('CombustionInletCountInput')
                count.setRange(1, MAX_INLET_COUNT)
                count.setFixedWidth(theme.scale(72))
                count.setAlignment(Qt.AlignmentFlag.AlignRight)
                count.setToolTip(
                    'Number of identical Stage 2 inlets. Bulk velocity uses '
                    'the entered per-inlet area multiplied across this many '
                    'identical inlets.')
                count.valueChanged.connect(
                    lambda value, scope=scope:
                    self.session.set_combustion_inlets(scope, value))
                self._combustion_inlet_spins.setdefault(scope, []).append(count)
                layout.addWidget(row(
                    label('Number of Stage 2 inlets', color=theme.TEXT_MUTED, size=8),
                    None, count))
            area = label('AREA  — mm²', color=theme.TEXT_MUTED, size=7, monospace=True)
            area.setAlignment(Qt.AlignmentFlag.AlignRight)
            self._combustion_area_labels.setdefault(scope, []).append(area)
            layout.addWidget(area)

        layout.addWidget(divider())
        live = QCheckBox('Compute live')
        live.setToolTip(
            'Uncheck to stop recomputing and redrawing this card.\n'
            'Acquisition, logging, ramps and the sequence are unaffected.')
        live.toggled.connect(self._on_combustion_live)
        self._combustion_live_boxes.append(live)

        combo = QComboBox()
        for caption, passes in COMBUSTION_RATES:
            combo.addItem(caption, passes)
        combo.setFixedWidth(theme.scale(118))
        combo.setToolTip('How often the card refreshes, in acquisition passes.')
        combo.currentIndexChanged.connect(
            lambda _index, combo=combo:
            self.session.set_combustion_interval(combo.currentData()))
        self._combustion_rate_combos.append(combo)
        layout.addWidget(row(live, None, combo))

        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        button.setMenu(menu)
        card.add_header_widget(button)
        self._combustion_menus.append(menu)

    # -- combustion: operator input ---------------------------------------- #
    def _on_combustion_geometry(self, scope, mode):
        self.session.set_combustion_geometry(scope, mode)
        self._apply_combustion_prefs()

    def _on_combustion_geometry_value(self, scope, text):
        """Clean a diameter/area entry, then redraw every copy of it."""
        value = text.strip() or None
        if self.session.combustion_geometry(scope) == GEOMETRY_AREA:
            self.session.set_combustion_area(scope, value)
        else:
            self.session.set_combustion_diameter(scope, value)
        # Unconditionally, not only when the session announces a change: a
        # figure that cleaned to the one already in force still has to replace
        # whatever was typed, or the box keeps showing a number nothing uses.
        self._apply_combustion_prefs()

    def _on_combustion_live(self, running):
        self.session.set_combustion_live(running)
        self._apply_combustion_prefs()

    def _apply_combustion_prefs(self, *_args):
        """Draw the stored settings onto both cards, then catch the tiles up."""
        for scope, entries in self._combustion_geometry_entries.items():
            mode = self.session.combustion_geometry(scope)
            value = (self.session.combustion_area(scope)
                     if mode == GEOMETRY_AREA
                     else self.session.combustion_diameter(scope))
            text = '' if value is None else f'{value:g}'
            for entry in entries:
                if entry.text() != text:
                    entry.setText(text)
        for scope, combos in self._combustion_geometry_combos.items():
            mode = self.session.combustion_geometry(scope)
            for combo in combos:
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(mode))
                combo.blockSignals(False)
        for scope, units in self._combustion_geometry_units.items():
            unit_text = ('mm²' if self.session.combustion_geometry(scope)
                         == GEOMETRY_AREA else 'mm')
            for unit in units:
                unit.setText(unit_text)
        for scope, spins in self._combustion_inlet_spins.items():
            count = self.session.combustion_inlets(scope)
            for spin in spins:
                spin.blockSignals(True)
                spin.setValue(count)
                spin.blockSignals(False)
        for scope, labels in self._combustion_area_labels.items():
            area = self.session.combustion_area(scope)
            if area is None:
                text = 'AREA  — mm²'
            elif scope == SCOPE_STAGE2:
                count = self.session.combustion_inlets(scope)
                text = (f'AREA  {area:.4g} mm² × {count} = '
                        f'{area * count:.4g} mm² TOTAL')
            else:
                text = f'AREA  {area:.4g} mm²'
            for area_label in labels:
                area_label.setText(text)
        live = self.session.combustion_live
        for box in self._combustion_live_boxes:
            # Blocked, because these are being set *from* the stored state:
            # letting them report back would write the setting to itself and,
            # on a failed save, log the same line every time the card is drawn.
            box.blockSignals(True)
            box.setChecked(live)
            box.blockSignals(False)
        interval = self.session.combustion_interval
        for combo in self._combustion_rate_combos:
            index = combo.findData(interval)
            if index < 0:
                # A hand-edited settings file can hold a figure the menu does
                # not offer.  Show it rather than quietly rounding it to one
                # that is on the list.
                combo.addItem(f'every {interval} passes', interval)
                index = combo.count() - 1
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.setEnabled(live)
            combo.blockSignals(False)
        self._refresh_combustion(self.session.displayed_samples(), force=True)

    # -- combustion: live numbers ------------------------------------------ #
    def _refresh_combustion(self, samples, force=False, flows=None):
        """Recompute whichever card is showing -- or decline to.

        Declining is the point of the switch above: the arithmetic is a few
        dozen floating-point operations, but redrawing a dozen tiles at the
        acquisition rate on a machine already drawing the graph is not free.
        A forced refresh is one the operator asked for by other means -- a
        mode change, a new bore, unpausing -- and those are never skipped.
        """
        if not self.session.combustion_live:
            if not self._combustion_paused:
                self._combustion_paused = True
                self._show_combustion_paused()
            return
        self._combustion_tick += 1
        if self._combustion_paused:
            # Coming back from paused with stale figures on screen; whatever
            # the interval says, this pass is drawn.
            force = True
            self._combustion_paused = False
        interval = self.session.combustion_interval
        if not force and interval > 1 and self._combustion_tick % interval:
            return
        if self._line_not_answering(samples):
            self._show_combustion_paused('no estimate — not every controller '
                                         'is answering')
        elif self.session.is_staged:
            self._refresh_combustion_staged(samples, flows)
        else:
            self._refresh_combustion_standard(samples)

    def _line_not_answering(self, samples):
        """Whether a gas the estimate counts has no current reading.

        Working on without it would give a phi and a power for a mixture the
        rig is not burning, with nothing on the tile to say so.
        """
        return any((samples.get(unit) or {}).get('flow') is None
                   for key, unit in self.session.assignments.items() if unit)

    def _show_combustion_paused(
            self, reason='estimate paused — tick “Compute live” to resume'):
        """Blank the derived numbers rather than leave a frozen one on screen.

        A stale number on a live card is worse than no number: it reads as the
        rig's current state and is not.
        """
        for store in (self._combustion, self._combustion_std):
            for key, widget in store.items():
                if key.startswith('summary'):
                    widget.setText(reason)
                else:
                    widget.set_value('--')

    def _refresh_combustion_staged(self, samples, flows=None):
        if flows is None:
            flows = {key: self.session.flow_for_role(key, samples)
                     for key, _role_label in roles.ROLES}
        pilot = sum(
            max(0.0, flows.get(key, 0.0))
            for key in ('nh3_pilot', 'h2_pilot', 'ch4_pilot'))
        stage1_fuel = pilot + sum(
            max(0.0, flows.get(key, 0.0))
            for key in ('nh3_rich', 'h2_rich', 'ch4_stage1'))
        pilot_split = None if stage1_fuel <= 0.0 else pilot / stage1_fuel * 100.0
        self._combustion['pilot_split'].set_value(
            '--' if pilot_split is None else f'{pilot_split:.1f}')

        stage1 = self.session.combustion_estimate(SCOPE_STAGE1, samples)
        stage2 = self.session.combustion_estimate(SCOPE_STAGE2, samples)
        for key, value in (('phi1', stage1.phi), ('phi2', stage2.phi)):
            self._combustion[key].set_value(_fmt(value))
        self._combustion['power1'].set_value(_fmt(stage1.power_kw))
        self._combustion['power2'].set_value(_fmt(stage2.power_kw))
        self._combustion['vel1'].set_value(_fmt(stage1.velocity))
        self._combustion['vel2'].set_value(_fmt(stage2.velocity))

    def _refresh_combustion_standard(self, samples):
        estimate = self.session.combustion_estimate(SCOPE_ALL, samples)
        self._combustion_std['phi'].set_value(_fmt(estimate.phi))
        self._combustion_std['power'].set_value(_fmt(estimate.power_kw))
        self._combustion_std['vel'].set_value(_fmt(estimate.velocity))

    # -- live cards ------------------------------------------------------- #
    def _sync_cards_view_buttons(self):
        """Make the two header buttons read as one exclusive view switch."""
        for view, button in self._cards_view_buttons.items():
            active = view == self._cards_view
            button.setChecked(active)
            set_variant(button, 'chosen' if active else 'quiet')

    def _set_cards_view(self, view):
        """Switch between full-width rows and compact two-column cards."""
        if view not in ('list', 'grid'):
            return
        if view == self._cards_view:
            self._sync_cards_view_buttons()
            return
        self._cards_view = view
        self.session.controller_cards_view = view
        self._sync_cards_view_buttons()
        self._rebuild_cards()

    def _rebuild_cards(self, *_args):
        """Rebuild the controller cards from the current assignment.

        Rebuilt rather than patched because a reassignment can change which
        controllers exist, what they are called and which stage they belong
        to all at once, and a card left over from the previous assignment
        would keep accepting setpoints for a role it no longer fills.
        """
        # Carried across the rebuild: an SP box holds a number the operator
        # typed and has not sent yet, and losing it because they switched
        # mode or moved somebody else's zone would cost them the reading of
        # the number, which is the part that takes care.
        pending = {unit: (card.entry.text(), card._touched)
                   for unit, card in self._cards.items()}
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._cards = {}
        self._card_keys = {}
        self._stage_headers = {}
        self._card_groups = []

        metas = self.session.track_metas()
        self._empty_note.setVisible(not metas)
        self._cards_holder.setVisible(bool(metas))
        if not metas:
            self._announce_unsent()
            self.cards_changed.emit()
            return

        by_key = {meta.key: meta for meta in metas}
        if self.session.is_staged:
            groups = [(title, [by_key[key] for key in keys if key in by_key])
                      for title, keys in roles.STAGES]
            others = [meta for meta in metas
                      if meta.key not in roles.ROLE_LABELS]
            if others:
                groups.append(('Other Controllers', others))
        else:
            # Standard mode has no stages to group by, so the cards go in one
            # list in rig order.  Inventing a grouping here would be claiming
            # a structure the operator has explicitly said is not there.
            groups = [('Controllers', metas)]

        grid_view = self._cards_view == 'grid'
        layout_row = 0
        for title, group in groups:
            if not group:
                continue
            self._card_groups.append((title, [meta.unit for meta in group]))
            header = StageHeader(title)
            self._cards_layout.addWidget(header, layout_row, 0, 1, 2)
            layout_row += 1
            self._stage_headers[title] = header
            if grid_view:
                for index, meta in enumerate(group):
                    card = self._add_card(meta, compact=True)
                    self._cards_layout.addWidget(
                        card, layout_row + index // 2, index % 2)
                layout_row += (len(group) + 1) // 2
            else:
                for meta in group:
                    card = self._add_card(meta)
                    self._cards_layout.addWidget(card, layout_row, 0, 1, 2)
                    layout_row += 1
        for unit, (text, touched) in pending.items():
            card = self._cards.get(unit)
            if card is not None:
                card.entry.setText(text)
                # A value that had already been sent is not unsent again just
                # because the card showing it was rebuilt.
                card._touched = touched
                card._paint_unsent()
        self._refresh_readings(force=True)
        self._announce_unsent()
        # New cards are full rows, and are measured once they are laid out.
        self._cards_full_width = None
        QTimer.singleShot(0, self._fit_cards)
        self.cards_changed.emit()

    def card_groups(self):
        """The cards as the page groups them: ``[(title, [(unit, card)])]``.

        One group per burner stage in staged mode and a single group
        otherwise, in the order the page draws them.
        """
        return [(title, [(unit, self._cards[unit]) for unit in units
                         if unit in self._cards])
                for title, units in getattr(self, '_card_groups', [])]

    def _add_card(self, meta, *, compact=False):
        color = theme.GAS_COLORS.get(meta.gas, theme.TEXT)
        _gas, zone = self.session.selection.get(meta.unit, ('', ''))
        scale = self._scale_for(meta)
        # Unit and zone, not the role label: the gas is already the card's
        # title and the stage is already the group header, whereas the zone is
        # the one thing on this card the operator can now change at runtime.
        caption = f'Unit {meta.unit}'
        if zone:
            caption += f'  ·  {zone}'
        card = UnitCard(meta.unit, meta.gas or '?', color, scale,
                        caption=caption,
                        declared_scale=self.session.full_scale_for(meta.unit),
                        declared_ramp=self.session.ramp_rate_for(meta.unit),
                        declared_ramp_off=self.session.ramp_disabled_for(
                            meta.unit),
                        declared_max_flow=self.session.max_flow_for(meta.unit),
                        compact=compact)
        card.setToolTip(f'{meta.label} — unit {meta.unit}')
        card.setpoint_requested.connect(self._on_setpoint)
        card.unsent_changed.connect(self._announce_unsent)
        card.full_scale_requested.connect(self._on_full_scale)
        card.ramp_rate_requested.connect(self._on_ramp_rate)
        card.max_flow_requested.connect(self._on_max_flow)
        card.ramp_off_requested.connect(self._on_ramp_off)
        self._cards[meta.unit] = card
        self._card_keys[meta.unit] = meta.key
        return card

    def _scale_for(self, meta):
        """A bar scale from what this rig is being asked for.

        The controllers do not report their full scale over the wire, so there
        is no honest figure to read; the largest thing this role has been asked
        for is the closest thing to one, rounded up by
        :func:`~flow_controller.domain.graphing.auto_bar_span` so that the peak
        itself is not the end of the track.  ``FlowBar`` floors the span by the
        live reading as well, so a reading past the span draws a full bar rather
        than one running off the end of the card.
        """
        candidates = [self._peaks.get(meta.unit, 0.0),
                      self.session.target_flows.get(meta.key, 0.0)]
        sample = self.session.live_samples().get(meta.unit) or {}
        for field in ('sp', 'flow'):
            try:
                candidates.append(float(sample.get(field) or 0.0))
            except (TypeError, ValueError):
                pass
        peak = max(candidates)
        self._peaks[meta.unit] = peak
        span = auto_bar_span(peak)
        self._scales[meta.unit] = span
        return span

    def _on_setpoint(self, unit, value):
        key = self._card_keys.get(unit)
        if key is None:
            return
        self.session.set_role_setpoint(
            key, value, **getattr(self, '_batch_ramp', {}))

    def _on_full_scale(self, unit, value):
        """The operator declared this meter's full scale, or asked for auto."""
        self.session.set_full_scale(unit, value)
        card = self._cards.get(unit)
        if card is not None:
            # The session cleans the figure -- a typo past the ceiling comes
            # back clamped -- so the box shows what is actually in force.
            card.set_declared_scale(self.session.full_scale_for(unit))
        self._refresh_readings(force=True)

    def _on_ramp_rate(self, unit, value):
        """The operator declared how fast this line may move, or asked for none."""
        self.session.set_ramp_rate(unit, value)
        card = self._cards.get(unit)
        if card is not None:
            card.set_declared_ramp(self.session.ramp_rate_for(unit))

    def _on_max_flow(self, unit, value):
        """The operator declared this unit's command ceiling, or cleared it."""
        self.session.set_max_flow(unit, value)
        card = self._cards.get(unit)
        if card is not None:
            card.set_declared_max_flow(self.session.max_flow_for(unit))

    def _on_ramp_off(self, unit, off):
        """The operator turned this controller's ramping off, or back on.

        The stored rate is left alone: turning ramping back on should bring
        back the figure that was typed, not leave the operator to remember it.
        """
        self.session.set_ramp_disabled(unit, off)
        card = self._cards.get(unit)
        if card is not None:
            card.set_ramp_disabled(self.session.ramp_disabled_for(unit))

    # ------------------------------------------------------------------ #
    #  Live updates                                                       #
    # ------------------------------------------------------------------ #
    def _on_samples(self, _generation):
        # A tab nobody is looking at still receives every sample.  Repainting
        # it ten times a second to show numbers to an empty screen is the
        # kind of cost that makes a monitoring app feel heavy, and the show
        # event catches the display up the moment it matters again.
        if self.isVisible():
            self._refresh_readings()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_readings(force=True)
        self._fit_cards()

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.Resize
                and watched is self._cards_scroll.viewport()):
            self._fit_cards()
        return super().eventFilter(watched, event)

    def _fit_cards(self):
        """Narrow the controller rows where a full one will not fit.

        A full row is wider than the column on a laptop-sized screen once the
        sidebar has its share.  Each row then draws temperature under
        pressure, which saves a column and keeps the setpoint field in view;
        only a column narrower than that scrolls sideways.
        """
        cards = [card for card in self._cards.values() if card.can_stack()]
        if not cards:
            return
        stacked = cards[0].is_stacked()
        needed = self._cards_scroll.widget().minimumSizeHint().width()
        if stacked:
            # Measured as full rows whenever they are full rows; while they
            # are narrowed, the full width is this much more.
            needed = self._cards_full_width or (
                needed + cards[0].stacking_saves())
        else:
            self._cards_full_width = needed
        narrow = self._cards_scroll.viewport().width() < needed
        if narrow != stacked:
            for card in cards:
                card.set_stacked(narrow)

    def bar_span(self, unit, flow, setpoint):
        """The span this controller's flow is drawn against, kept up to date.

        The bar spans a round figure above the largest thing this line has
        been asked for, stored target included.  Spanning the peak exactly is
        what made every meter read full: the first reading of a fresh session
        is its own peak, so the bar was pegged before the rig had done
        anything.  The sidebar's row asks too, because it is drawn while this
        page is not and must not shade against a span that stopped growing
        when the page was left.
        """
        card = self._cards.get(unit)
        if card is None:
            return 1.0
        key = self._card_keys[unit]
        peak = max(self._peaks.get(unit, 0.0), float(setpoint or 0.0),
                   float(flow or 0.0),
                   float(self.session.target_flows.get(key, 0.0)))
        if peak > self._peaks.get(unit, 0.0):
            self._peaks[unit] = peak
            span = auto_bar_span(peak)
            if span != self._scales.get(unit):
                self._scales[unit] = span
                card.set_scale(span)
        return card.bar_scale()

    def _refresh_readings(self, force=False):
        samples = self.session.displayed_samples()
        flows = {}
        silent = set()
        for unit, card in self._cards.items():
            sample = samples.get(unit) or {}
            flow = sample.get('flow')
            setpoint = sample.get('sp')
            live = flow is not None
            key = self._card_keys[unit]
            # The raw reading goes to the card, so a line that did not answer
            # says so instead of drawing the zero a closed controller reports.
            # The totals below are dashed for the same reason.
            flows[key] = float(flow or 0.0)
            if not live:
                silent.add(key)
            self.bar_span(unit, flow, setpoint)
            card.update_readings(flow, setpoint, sample.get('press'),
                                 sample.get('temp'), live=live)

        self._refresh_combustion(samples, force=force, flows=flows)
        if not self.session.is_staged:
            return
        for title, keys in roles.STAGES:
            header = self._stage_headers.get(title)
            if header is None:
                continue
            fuel = sum(flows.get(key, 0.0) for key in keys
                       if key in roles.FUEL_KEYS)
            air = sum(flows.get(key, 0.0) for key in keys
                      if key in roles.AIR_KEYS)
            fuel_silent = silent.intersection(keys) & set(roles.FUEL_KEYS)
            air_silent = silent.intersection(keys) & set(roles.AIR_KEYS)
            summary = 'fuel     --' if fuel_silent else f'fuel {fuel:6.2f}'
            if air_silent:
                summary += '    air      --'
            elif air:
                summary += f'    air {air:7.2f}'
            header.set_summary(f'{summary}  SLPM')

    # ------------------------------------------------------------------ #
    #  Session state                                                      #
    # ------------------------------------------------------------------ #
    def _on_mode(self, mode):
        staged = mode == MODE_STAGED
        for value, button in self._mode_buttons.items():
            button.setChecked(value == mode)
            set_variant(button, 'chosen' if value == mode else None)
        self._autocalc_card.setVisible(staged)
        self._combustion_card.setVisible(staged)
        self._combustion_std_card.setVisible(not staged)
        # The card being uncovered has whatever the other mode last left on
        # it, and the interval must not make it wait to be corrected.
        self._combustion_paused = False
        # Auto-calculate remains the staged setup step. Sequences are a named
        # workspace rather than the next numbered instruction, so its title
        # deliberately has no badge in either operating mode.
        self._autocalc_card.set_index(1 if staged else None)
        self._rebuild_cards()

    def _on_connection(self, connected):
        self.monitor_btn.setEnabled(connected)
        if not connected:
            self.monitor_btn.setText('Start Monitoring')
        self._rebuild_cards()

    def _on_monitoring(self, monitoring):
        self.monitor_btn.setText('Stop Monitoring' if monitoring
                                 else 'Start Monitoring')
        set_variant(self.monitor_btn, 'danger' if monitoring else 'accent')
        # No more passes are coming, so nothing else would take the last
        # readings off the screen.
        self._refresh_readings(force=True)

    def _on_logging(self, active, path):
        self._logging_active = bool(active)
        self.logging_btn.setText('Stop Logging' if active else 'Start Logging')
        set_variant(self.logging_btn, 'danger' if active else 'accent')
        self.log_state.setText('RECORDING' if active else 'OFF')
        set_text_color(self.log_state, theme.OK if active else theme.TEXT_DIM)
        if path:
            self.log_path.setText(str(path))
        self.log_path.setEnabled(not active)

    def _on_udp(self, active, message):
        self._udp_listening = bool(active)
        if active:
            self.udp_host.setText(str(self.session._udp.host))
            self.udp_port.setText(str(self.session._udp.port))
        self.udp_btn.setText('Stop Listener' if active else 'Start Listener')
        self.udp_state.setText(message)
        set_text_color(self.udp_state, theme.OK if active else theme.TEXT_DIM)
