"""The window's small animations, and the one switch that turns them all off.

Every animation here moves or fades one small thing: the highlight behind the
current tab, a menu or dialog arriving, a button changing its look, a set-point
field that has just been sent, a busy mark.  None of them repaints a page, so
none competes with the readings for the 16.7 ms a frame allows.  Nothing here
is used on **Zero fuel** or **Zero all**, which act and show at once.

``enabled`` is the switch.  It follows the Windows setting "Animation effects"
(Settings > Accessibility > Visual effects); with it off, every helper here
does its work at once and draws the finished state.
"""
from __future__ import annotations

import ctypes
import math
import sys
from functools import partial

from PySide6.QtCore import (
    QEasingCurve, QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRectF,
    QTimer, QVariantAnimation, Qt,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect, QMenu, QPushButton, QTabBar, QWidget,
)

from . import qt_theme as theme

#: Milliseconds.  Short, because each of these follows something the operator
#: just did and must not make them wait for it.
SWAP_MS = 150           # a control changing look; a menu or dialog arriving
LEAVE_MS = 110          # something going away: quicker than it came
SLIDE_MS = 200          # the tab highlight crossing to the tab just chosen
SENT_HOLD_MS = 250      # the sent mark at full strength
SENT_FADE_MS = 650      # and fading out
TICK_MS = 200           # the tick being drawn
SPIN_TURN_MS = 900      # one turn of the busy mark
SPIN_STEP_MS = 33       # between its frames: 30 a second is enough for a ring
SPIN_BREATH_MS = 1400   # the ring's arc growing and shrinking once

#: Pixels something travels as it arrives or leaves, before scaling.
RISE = 6

SPI_GETCLIENTAREAANIMATION = 0x1042


def enabled():
    """Whether animations run: the Windows "Animation effects" setting.

    Asked each time something is about to move, so a change in Settings takes
    effect without a restart.  Anything other than a clear "off" is "on".
    """
    if not sys.platform.startswith('win'):
        return True
    try:
        answer = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(answer), 0):
            return bool(answer.value)
    except Exception:       # no answer is not a reason to stop moving
        pass
    return True


# ---------------------------------------------------------------------- #
#  How things move                                                        #
# ---------------------------------------------------------------------- #
def _bezier(x1, y1, x2, y2):
    """The curve a web page would call ``cubic-bezier(x1, y1, x2, y2)``."""
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2),
                                QPointF(1.0, 1.0))
    return curve


def _overshoot(amount):
    curve = QEasingCurve(QEasingCurve.Type.OutBack)
    curve.setOvershoot(amount)
    return curve


#: Something answering the operator: most of the way there in the first
#: quarter of its time, then a long settle.  For a panel or a card, which
#: has far to go and must not feel as if it is being waited for.
EMPHASIS = _bezier(0.16, 1.0, 0.3, 1.0)
#: Something going away: it gathers speed and is gone.
LEAVE = QEasingCurve(QEasingCurve.Type.InCubic)
#: A mark landing: a little past its size and back.
POP = _overshoot(2.0)
#: The two edges of the tab highlight.  The one in front gets there first,
#: so the block stretches toward the tab it is going to and closes up on it.
_LEAD = QEasingCurve(QEasingCurve.Type.OutQuart)
_TRAIL = QEasingCurve(QEasingCurve.Type.OutQuad)


class Rise(QGraphicsOpacityEffect):
    """Draws a widget faded and a few pixels low: arriving, or leaving.

    ``set_share`` takes how much of the widget is there, 0 to 1.  At 1 it is
    drawn whole and in its place.  The widget's own geometry never changes,
    so the layout it sits in is not disturbed.
    """

    def __init__(self, parent=None, distance=None):
        super().__init__(parent)
        self._distance = float(theme.scale(RISE) if distance is None
                               else distance)
        self._low = 0.0

    def set_share(self, share):
        share = min(1.0, max(0.0, float(share)))
        self._low = (1.0 - share) * self._distance
        self.setOpacity(share)
        self.update()

    def offset(self):
        """Pixels below its place the widget is drawn now."""
        return self._low

    def boundingRectFor(self, rect):
        reach = math.ceil(self._distance)
        return rect.adjusted(0, -reach, 0, reach)

    def draw(self, painter):
        picture = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates)
        if picture.isNull():
            return
        painter.setOpacity(self.opacity())
        painter.drawPixmap(
            self.boundingRect().topLeft() + QPointF(0.0, self._low), picture)


