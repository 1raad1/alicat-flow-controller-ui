"""The small animations, and the Windows setting that turns them off."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QAbstractAnimation, QVariantAnimation, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDialog, QLineEdit, QMenu, QVBoxLayout, QWidget)

from flow_controller.ui import qt_motion as motion
from flow_controller.ui.qt_motion_panels import MotionSplitter
from flow_controller.ui.qt_widgets import Card


def _setting(value):
    """A stand-in for ``user32`` whose animation setting reads ``value``."""
    def system_parameters_info(action, _param, answer, _flags):
        if action != motion.SPI_GETCLIENTAREAANIMATION or value is None:
            return 0
        answer._obj.value = value
        return 1
    return SimpleNamespace(user32=SimpleNamespace(
        SystemParametersInfoW=system_parameters_info))


class MotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _moving(self, on=True):
        patcher = patch.object(motion, 'enabled', return_value=on)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _shown(self, widget):
        widget.show()
        self.addCleanup(widget.close)
        self.app.processEvents()
        return widget

    # -- the switch -------------------------------------------------------
    @unittest.skipUnless(sys.platform.startswith('win'), 'a Windows setting')
    def test_the_windows_animation_setting_is_the_switch(self):
        for value, expected in ((1, True), (0, False), (None, True)):
            with self.subTest(setting=value):
                with patch.object(motion.ctypes, 'windll', _setting(value)):
                    self.assertIs(motion.enabled(), expected)
        # The real call answers without raising.
        self.assertIn(motion.enabled(), (True, False))

    def test_nothing_here_takes_longer_than_a_second(self):
        for name in ('SWAP_MS', 'SLIDE_MS', 'TICK_MS'):
            self.assertLessEqual(getattr(motion, name), 200, name)
        self.assertLessEqual(motion.SENT_HOLD_MS + motion.SENT_FADE_MS, 1000)

    # -- the tab highlight ------------------------------------------------
    def _bar(self):
        bar = motion.SlidingTabBar()
        for text in ('Connection', 'Operation', 'Graphs'):
            bar.addTab(text)
        return self._shown(bar)

    def test_the_tab_highlight_slides_to_the_chosen_tab(self):
        self._moving()
        bar = self._bar()
        bar.grab()                          # painted once, where it starts
        first = bar.highlight_rect()
        self.assertEqual(first.toRect(), bar.tabRect(0).adjusted(2, 0, -2, 0))

        bar.setCurrentIndex(2)
        # The tab is current at once; only the block is still on its way.
        self.assertEqual(bar.currentIndex(), 2)
        self.assertTrue(bar.is_sliding())
        self.assertEqual(bar.highlight_rect(), first)
        QTest.qWait(motion.SLIDE_MS // 2)
        midway = bar.highlight_rect()
        last = bar.tabRect(2).adjusted(2, 0, -2, 0)
        self.assertGreater(midway.left(), first.left())
        self.assertLess(midway.left(), last.left())
        QTest.qWait(motion.SLIDE_MS + 80)
        self.assertFalse(bar.is_sliding())
        self.assertEqual(bar.highlight_rect().toRect(), last)

    def test_the_highlight_jumps_with_animations_off(self):
        self._moving(False)
        bar = self._bar()
        bar.grab()
        bar.setCurrentIndex(1)
        self.assertFalse(bar.is_sliding())
        self.assertEqual(bar.highlight_rect().toRect(),
                         bar.tabRect(1).adjusted(2, 0, -2, 0))

    # -- arriving ---------------------------------------------------------
    def test_a_dialog_fades_in_each_time_it_opens(self):
        self._moving()
        dialog = motion.fade_in(QDialog())
        for _ in range(2):
            dialog.show()
            # Clear before it is on screen, so it is never seen whole first.
            self.assertLess(dialog.windowOpacity(), 0.2)
            QTest.qWait(motion.SWAP_MS + 100)
            self.assertEqual(dialog.windowOpacity(), 1.0)
            dialog.hide()
        self.assertEqual(len(dialog.findChildren(QVariantAnimation)), 1)

    def test_a_menu_fades_in_as_it_is_about_to_show(self):
        self._moving()
        menu = motion.fade_in(QMenu())
        menu.addAction('One')
        menu.aboutToShow.emit()
        self.assertLess(menu.windowOpacity(), 0.2)
        QTest.qWait(motion.SWAP_MS + 100)
        self.assertEqual(menu.windowOpacity(), 1.0)

    def test_windows_arrive_whole_with_animations_off(self):
        self._moving(False)
        dialog = motion.fade_in(QDialog())
        self._shown(dialog)
        self.assertEqual(dialog.windowOpacity(), 1.0)
        self.assertEqual(dialog.findChildren(QVariantAnimation), [])

    # -- a button changing look -------------------------------------------
    def test_a_button_changes_at_once_and_fades_its_drawing(self):
        self._moving()
        button = self._shown(motion.FadeButton('Set all flows'))
        seen = []
        button.restyle(lambda: (button.setText('Set all flows · 2'),
                                seen.append(button.is_fading())))
        # The change is made straight away, before any fading starts.
        self.assertEqual(button.text(), 'Set all flows · 2')
        self.assertEqual(seen, [False])
        self.assertTrue(button.is_fading())
        self.assertFalse(button.grab().isNull())    # paints while fading
        QTest.qWait(motion.SWAP_MS + 100)
        self.assertFalse(button.is_fading())

    def test_a_button_that_cannot_be_seen_does_not_fade(self):
        self._moving()
        hidden = motion.FadeButton('Send')
        hidden.restyle(lambda: hidden.setText('Sent'))
        self.assertEqual(hidden.text(), 'Sent')
        self.assertFalse(hidden.is_fading())
        self._moving(False)
        shown = self._shown(motion.FadeButton('Send'))
        shown.restyle(lambda: shown.setText('Sent'))
        self.assertFalse(shown.is_fading())

    # -- sent -------------------------------------------------------------
    def test_a_sent_field_is_marked_and_the_mark_fades_away(self):
        self._moving()
        field = self._shown(QLineEdit('12.5'))
        mark = motion.flash(field)
        self.assertTrue(mark.isVisible())
        self.assertEqual(mark.geometry(), field.rect())
        self.assertEqual(mark.level(), 1.0)
        # It lets a click through to the field under it.
        self.assertTrue(mark.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        QTest.qWait(motion.SENT_HOLD_MS + motion.SENT_FADE_MS // 2)
        self.assertTrue(0.0 < mark.level() < 1.0, mark.level())
        # A second send while it fades starts the one mark again.
        self.assertIs(motion.flash(field), mark)
        self.assertEqual(mark.level(), 1.0)
        QTest.qWait(motion.SENT_HOLD_MS + motion.SENT_FADE_MS + 150)
        self.assertFalse(mark.isVisible())

    def test_no_mark_off_screen_or_with_animations_off(self):
        self._moving()
        self.assertIsNone(motion.flash(QLineEdit('1')))
        self._moving(False)
        self.assertIsNone(motion.flash(self._shown(QLineEdit('1'))))

    # -- busy, then done --------------------------------------------------
    def test_the_busy_mark_turns_then_ticks_then_leaves(self):
        self._moving()
        holder = QWidget()
        layout = QVBoxLayout(holder)
        mark = motion.BusyMark()
        layout.addWidget(mark)
        self._shown(holder)
        self.assertEqual(mark.state(), mark.IDLE)
        self.assertFalse(mark.isVisible())

        mark.start()
        self.assertEqual(mark.state(), mark.BUSY)
        self.assertTrue(mark.isVisible())
        self.assertTrue(mark._turn.isActive())
        self.assertFalse(mark.grab().isNull())
        # It turns only while it can be seen.
        holder.hide()
        self.assertFalse(mark._turn.isActive())
        holder.show()
        self.assertTrue(mark._turn.isActive())

        mark.succeed(hold_ms=120)
        self.assertEqual(mark.state(), mark.DONE)
        self.assertFalse(mark._turn.isActive())
        self.assertLess(mark._drawn, 1.0)
        self.assertFalse(mark.grab().isNull())
        QTest.qWait(60)
        self.assertEqual(mark.state(), mark.DONE)
        QTest.qWait(motion.TICK_MS + 150)
        self.assertEqual(mark.state(), mark.IDLE)
        self.assertFalse(mark.isVisible())

        mark.start()
        mark.stop()
        self.assertEqual(mark.state(), mark.IDLE)
        self.assertFalse(mark._turn.isActive())

    def test_the_busy_mark_stands_still_with_animations_off(self):
        self._moving(False)
        mark = self._shown(motion.BusyMark())
        mark.start()
        self.assertTrue(mark.isVisible())
        self.assertFalse(mark._turn.isActive())
        mark.succeed()
        self.assertEqual(mark._drawn, 1.0)
        self.assertEqual(mark._tick.state(),
                         QAbstractAnimation.State.Stopped)
        self.assertEqual(mark.state(), mark.DONE)

    # -- the two that were here before ------------------------------------
    def test_cards_and_panels_do_not_animate_with_animations_off(self):
        self._moving(False)
        card = Card('Step', collapsible=True)
        card.add(QLineEdit('x'))
        self._shown(card)
        card.set_collapsed(True)
        self.assertEqual(card._animation.state(),
                         QAbstractAnimation.State.Stopped)
        self.assertEqual(card.body.maximumHeight(), 0)

        splitter = MotionSplitter(Qt.Orientation.Horizontal)
        for _ in range(2):
            splitter.addWidget(QWidget())
        splitter.configure_panel(0, 'Controls')
        splitter.configure_panel(1, 'View', collapsible=False)
        splitter.resize(600, 200)
        splitter.set_default_sizes([200, 400])
        self._shown(splitter)
        splitter.set_panel_collapsed(0, True)
        self.assertEqual(splitter._animation.state(),
                         QAbstractAnimation.State.Stopped)
        self.assertEqual(splitter.sizes()[0], 0)


if __name__ == '__main__':
    unittest.main()
