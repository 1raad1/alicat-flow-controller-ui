"""The toasts: one a job, changed in place, and gone by themselves."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from flow_controller.ui import qt_motion as motion
from flow_controller.ui import qt_theme as theme
from flow_controller.ui import qt_toast
from flow_controller.ui.qt_toast import BUSY, ERROR, INFO, OK, ToastStack


class _Window(QWidget):
    """A page over a status bar, with a stack the way the main window has."""

    def __init__(self):
        super().__init__()
        self.resize(900, 600)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        self.page = QLabel('page')
        self.bar = QLabel('status')
        self.bar.setFixedHeight(24)
        column.addWidget(self.page, 1)
        column.addWidget(self.bar)
        self.toasts = ToastStack(self)
        self.toasts.anchor_above(self.bar)


class ToastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _moving(self, on=True):
        patcher = patch.object(motion, 'enabled', return_value=on)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _window(self):
        window = _Window()
        window.show()
        self.addCleanup(window.close)
        self.app.processEvents()
        return window

    # -- one job, one toast -----------------------------------------------
    def test_the_stack_is_hidden_until_something_is_posted(self):
        self._moving(False)
        window = self._window()
        self.assertFalse(window.toasts.isVisible())
        toast = window.toasts.post(OK, 'Photo saved', 'IMG_0001.CR2')
        self.assertTrue(window.toasts.isVisible())
        self.assertTrue(toast.isVisible())
        self.assertEqual(toast.title.full_text(), 'Photo saved')
        self.assertEqual(toast.accessibleName(), 'Photo saved')
        self.assertEqual(toast.mark.state(), toast.mark.DONE)
        self.assertFalse(toast.grab().isNull())

    def test_posting_under_the_same_key_changes_the_toast_in_place(self):
        self._moving(False)
        window = self._window()
        cancelled = []
        busy = window.toasts.post(
            BUSY, 'Exporting history', '30,000 samples', key='export',
            action='Cancel', on_action=lambda: cancelled.append(True))
        self.assertEqual(busy.mark.state(), busy.mark.BUSY)
        self.assertTrue(busy.button.isVisible())
        # A job under way stays for as long as it takes.
        self.assertFalse(busy._leave.isActive())

        done = window.toasts.post(OK, 'Exported 30,000 samples',
                                  'history.csv', key='export')
        self.assertIs(done, busy)
        self.assertEqual(window.toasts.toasts(), [busy])
        self.assertEqual(busy.mark.state(), busy.mark.DONE)
        self.assertTrue(busy.button.isHidden())
        self.assertTrue(busy._leave.isActive())
        self.assertEqual(cancelled, [])

    def test_each_kind_has_its_mark(self):
        self._moving(False)
        window = self._window()
        marks = {BUSY: 'busy', OK: 'done', ERROR: 'failed', INFO: 'idle'}
        for kind, state in marks.items():
            with self.subTest(kind=kind):
                toast = window.toasts.post(kind, kind, key='one')
                self.assertEqual(toast.mark.state(), state)
                self.assertEqual(toast.mark.isVisible(), kind != INFO)
                self.assertFalse(toast.grab().isNull())

    def test_a_toast_without_a_key_is_its_own(self):
        self._moving(False)
        window = self._window()
        first = window.toasts.post(OK, 'One')
        second = window.toasts.post(OK, 'Two')
        self.assertIsNot(first, second)
        self.assertEqual(window.toasts.toasts(), [first, second])

    # -- the button -------------------------------------------------------
    def test_the_button_runs_its_action_and_the_toast_leaves(self):
        self._moving(False)
        window = self._window()
        opened = []
        toast = window.toasts.post(OK, 'Photo saved', action='Open',
                                   on_action=lambda: opened.append(True))
        toast.button.click()
        self.assertEqual(opened, [True])
        self.assertEqual(window.toasts.toasts(), [])
        self.assertFalse(window.toasts.isVisible())

    def test_an_action_that_posts_again_keeps_its_toast(self):
        self._moving(False)
        window = self._window()

        def cancel():
            window.toasts.post(BUSY, 'Cancelling export', key='export')

        toast = window.toasts.post(BUSY, 'Exporting history', key='export',
                                   action='Cancel', on_action=cancel)
        toast.button.click()
        self.assertEqual(window.toasts.toasts(), [toast])
        self.assertEqual(toast.title.full_text(), 'Cancelling export')
        self.assertTrue(toast.button.isHidden())

    # -- leaving ----------------------------------------------------------
    def test_a_finished_toast_leaves_by_itself(self):
        self._moving(False)
        window = self._window()
        window.toasts.post(OK, 'Photo saved', hold_ms=60)
        self.assertEqual(len(window.toasts.toasts()), 1)
        QTest.qWait(160)
        self.assertEqual(window.toasts.toasts(), [])
        self.assertFalse(window.toasts.isVisible())

    def test_a_click_sends_a_toast_away(self):
        self._moving(False)
        window = self._window()
        toast = window.toasts.post(ERROR, 'Export failed')
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton,
                         pos=QPoint(6, 6))
        self.assertEqual(window.toasts.toasts(), [])

    def test_a_toast_fades_in_and_out_and_keeps_no_effect_between(self):
        self._moving()
        window = self._window()
        toast = window.toasts.post(OK, 'Photo saved', hold_ms=0)
        self.assertIsNotNone(toast.graphicsEffect())
        self.assertLess(toast.graphicsEffect().opacity(), 1.0)
        # It comes up from a little below its place, which it already holds.
        self.assertGreater(toast.graphicsEffect().offset(), 0.0)
        place = toast.geometry()
        QTest.qWait(motion.SWAP_MS + 120)
        # Arrived: drawn directly, so the busy ring costs only itself.
        self.assertIsNone(toast.graphicsEffect())
        self.assertEqual(window.toasts.toasts(), [toast])
        self.assertEqual(toast.geometry(), place)

        toast.leave()
        self.assertTrue(toast.is_leaving())
        self.assertEqual(window.toasts.toasts(), [toast])
        # Going takes less time than coming did.
        self.assertEqual(toast._fade.duration(), motion.LEAVE_MS)
        QTest.qWait(motion.LEAVE_MS + 120)
        self.assertEqual(window.toasts.toasts(), [])

    def test_new_words_call_off_a_leave_that_had_started(self):
        self._moving()
        window = self._window()
        toast = window.toasts.post(OK, 'Photo saved', 'IMG_0001.CR2',
                                   key='photo')
        QTest.qWait(motion.SWAP_MS + 120)
        toast.leave()
        again = window.toasts.post(OK, 'Photo saved', 'IMG_0002.CR2',
                                   key='photo')
        self.assertIs(again, toast)
        self.assertFalse(toast.is_leaving())
        QTest.qWait(motion.SWAP_MS + 120)
        self.assertEqual(window.toasts.toasts(), [toast])
        self.assertEqual(toast.detail.full_text(), 'IMG_0002.CR2')

    def test_pointing_at_a_toast_keeps_it(self):
        self._moving(False)
        window = self._window()
        toast = window.toasts.post(OK, 'Photo saved', hold_ms=5000)
        self.assertTrue(toast._leave.isActive())
        at = QPointF(6, 6)
        QApplication.sendEvent(toast, QEnterEvent(at, at, at))
        self.assertFalse(toast._leave.isActive())
        QApplication.sendEvent(toast, QEvent(QEvent.Type.Leave))
        self.assertTrue(toast._leave.isActive())

    # -- room -------------------------------------------------------------
    def test_a_fourth_toast_pushes_out_the_oldest_finished_one(self):
        self._moving(False)
        window = self._window()
        busy = window.toasts.post(BUSY, 'Exporting history', key='export')
        one = window.toasts.post(OK, 'One')
        two = window.toasts.post(OK, 'Two')
        three = window.toasts.post(OK, 'Three')
        # The export is older than all of them, and is still being written.
        self.assertEqual(window.toasts.toasts(), [busy, two, three])
        self.assertIsNone(window.toasts.toast(one.key))
        self.assertFalse(one._leave.isActive())
        self.assertEqual(len(window.toasts.toasts()), qt_toast.MAX_SHOWN)

    # -- where it sits ----------------------------------------------------
    def test_the_stack_sits_above_the_status_bar_at_its_right_hand_end(self):
        self._moving(False)
        window = self._window()
        window.toasts.post(OK, 'One')
        window.toasts.post(OK, 'Two', 'with a second line')
        self.app.processEvents()
        gap = theme.PAD_MD
        stack = window.toasts.geometry()
        self.assertEqual(stack.right() + 1, window.width() - gap)
        self.assertEqual(stack.bottom() + 1, window.bar.y() - gap)
        # No wider than a toast: the page beside it still takes its clicks.
        self.assertEqual(stack.width(), theme.scale(qt_toast.WIDTH))
        self.assertIs(window.childAt(QPoint(20, 20)), window.page)

        window.resize(700, 500)
        self.app.processEvents()
        stack = window.toasts.geometry()
        self.assertEqual(stack.right() + 1, window.width() - gap)
        self.assertEqual(stack.bottom() + 1, window.bar.y() - gap)

    def test_long_words_are_shortened_and_kept_in_full_for_the_tooltip(self):
        self._moving(False)
        window = self._window()
        name = 'alicat_export_' + '2026' * 30 + '.csv'
        toast = window.toasts.post(OK, 'Exported 30,000 samples', name,
                                   tip='C:/Logs/' + name)
        self.app.processEvents()
        self.assertEqual(toast.width(), theme.scale(qt_toast.WIDTH))
        self.assertNotEqual(toast.detail.text(), name)
        self.assertTrue(toast.detail.text().endswith('.csv'))
        self.assertEqual(toast.detail.full_text(), name)
        self.assertEqual(toast.toolTip(), 'C:/Logs/' + name)

    # -- posting from a page ----------------------------------------------
    def test_a_page_posts_through_the_window_it_is_in(self):
        self._moving(False)
        window = self._window()
        toast = qt_toast.post(window.page, OK, 'Photo saved', key='photo')
        self.assertIs(toast, window.toasts.toast('photo'))

    def test_a_page_on_its_own_posts_nothing_and_does_not_fail(self):
        page = QLabel('alone')
        self.addCleanup(page.close)
        self.assertIsNone(qt_toast.post(page, OK, 'Photo saved'))


if __name__ == '__main__':
    unittest.main()