# ---------------------------------------------------------------------- #
#  A menu or dialog arriving                                              #
# ---------------------------------------------------------------------- #
def _arrive(window):
    """Fade a window in from clear, starting now."""
    if not enabled():
        window.setWindowOpacity(1.0)
        return
    fade = window.findChild(QVariantAnimation, 'ArriveFade',
                            Qt.FindChildOption.FindDirectChildrenOnly)
    if fade is None:
        fade = QVariantAnimation(window)
        fade.setObjectName('ArriveFade')
        fade.setDuration(SWAP_MS)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade.valueChanged.connect(
            lambda value, w=window: w.setWindowOpacity(float(value)))
        fade.finished.connect(lambda w=window: w.setWindowOpacity(1.0))
    fade.stop()
    window.setWindowOpacity(0.0)
    fade.start()


class _Arrivals(QObject):
    """Starts the fade when a dialog it watches is about to be shown."""

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Show and not event.spontaneous():
            _arrive(watched)
        return False


_ARRIVALS = None


def fade_in(window):
    """Have a menu or dialog fade in each time it opens.  Returns it.

    Called once, where the window is built.  The fade starts before the
    window is put on screen, so it is never seen at full strength first.
    """
    global _ARRIVALS
    if isinstance(window, QMenu):
        window.aboutToShow.connect(partial(_arrive, window))
    else:
        if _ARRIVALS is None:
            _ARRIVALS = _Arrivals()
        window.installEventFilter(_ARRIVALS)
    return window


# ---------------------------------------------------------------------- #
#  The tab highlight                                                      #
# ---------------------------------------------------------------------- #
class SlidingTabBar(QTabBar):
    """A tab bar whose highlight slides to the tab that was chosen.

    The sheet draws the tabs and leaves the current one without a block; the
    block is painted here, under them, at wherever it has got to.  Its front
    edge travels ahead of its back edge, so it stretches a little on the way
    and closes up as it lands.  Choosing another tab while it is on its way
    sends it on from where it is.
    """

    #: The ink alpha of the block, the same wash the sheet gives the current
    #: tab of every other tab bar.
    PILL_ALPHA = 26

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pill = None           # where the block is, while it is moving
        self._shown = None          # where it was last painted
        self._from = self._to = QRectF()
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(SLIDE_MS)
        self._slide.setStartValue(0.0)
        self._slide.setEndValue(1.0)
        # Even time: each edge of the block has its own curve, in ``_slid``.
        self._slide.setEasingCurve(QEasingCurve.Type.Linear)
        self._slide.valueChanged.connect(self._slid)
        self._slide.finished.connect(self._arrived)
        self.currentChanged.connect(self._retarget)

    def highlight_rect(self):
        """Where the block is drawn now, as a ``QRectF``; empty with no tab."""
        return QRectF(self._pill) if self._pill is not None else self._target()

    def is_sliding(self):
        return self._pill is not None

    def _target(self):
        index = self.currentIndex()
        if index < 0:
            return QRectF()
        # The sheet gives each tab a two-pixel margin either side.
        return QRectF(self.tabRect(index)).adjusted(2, 0, -2, 0)

    def _retarget(self, _index):
        start, end = self._shown, self._target()
        self._slide.stop()
        self._pill = None
        if (start is not None and not start.isEmpty() and not end.isEmpty()
                and start != end and self.isVisible() and enabled()):
            self._pill = QRectF(start)
            self._from, self._to = QRectF(start), QRectF(end)
            self._slide.start()
        self.update()

    def _slid(self, value):
        if self._pill is None:
            return
        start, end = self._from, self._to
        lead = _LEAD.valueForProgress(float(value))
        trail = _TRAIL.valueForProgress(float(value))
        rightward = end.center().x() >= start.center().x()
        left = start.left() + (end.left() - start.left()) * (
            trail if rightward else lead)
        right = start.right() + (end.right() - start.right()) * (
            lead if rightward else trail)
        top = start.top() + (end.top() - start.top()) * lead
        bottom = start.bottom() + (end.bottom() - start.bottom()) * lead
        self._pill = QRectF(left, top, right - left, bottom - top)
        self.update()

    def _arrived(self):
        self._pill = None
        self.update()

    def paintEvent(self, event):
        rect = self.highlight_rect()
        self._shown = QRectF(rect)
        if not rect.isEmpty():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(*theme.veil(self.PILL_ALPHA)))
            radius = theme.RADIUS_CONTROL - 1
            painter.drawRoundedRect(rect, radius, radius)
            painter.end()
        super().paintEvent(event)


