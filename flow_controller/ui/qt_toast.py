"""Short confirmations that stack in the window's bottom-right corner.

A toast says that a job the operator started has finished, failed or been
cancelled: an export written, a photo saved.  It leaves by itself.  Nothing
about the rig is said here.  A held replay, the zero lock and a stopped monitor
stay in their banners and dialogs, which do not leave until they are dealt
with.

One job keeps one toast.  Posting again under the same ``key`` changes the
toast that is already there, so "Exporting" becomes "Exported" in place rather
than a second toast arriving under the first.

A widget anywhere in the main window posts with :func:`post`, which finds the
window's stack.  The stack is rebuilt with the rest of the window when the
theme changes, so nothing here holds a theme value past one build.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPoint, QRectF, QTimer, QVariantAnimation, Qt,
    Signal,
)
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from . import qt_motion as motion
from . import qt_theme as theme
from .qt_widgets import mono, paint_glass, set_text_color, ui_font

BUSY, OK, ERROR, INFO = 'busy', 'ok', 'error', 'info'

#: Milliseconds a toast stays, by kind.  A busy one stays until it is changed.
#: An error stays as long as a line in the status bar does.
HOLD_MS = {OK: 5000, INFO: 4000, ERROR: 12000}

#: Toasts on screen at once.  One more pushes the oldest finished one out.
MAX_SHOWN = 3

#: Width of a toast, before scaling.
WIDTH = 320


class _Line(QLabel):
    """One line of a toast, shortened to fit rather than widening the toast."""

    def __init__(self, mode, *, color, size, bold=False, monospace=False):
        super().__init__()
        self._full = ''
        self._mode = mode
        # Dressed as qt_widgets.label dresses a label: the properties are what
        # the theme's sheet reads the size and the face from.
        self.setFont(mono(size, bold) if monospace else ui_font(size, bold))
        self.setProperty('pt', int(round(size)))
        if monospace:
            self.setProperty('face', 'mono')
        set_text_color(self, color)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)

    def full_text(self):
        return self._full

    def set_full_text(self, text):
        self._full = str(text or '')
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(
            self._full, self._mode, max(12, self.width())))


class Toast(QFrame):
    """One confirmation: a mark, a title, a line of detail, maybe a button.

    Pointing at a toast keeps it; clicking it, anywhere but on its button,
    sends it away.  The button runs its action and then the toast leaves,
    unless the action posted to the same toast again.
    """

    #: The toast has gone and can be taken out of the stack.
    closed = Signal(object)

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        self.kind = None
        self._on_action = None
        self._hold = 0
        self._changes = 0
        self._leaving = False
        self.setObjectName('Toast')
        self.setFixedWidth(theme.scale(WIDTH))

        line = QHBoxLayout(self)
        line.setContentsMargins(theme.PAD_MD, theme.PAD_SM + 2,
                                theme.PAD_SM + 2, theme.PAD_SM + 2)
        line.setSpacing(theme.PAD_MD - 2)
        self.mark = motion.BusyMark(16)
        line.addWidget(self.mark)
        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(1)
        self.title = _Line(Qt.TextElideMode.ElideRight,
                           color=theme.TEXT_BRIGHT, size=9, bold=True)
        # The middle goes first, so a file name keeps its extension.
        self.detail = _Line(Qt.TextElideMode.ElideMiddle,
                            color=theme.TEXT_DIM, size=8, monospace=True)
        words.addWidget(self.title)
        words.addWidget(self.detail)
        line.addLayout(words, 1)
        self.button = QPushButton()
        self.button.setProperty('variant', 'quiet')
        self.button.setProperty('density', 'compact')
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.clicked.connect(self._act)
        self.button.hide()
        line.addWidget(self.button)

        self._leave = QTimer(self)
        self._leave.setSingleShot(True)
        self._leave.timeout.connect(self.leave)
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._faded)
        self._fade.finished.connect(self._settled)

    # -- content ---------------------------------------------------------- #
    def set(self, kind, title, detail='', *, action='', on_action=None,
            hold_ms=None, tip=''):
        """Give the toast its words, its mark and how long it stays."""
        self._changes += 1
        self.kind = kind
        self.title.set_full_text(title)
        self.detail.set_full_text(detail)
        self.detail.setVisible(bool(detail))
        self.setToolTip(str(tip or detail or ''))
        self.setAccessibleName(str(title))
        self._on_action = on_action
        self.button.setText(action)
        self.button.setVisible(bool(action))
        if kind == BUSY:
            if self.mark.state() != self.mark.BUSY:
                self.mark.start()
        elif kind == OK:
            self.mark.succeed()
        elif kind == ERROR:
            self.mark.fail()
        else:
            self.mark.stop()
        self._hold = int(HOLD_MS.get(kind, 0) if hold_ms is None else hold_ms)
        self._leave.stop()
        if self._hold > 0 and not self.underMouse():
            self._leave.start(self._hold)

    def is_leaving(self):
        return self._leaving

    def _act(self):
        before = self._changes
        if self._on_action is not None:
            self._on_action()
        # An action that posted here again has given the toast new words to
        # show; one that did not is done with it.
        if self._changes == before:
            self.leave()

    # -- arriving and leaving --------------------------------------------- #
    def arrive(self):
        """Rise into place from clear, if it can be seen and things may move."""
        if motion.enabled() and self.isVisible():
            self._fade_between(0.0, 1.0)

    def stay(self):
        """Call off a leave that has started: the toast has new words."""
        self._fade.stop()
        self.setGraphicsEffect(None)
        self._leaving = False

    def leave(self):
        """Sink away and report ``closed``; at once when nothing may move."""
        if self._leaving:
            return
        self._leaving = True
        self._leave.stop()
        if motion.enabled() and self.isVisible():
            self._fade_between(1.0, 0.0)
        else:
            self.closed.emit(self)

    def discard(self):
        """Stop timers and fades before dropping this toast without signals."""
        self._leave.stop()
        self._fade.stop()
        self.setGraphicsEffect(None)
        self._leaving = True

    def _fade_between(self, start, end):
        # The effect is there for the length of the fade and no longer: under
        # it every repaint of the busy ring would redraw the whole toast.
        self._fade.stop()
        effect = motion.Rise(self)
        effect.set_share(start)
        self.setGraphicsEffect(effect)
        # Leaving is quicker than arriving, and gathers speed where arriving
        # slows: the operator has finished with a toast that is going.
        arriving = end > start
        self._fade.setDuration(motion.SWAP_MS if arriving else motion.LEAVE_MS)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic if arriving
                                  else QEasingCurve.Type.InCubic)
        self._fade.setStartValue(float(start))
        self._fade.setEndValue(float(end))
        self._fade.start()

    def _faded(self, value):
        effect = self.graphicsEffect()
        if effect is not None:
            effect.set_share(float(value))

    def _settled(self):
        self.setGraphicsEffect(None)
        if self._leaving:
            self.closed.emit(self)

    # -- the pointer ------------------------------------------------------ #
    def enterEvent(self, event):
        super().enterEvent(event)
        self._leave.stop()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._hold > 0 and not self._leaving:
            self._leave.start(self._hold)

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.leave()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Solid under the sheet, as a menu is: a toast lies over whatever is
        # in the corner of the page, and that must not read through its words.
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BG_CARD_ALT))
        painter.drawRoundedRect(rect, theme.RADIUS_CARD, theme.RADIUS_CARD)
        paint_glass(self, tint=theme.veil(8), rim=theme.veil(34),
                    rim_high=theme.veil(58), painter=painter)
        painter.end()


class ToastStack(QWidget):
    """The window's toasts, newest at the bottom, over the page's corner.

    A child of the window's root, raised, and no bigger than the toasts in it,
    so the page under the rest of the corner still takes its clicks.  Hidden
    while it is empty.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self._toasts = {}           # key -> Toast, oldest first
        self._anchor = None
        self._made = 0
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme.PAD_SM)
        self.hide()
        parent.installEventFilter(self)

    def anchor_above(self, widget):
        """Sit above ``widget``, at its right-hand end: the status bar."""
        self._anchor = widget
        widget.installEventFilter(self)
        self._place()

    def toasts(self):
        """The toasts on the stack, oldest first."""
        return list(self._toasts.values())

    def toast(self, key):
        return self._toasts.get(key)

    def post(self, kind, title, detail='', *, key=None, **options):
        """Show a toast, or change the one already shown under ``key``.

        ``options`` are those of :meth:`Toast.set`: ``action`` and
        ``on_action`` for a button, ``hold_ms`` to stay some other length of
        time (0 for until it is changed or clicked), ``tip`` for a tooltip
        longer than the detail.  Returns the toast.
        """
        if key is None:
            self._made += 1
            key = ('toast', self._made)
        toast = self._toasts.get(key)
        fresh = toast is None
        if fresh:
            toast = Toast(key, self)
            toast.closed.connect(self._drop)
            self._toasts[key] = toast
            self.layout().addWidget(toast)
            # Said outright: a child added to a widget already on screen is
            # otherwise shown a turn of the event loop later, and until then
            # the layout gives it no room.
            toast.show()
        else:
            toast.stay()
        toast.set(kind, title, detail, **options)
        if fresh:
            self._trim(keep=toast)
        self._fit()
        if fresh:
            toast.arrive()
        return toast

    def dismiss(self, key):
        """Send the toast under ``key`` away, if there is one."""
        toast = self._toasts.get(key)
        if toast is not None:
            toast.leave()

    def _trim(self, keep):
        """Make room: the oldest finished toast goes, or else the oldest."""
        while len(self._toasts) > MAX_SHOWN:
            others = [toast for toast in self._toasts.values()
                      if toast is not keep]
            finished = [toast for toast in others if toast.kind != BUSY]
            self._drop((finished or others)[0], fit=False)

    def _drop(self, toast, fit=True):
        if self._toasts.get(toast.key) is toast:
            del self._toasts[toast.key]
        toast.discard()
        self.layout().removeWidget(toast)
        toast.hide()
        toast.deleteLater()
        if fit:
            self._fit()

    def _fit(self):
        if not self._toasts:
            self.hide()
            return
        self.layout().activate()
        self.adjustSize()
        self._place()
        self.show()
        self.raise_()

    def _place(self):
        parent = self.parentWidget()
        if parent is None or not self._toasts:
            return
        anchor = self._anchor
        if anchor is not None and parent.isAncestorOf(anchor):
            corner = anchor.mapTo(parent, QPoint(anchor.width(), 0))
            right, bottom = corner.x(), corner.y()
        else:
            right, bottom = parent.width(), parent.height()
        gap = theme.PAD_MD
        self.move(max(0, right - self.width() - gap),
                  max(0, bottom - self.height() - gap))

    def eventFilter(self, _watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self._place()
        return False


def post(widget, kind, title, detail='', **options):
    """Post a toast in the window ``widget`` is in.  Returns it, or ``None``.

    ``None`` when that window has no stack: a page built on its own, as the
    tests build them, or a dialog.  Nothing is shown then, and nothing fails.
    """
    stack = getattr(widget.window(), 'toasts', None)
    if not isinstance(stack, ToastStack):
        return None
    return stack.post(kind, title, detail, **options)