# ---------------------------------------------------------------------- #
#  A button changing its look                                             #
# ---------------------------------------------------------------------- #
class FadeButton(QPushButton):
    """A button that cross-fades from one look to the next.

    The sheet draws a button in one look or another and nothing between, so
    ``restyle`` takes a picture of the button before and after the change and
    the button paints the two over each other until the new one is all there.
    The change itself is made at once; only the drawing takes time.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._before = self._after = None
        self._taking = False
        self._share = 1.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(SWAP_MS)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._fade.valueChanged.connect(self._faded)
        self._fade.finished.connect(self._settled)

    def restyle(self, change):
        """Run ``change``, which gives the button its new look, and fade to it."""
        self._fade.stop()
        self._before = self._after = None
        if not (enabled() and self.isVisible() and self.width() > 0):
            change()
            self.update()
            return
        before = self._picture()
        change()
        self._before, self._after = before, self._picture()
        self._share = 0.0
        self._fade.start()

    def is_fading(self):
        return self._before is not None

    def _picture(self):
        ratio = self.devicePixelRatioF()
        picture = QPixmap(self.size() * ratio)
        picture.setDevicePixelRatio(ratio)
        picture.fill(Qt.GlobalColor.transparent)
        self._taking = True
        try:
            # The button alone: not what is behind it, and not the label
            # that sits on it, which draws itself.
            self.render(picture, QPoint(), QRegion(), QWidget.RenderFlag(0))
        finally:
            self._taking = False
        return picture

    def _faded(self, value):
        self._share = float(value)
        self.update()

    def _settled(self):
        self._before = self._after = None
        self.update()

    def resizeEvent(self, event):
        # The pictures are of the old size; the new look is already in force.
        if self._before is not None:
            self._fade.stop()
            self._settled()
        super().resizeEvent(event)

    def paintEvent(self, event):
        if self._before is None or self._taking:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setOpacity(1.0 - self._share)
        painter.drawPixmap(0, 0, self._before)
        painter.setOpacity(self._share)
        painter.drawPixmap(0, 0, self._after)


# ---------------------------------------------------------------------- #
#  A field that has just been sent                                        #
# ---------------------------------------------------------------------- #
class _Flash(QWidget):
    """An edge and a faint fill over a widget, held and then faded out."""

    def __init__(self, target):
        super().__init__(target)
        self.setObjectName('SentFlash')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._colour = QColor(theme.ACCENT_LINE)
        self._radius = theme.RADIUS_INPUT
        self._level = 0.0
        total = SENT_HOLD_MS + SENT_FADE_MS
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(total)
        self._fade.setStartValue(1.0)
        self._fade.setKeyValueAt(SENT_HOLD_MS / total, 1.0)
        self._fade.setEndValue(0.0)
        self._fade.valueChanged.connect(self._faded)
        self._fade.finished.connect(self.hide)

    def play(self, colour, radius):
        self._colour, self._radius = QColor(colour), radius
        self.setGeometry(self.parentWidget().rect())
        self._level = 1.0
        self.raise_()
        self.show()
        self._fade.stop()
        self._fade.start()

    def level(self):
        return self._level

    def _faded(self, value):
        self._level = float(value)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge, fill = QColor(self._colour), QColor(self._colour)
        edge.setAlphaF(self._level)
        fill.setAlphaF(0.22 * self._level)
        painter.setPen(QPen(edge, 1.0))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                                self._radius, self._radius)


def flash(widget, colour=None, radius=None):
    """Mark ``widget`` as just acted on: an accent edge that fades away.

    Returns the mark, or ``None`` when nothing was shown: the widget is not
    on screen, or animations are off, in which case there is nothing to fade.
    """
    if not (enabled() and widget.isVisible()):
        return None
    mark = widget.findChild(_Flash, 'SentFlash',
                            Qt.FindChildOption.FindDirectChildrenOnly)
    if mark is None:
        mark = _Flash(widget)
    mark.play(colour or theme.ACCENT_LINE,
              theme.RADIUS_INPUT if radius is None else radius)
    return mark


# ---------------------------------------------------------------------- #
#  Busy, then done                                                        #
# ---------------------------------------------------------------------- #
class BusyMark(QWidget):
    """A ring that turns while something is under way and ends as a tick.

    Hidden until ``start``.  ``succeed`` draws the tick and ``fail`` a cross;
    ``stop`` takes the mark away without either.  The ring turns only while it
    is on screen.
    """

    IDLE, BUSY, DONE, FAILED = 'idle', 'busy', 'done', 'failed'

    #: The strokes of each ending, as fractions of the mark's side.
    STROKES = {
        DONE: (((0.20, 0.54), (0.42, 0.76), (0.82, 0.28)),),
        FAILED: (((0.27, 0.27), (0.73, 0.73)), ((0.73, 0.27), (0.27, 0.73))),
    }

    def __init__(self, size=14, parent=None):
        super().__init__(parent)
        self.setFixedSize(theme.scale(size), theme.scale(size))
        self._state = self.IDLE
        self._drawn = 1.0           # how much of the tick is drawn
        self._clock = QElapsedTimer()
        self._turn = QTimer(self)
        self._turn.setInterval(SPIN_STEP_MS)
        self._turn.timeout.connect(self.update)
        self._tick = QVariantAnimation(self)
        self._tick.setDuration(TICK_MS)
        self._tick.setStartValue(0.0)
        self._tick.setEndValue(1.0)
        self._tick.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._tick.valueChanged.connect(self._ticked)
        self._leave = QTimer(self)
        self._leave.setSingleShot(True)
        self._leave.timeout.connect(self.stop)
        self.hide()

    def state(self):
        return self._state

    def start(self):
        self._leave.stop()
        self._tick.stop()
        self._state = self.BUSY
        self._clock.start()
        self.show()
        self._sync_turning()
        self.update()

    def succeed(self, hold_ms=None):
        """Draw the tick.  With ``hold_ms`` the mark leaves after that long."""
        self._end(self.DONE, hold_ms)

    def fail(self, hold_ms=None):
        """Draw a cross: what was under way did not finish."""
        self._end(self.FAILED, hold_ms)

    def _end(self, state, hold_ms):
        self._turn.stop()
        self._tick.stop()
        self._state = state
        self.show()
        if enabled() and self.isVisible():
            self._drawn = 0.0
            self._tick.start()
        else:
            self._drawn = 1.0
        if hold_ms:
            self._leave.start(int(hold_ms))
        else:
            self._leave.stop()
        self.update()

    def stop(self):
        self._turn.stop()
        self._tick.stop()
        self._leave.stop()
        self._state = self.IDLE
        self.hide()

    def _ticked(self, value):
        self._drawn = float(value)
        self.update()

    def _sync_turning(self):
        turning = (self._state == self.BUSY and self.isVisible() and enabled())
        if turning != self._turn.isActive():
            self._turn.start() if turning else self._turn.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_turning()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._turn.stop()

    def paintEvent(self, _event):
        if self._state == self.IDLE:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height())
        stroke = max(1.5, side / 9.0)
        box = QRectF(0, 0, side, side).adjusted(stroke, stroke, -stroke, -stroke)
        if self._state == self.BUSY:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(*theme.veil(44)), stroke))
            painter.drawEllipse(box)
            pen = QPen(QColor(theme.ACCENT_LINE), stroke)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            angle, span = 0.0, 100.0
            if self._turn.isActive():
                elapsed = self._clock.elapsed()
                angle = -360.0 * (elapsed % SPIN_TURN_MS) / SPIN_TURN_MS
                # The arc grows and shrinks as it turns, which reads as work
                # being done where a fixed arc reads as a clock.
                span += 60.0 * math.sin(
                    2.0 * math.pi * elapsed / SPIN_BREATH_MS)
            painter.drawArc(box, int((90 + angle) * 16), int(-span * 16))
            return
        # The tick lands a little past its size and settles back; the cross
        # shakes from side to side and comes to rest.  Both end exactly in
        # place, which is also where they are drawn when nothing may move.
        middle = side / 2.0
        if self._state == self.DONE:
            size = 0.7 + 0.3 * POP.valueForProgress(self._drawn)
            painter.translate(middle, middle)
            painter.scale(size, size)
            painter.translate(-middle, -middle)
        else:
            painter.translate(
                0.1 * side * (1.0 - self._drawn)
                * math.sin(3.0 * math.pi * self._drawn), 0.0)
        # The tick or the cross, drawn along its length as it arrives.
        strokes = [[QPointF(side * x, side * y) for x, y in points]
                   for points in self.STROKES[self._state]]
        reach = self._drawn * sum(
            math.hypot(*(end - start).toTuple())
            for points in strokes for start, end in zip(points, points[1:]))
        path = QPainterPath()
        for points in strokes:
            if reach <= 0:
                break
            path.moveTo(points[0])
            for start, end in zip(points, points[1:]):
                length = math.hypot(*(end - start).toTuple())
                path.lineTo(start + (end - start) * min(1.0, reach / length))
                reach -= length
                if reach <= 0:
                    break
        colour = theme.OK if self._state == self.DONE else theme.DANGER_TEXT
        pen = QPen(QColor(colour), stroke * 1.15)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
