"""The v4 window shell: sidebar, first-row run controls and the two looks."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QColor, QImage, QKeyEvent, QKeySequence, QRegion
from PySide6.QtWidgets import (
    QApplication, QInputDialog, QLabel, QMessageBox, QSlider, QWidget)

from flow_controller import APP_VERSION
from flow_controller.core.sequence import Keyframe, Sequence, Track
from flow_controller.core.session import (
    FlowSession, MODE_STAGED, MODE_STANDARD, SEQ_IDLE, SEQ_RECORDING,
    SEQ_REPLAYING)
from flow_controller.ui import (
    qt_config, qt_motion as motion, qt_shortcuts, qt_theme as theme,
    qt_win_frame)
from flow_controller.ui.qt_connection_tab import LiveRow
from flow_controller.ui.qt_main_window import MainWindow, SAFETY_KEYS
from flow_controller.ui.qt_operation_tab import HoldButton, SendPreview
from flow_controller.ui.qt_widgets import GlassBackdrop, label

SELECTION = {
    'A': ('NH3', 'Zone 1'), 'B': ('H2', 'Zone 1'), 'C': ('Air', 'Zone 1'),
    'D': ('NH3', 'Zone 2'), 'E': ('H2', 'Zone 2'), 'F': ('Air', 'Zone 2'),
    'G': ('CH4', 'Pilot'),
}


class ShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        preferences = patch.dict(os.environ, {
            'FLOW_CONTROLLER_UNIT_PREFS': str(self.folder / 'units.json'),
            'FLOW_CONTROLLER_COMBUSTION_PREFS':
                str(self.folder / 'combustion.json'),
            'FLOW_CONTROLLER_UI_CONFIG': str(self.folder / 'ui_theme.json'),
        })
        preferences.start()
        self.addCleanup(preferences.stop)
        self.addCleanup(theme.apply, qt_config.defaults())

        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        session.sequence_dir = self.folder / 'sequences'
        session.sequence_dir.mkdir()
        session.selection = dict(SELECTION)
        session._rebuild_assignments()
        session.autocalc_available = True
        session._finish_connect(SimpleNamespace(result=lambda: (
            {unit: {'gas': gas} for unit, (gas, _zone) in SELECTION.items()},
            {})))
        session.set_operating_mode(MODE_STAGED)
        self.session = session
        for name in ('start_udp', 'zero_fuel', 'zero_all'):
            patcher = patch.object(session, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

        self._save('older', [(0, 1.0), (30, 4.0)])
        time.sleep(0.02)
        self._save('newer', [(0, 0.0), (60, 5.0), (125, 8.0)])

        self.window = MainWindow(session)
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self._close)

    @staticmethod
    def _entry(window, text):
        """The entry of the appearance menu that reads ``text``."""
        return next(action for action in window.appearance_menu().actions()
                    if action.text() == text)

    def _ticked(self, window):
        return [action.text() for action in window.appearance_menu().actions()
                if action.isChecked()]

    def _close(self):
        # The pretend rig counts as a live run; skip the question about it.
        self.window._camera_close_pending = True
        self.window.close()

    def _save(self, name, points):
        metas = self.session.track_metas()[:2]
        tracks = [Track(key=meta.key, label=meta.label, gas=meta.gas,
                        unit=meta.unit,
                        keyframes=[Keyframe(t, value) for t, value in points])
                  for meta in metas]
        path = self.session.sequence_dir / f'{name}.fcseq.json'
        Sequence(name=name, tracks=tracks).save(path)
        return path

    def _readings(self, setpoints):
        samples = {unit: {'flow': value, 'sp': value, 'press': 14.7,
                          'temp': 21.0}
                   for unit, value in setpoints.items()}
        # Readings are only shown as current while the monitor is running.
        self.session.is_monitoring = True
        # The cards are only repainted while their page is the one showing.
        self.window._tabs.setCurrentWidget(self.window.operation_tab)
        self.session._publish_pass(datetime.now(), samples, list(samples))
        self.app.processEvents()

    def _hold(self, button=None):
        """Hold the send button down until its bar has crossed."""
        button = button or self.window._send_button
        hold = patch.object(HoldButton, 'HOLD_MS', 30)
        hold.start()
        self.addCleanup(hold.stop)
        QTest.mousePress(button, Qt.MouseButton.LeftButton)
        held = button.is_holding()
        for _ in range(80):
            if not button.is_holding():
                break
            QTest.qWait(25)
        QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
        hold.stop()
        return held

    @staticmethod
    def _painted_alpha(widget):
        """How opaque ``widget`` paints itself, ignoring any background fill."""
        widget.resize(20, 20)
        image = QImage(20, 20, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        widget.render(image, QPoint(), QRegion(),
                      QWidget.RenderFlag.DrawChildren)
        return image.pixelColor(10, 10).alpha()

    # -- version and theme ------------------------------------------------
    def test_this_is_version_four(self):
        self.assertEqual(APP_VERSION.split('.')[0], '4')
        self.assertIn(f'v{APP_VERSION}', self.window.windowTitle())
        shown = [widget.text() for widget
                 in self.window.sidebar.findChildren(QLabel)]
        self.assertIn(f'v{APP_VERSION}', shown)
        self.assertIn('Flow Controller', shown)

    def test_the_window_is_opaque_until_the_transparent_tint_is_chosen(self):
        for method in ('backdrop', 'accent'):
            with patch.object(qt_win_frame, 'frost_method',
                              return_value=method):
                theme.apply(qt_config.defaults())
                self.assertFalse(theme.FROSTED)
                self.assertIsNone(theme.FROST_TINT)
                self.assertEqual(self._painted_alpha(
                    GlassBackdrop(see_through=True)), 255)

    def test_the_transparent_window_is_frosted_wherever_windows_can_blur(self):
        config = dict(qt_config.defaults(), opaque=False)
        theme.apply(config)
        glass = config['glass']
        # The offscreen platform has no compositor to blur behind the window.
        self.assertIsNone(qt_win_frame.frost_method())
        self.assertFalse(theme.FROSTED)
        self.assertFalse(self.window.testAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground))
        lift = theme.tint(glass['sheet'], glass['opaque_alpha'])
        self.assertEqual(theme.GLASS_TINT, lift)
        self.assertEqual(theme.GLASS_TINT_SOFT, lift)
        self.assertEqual(self._painted_alpha(
            GlassBackdrop(see_through=True)), 255)

        # Windows 11 22H2 and later: the system draws the blur and its tint,
        # and the window adds a little of its own.  With the slider at
        # nothing it lays only the least alpha there is, because Windows
        # hands a click on a pixel with none to whatever is behind the
        # window.  A dialog has no blur behind it and is always painted.
        with patch.object(qt_win_frame, 'frost_method',
                          return_value='backdrop'):
            theme.apply(config)
            self.assertTrue(theme.FROSTED)
            self.assertEqual(theme.FROST_TINT[3], glass['backdrop_alpha'])
            self.assertEqual(self._painted_alpha(
                GlassBackdrop(see_through=True)), glass['backdrop_alpha'])
            theme.apply(dict(config, tint=0))
            self.assertIsNone(theme.FROST_TINT)
            self.assertEqual(theme.GLASS_TINT[3], glass['tint_alpha'])
            self.assertIn('QMainWindow { background: transparent; }',
                          theme.STYLESHEET)
            self.assertEqual(self._painted_alpha(
                GlassBackdrop(see_through=True)), 1)
            self.assertEqual(self._painted_alpha(GlassBackdrop()), 255)

        # Windows 10: a blur and nothing else, so the window lays its own
        # tint over it and is still see-through.
        with patch.object(qt_win_frame, 'frost_method',
                          return_value='accent'):
            theme.apply(config)
            self.assertTrue(theme.FROSTED)
            self.assertEqual(theme.FROST_TINT[3], glass['frost_alpha'])
            self.assertEqual(self._painted_alpha(
                GlassBackdrop(see_through=True)), glass['frost_alpha'])

    def test_which_blur_is_asked_for_follows_the_windows_build(self):
        builds = {26200: 'backdrop', 22621: 'backdrop', 22000: 'accent',
                  19045: 'accent', 10240: 'accent', 9600: None}
        for build, expected in builds.items():
            with patch.object(qt_win_frame, 'is_native', return_value=True), \
                    patch.object(qt_win_frame, 'transparency_enabled',
                                 return_value=True), \
                    patch.object(qt_win_frame.sys, 'getwindowsversion',
                                 return_value=SimpleNamespace(build=build),
                                 create=True):
                self.assertEqual(qt_win_frame.frost_method(), expected, build)
        # Transparency effects switched off in Windows: no blur anywhere.
        with patch.object(qt_win_frame, 'is_native', return_value=True), \
                patch.object(qt_win_frame, 'transparency_enabled',
                             return_value=False):
            self.assertIsNone(qt_win_frame.frost_method())

    def test_the_accent_blur_is_the_widest_windows_has(self):
        policy = qt_win_frame.accent_policy
        acrylic = (qt_win_frame.ACCENT_ENABLE_ACRYLICBLURBEHIND,
                   qt_win_frame.ACRYLIC_GRADIENT)
        plain = (qt_win_frame.ACCENT_ENABLE_BLURBEHIND, 0)
        # With no alpha in its colour the acrylic accent draws nothing.
        self.assertTrue(qt_win_frame.ACRYLIC_GRADIENT >> 24)
        self.assertEqual(policy(True, build=19045), acrylic)
        self.assertEqual(policy(True, build=22000), acrylic)
        # Windows 10 before 1803 has only the plain blur.
        self.assertEqual(policy(True, build=16299), plain)
        # A dragged window trails the mouse under acrylic on Windows 10.
        self.assertEqual(policy(True, moving=True, build=19045), plain)
        self.assertEqual(policy(True, moving=True, build=22000), acrylic)
        self.assertEqual(policy(False, build=19045),
                         (qt_win_frame.ACCENT_DISABLED, 0))

    @unittest.skipUnless(qt_win_frame.IS_WINDOWS, 'Windows messages')
    def test_a_drag_swaps_the_blur_and_gives_it_back(self):
        import ctypes
        from ctypes import wintypes
        message = wintypes.MSG()
        message.hWnd = 4242
        where = ctypes.addressof(message)

        def send(kind):
            message.message = kind
            return qt_win_frame.handle_native_event(
                self.window, b'windows_generic_MSG', where)

        with patch.object(qt_win_frame, 'is_native', return_value=True), \
                patch.object(qt_win_frame, '_set_accent') as accent, \
                patch.object(qt_win_frame, '_ACCENT_WINDOWS', {4242}):
            self.assertIsNone(send(qt_win_frame.WM_ENTERSIZEMOVE))
            self.assertTrue(accent.call_args.kwargs['moving'])
            self.assertIsNone(send(qt_win_frame.WM_EXITSIZEMOVE))
            self.assertFalse(accent.call_args.kwargs['moving'])
            self.assertEqual(accent.call_count, 2)
            # A window blurred some other way is left alone.
            message.hWnd = 77
            send(qt_win_frame.WM_ENTERSIZEMOVE)
            self.assertEqual(accent.call_count, 2)

    def test_light_and_dark_are_chosen_from_the_appearance_menu(self):
        window = self.window
        saved = self.folder / 'ui_theme.json'
        self.assertEqual(theme.MODE, 'dark')
        self.assertIn('Settings', window._mode_button.toolTip())
        self.assertFalse(window._mode_button.icon().isNull())
        self.assertEqual(
            [action.text() for action in window.appearance_menu().actions()],
            ['Dark', 'Light', '', 'Transparent tint', '',
             'Keyboard shortcuts…'])
        self.assertIn('Dark', self._ticked(window))
        self.assertNotIn('Light', self._ticked(window))
        dark = (theme.BG, theme.TEXT, theme.INK)

        # The entry that is already ticked changes nothing.
        tabs = window._tabs
        with patch.object(window, '_run_is_live', return_value=False):
            self._entry(window, 'Dark').trigger()
        self.assertIs(window._tabs, tabs)
        self.assertFalse(saved.exists())

        with patch.object(window, '_run_is_live', return_value=False):
            self._entry(window, 'Light').trigger()
        self.assertEqual(theme.MODE, 'light')
        self.assertFalse(theme.DARK)
        light = qt_config.defaults()['light']
        self.assertEqual(theme.BG, light['colors']['bg'])
        self.assertEqual(theme.TEXT, light['colors']['text'])
        self.assertEqual(theme.GAS_COLORS['H2'], light['colors']['gas']['H2'])
        self.assertEqual(theme.INK, (0, 0, 0))
        self.assertEqual(theme.veil(24), (0, 0, 0, 24))
        self.assertEqual(theme.well(100)[:3], (255, 255, 255))
        # No white wash is left in the sheet to draw pale lines on a pale
        # window; the washes have all turned dark.
        self.assertNotIn('rgba(255, 255, 255, 24)', theme.STYLESHEET)
        self.assertIn('rgba(0, 0, 0, 24)', theme.STYLESHEET)
        self.assertEqual(json.loads(saved.read_text())['mode'], 'light')
        self.assertIn('Light', self._ticked(window))
        self.assertNotIn('Dark', self._ticked(window))
        self.assertEqual(theme.CONFIG['mode'], 'light')

        with patch.object(window, '_run_is_live', return_value=False):
            self._entry(window, 'Dark').trigger()
        self.assertEqual(theme.MODE, 'dark')
        self.assertEqual((theme.BG, theme.TEXT, theme.INK), dark)
        self.assertIn('rgba(255, 255, 255, 24)', theme.STYLESHEET)
        self.assertEqual(json.loads(saved.read_text())['mode'], 'dark')

    def test_the_transparent_tint_is_chosen_from_the_menu(self):
        window = self.window
        saved = self.folder / 'ui_theme.json'
        # Where Windows cannot blur behind the window there is no choice.
        entry = self._entry(window, 'Transparent tint')
        self.assertFalse(entry.isChecked())
        self.assertFalse(entry.isEnabled())

        with patch.object(qt_win_frame, 'frost_method',
                          return_value='accent'), \
                patch.object(qt_win_frame, 'set_backdrop') as backdrop, \
                patch.object(window, '_run_is_live', return_value=False):
            theme.apply()
            self.assertFalse(theme.FROSTED)
            menu = window.appearance_menu()
            self.assertIsNone(menu.findChild(QSlider))
            entry = self._entry(window, 'Transparent tint')
            self.assertTrue(entry.isEnabled())
            self.assertFalse(entry.isChecked())

            entry.trigger()
            self.assertFalse(theme.OPAQUE)
            self.assertTrue(theme.FROSTED)
            self.assertEqual(backdrop.call_args.args, (window, True, True))
            self.assertEqual(json.loads(saved.read_text()), {'opaque': False})
            self.assertIn('QMainWindow { background: transparent; }',
                          theme.STYLESHEET)
            self.assertIn('Transparent tint', self._ticked(window))
            menu = window.appearance_menu()
            self.assertIsNotNone(menu.findChild(QSlider))

            self._entry(window, 'Transparent tint').trigger()
            self.assertTrue(theme.OPAQUE)
            self.assertFalse(theme.FROSTED)
            self.assertIsNone(theme.FROST_TINT)
            self.assertEqual(backdrop.call_args.args, (window, False, True))
            self.assertEqual(json.loads(saved.read_text()), {'opaque': True})
            self.assertNotIn('QMainWindow { background: transparent; }',
                             theme.STYLESHEET)
            self.assertEqual(self._painted_alpha(
                GlassBackdrop(see_through=True)), 255)

    def test_the_tint_is_a_slider_in_the_menu(self):
        window = self.window
        saved = self.folder / 'ui_theme.json'
        glass = qt_config.defaults()['glass']
        # Nothing to set where Windows cannot blur behind the window.
        self.assertIsNone(window.appearance_menu().findChild(QSlider))
        self.assertEqual(theme.TINT, 0)

        with patch.object(qt_win_frame, 'frost_method',
                          return_value='accent'), \
                patch.object(qt_win_frame, 'set_backdrop'):
            theme.apply(dict(theme.CONFIG, opaque=False))
            low, high = theme.FROST_ALPHA_RANGE['accent']
            menu = window.appearance_menu()
            slider = menu.findChild(QSlider)
            # Named for what it sets: Windows fixes the width of the blur.
            self.assertEqual(slider.accessibleName(), 'Tint')
            self.assertEqual(
                [text.text() for text
                 in slider.parentWidget().findChildren(QLabel)], ['Tint'])
            # It starts where the configured look is.
            self.assertEqual(theme.FROST_TINT[3], glass['frost_alpha'])
            self.assertEqual(slider.value(), theme.TINT)
            self.assertEqual(slider.value(), round(
                100 * (glass['frost_alpha'] - low) / (high - low)))

            # Dragging it changes the window at once, in the middle of a
            # run as well, and rebuilds nothing.
            self.assertTrue(window._run_is_live())
            tabs = window._tabs
            slider.setValue(100)
            self.assertEqual(theme.TINT, 100)
            self.assertEqual(theme.FROST_TINT[3], high)
            self.assertEqual(self._painted_alpha(
                GlassBackdrop(see_through=True)), high)
            slider.setValue(0)
            self.assertEqual(theme.FROST_TINT[3], low)
            self.assertIs(window._tabs, tabs)
            self.assertFalse(window._theme_pending)

            # The file is written once, when the menu closes.
            self.assertFalse(saved.exists())
            menu.aboutToHide.emit()
            self.assertEqual(json.loads(saved.read_text()), {'tint': 0})
            self.assertEqual(window.appearance_menu().findChild(QSlider).value(), 0)
            # A menu closed with the slider where it was writes nothing.
            saved.unlink()
            window.appearance_menu().aboutToHide.emit()
            self.assertFalse(saved.exists())

            # The strength outlives a rebuild, and a choice that is waiting
            # for the run to stop carries it.
            window.set_mode('light')
            window.set_tint(40)
            with patch.object(window, '_run_is_live', return_value=False):
                window._rebuild_if_still_idle()
            self.assertEqual(theme.MODE, 'light')
            self.assertEqual(theme.TINT, 40)
            self.assertEqual(theme.FROST_TINT[3],
                             round(low + (high - low) * 0.4))

            # An opaque window has no blur to set.
            with patch.object(window, '_run_is_live', return_value=False):
                window.set_opaque(True)
            self.assertIsNone(window.appearance_menu().findChild(QSlider))
            self.assertIsNone(theme.FROST_TINT)

        # Windows 11 tints its own backdrop, so the window starts with only
        # a little tint of its own, and the slider can take it to none.
        with patch.object(qt_win_frame, 'frost_method',
                          return_value='backdrop'):
            theme.apply(dict(qt_config.defaults(), opaque=False))
            self.assertEqual(theme.FROST_TINT[3], glass['backdrop_alpha'])
            self.assertEqual(theme.TINT, round(
                100 * glass['backdrop_alpha']
                / theme.FROST_ALPHA_RANGE['backdrop'][1]))
            theme.set_tint(0)
            self.assertIsNone(theme.FROST_TINT)
            theme.set_tint(50)
            self.assertEqual(theme.FROST_TINT[3], round(
                theme.FROST_ALPHA_RANGE['backdrop'][1] * 0.5))

        # What is saved is kept between 0 and 100, and a value in the file
        # that is not a number is the configured look.
        self.assertIsNone(qt_config.save_appearance(tint=140))
        self.assertEqual(json.loads(saved.read_text())['tint'], 100)
        self.assertEqual(theme.frost_alpha(glass, 'accent', 'lots'),
                         glass['frost_alpha'])
        self.assertEqual(theme.frost_alpha(glass, None, 80), 0)

    def test_the_send_sits_above_the_stops_and_each_shows_its_key(self):
        window = self.window
        buttons = window._safety.buttons
        order = ['SET ALL FLOWS', 'ZERO FUEL', 'ZERO ALL']
        # All three are in the sidebar, in that order from the top.
        self.assertIs(window._send_button, buttons['SET ALL FLOWS'])
        tops = []
        for name in order:
            button = buttons[name]
            self.assertTrue(window.sidebar.isAncestorOf(button), name)
            tops.append(button.mapTo(window, QPoint(0, 0)).y())
        self.assertEqual(tops, sorted(tops))
        self.assertLess(tops[0], tops[1])

        for name in order:
            button = buttons[name]
            hint = button.findChild(QLabel, 'KeyHint')
            self.assertEqual(hint.text(), SAFETY_KEYS[name])
            # At the right-hand edge, clear of the button's own text, and
            # no obstacle to a click on the button.
            self.assertGreater(hint.geometry().left(), button.width() * 0.6)
            self.assertLessEqual(hint.geometry().right(), button.width())
            self.assertTrue(hint.testAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        # A press on the key is a press on the button.
        self._readings({unit: 2.0 for unit in SELECTION})
        window.operation_tab._cards['B'].entry.setText('7')
        hint = window._send_button.findChild(QLabel, 'KeyHint')
        QTest.mousePress(window._send_button, Qt.MouseButton.LeftButton,
                         pos=hint.geometry().center())
        self.assertTrue(window._send_button.is_holding())
        QTest.mouseRelease(window._send_button, Qt.MouseButton.LeftButton,
                           pos=hint.geometry().center())
        window.operation_tab._cards['B'].entry.setText('2.0')

        # The key follows the send button's colour when fields are waiting.
        self._readings({unit: 2.0 for unit in SELECTION})
        self.assertEqual(window._send_hint.property('on'), 'plain')
        window.operation_tab._cards['A'].entry.setText('12.5')
        self.assertEqual(window._send_button.property('variant'), 'accent')
        self.assertEqual(window._send_hint.property('on'), 'accent')

    def test_the_function_keys_press_the_batch_buttons(self):
        window = self.window
        self.assertEqual(SAFETY_KEYS, {'SET ALL FLOWS': 'F5',
                                       'ZERO FUEL': 'F9', 'ZERO ALL': 'F12'})
        self.assertEqual(window.keys(), SAFETY_KEYS)
        for name, key in SAFETY_KEYS.items():
            shortcut = window._shortcuts[name]
            self.assertEqual(shortcut.key().toString(), key)
            self.assertEqual(shortcut.context(),
                             Qt.ShortcutContext.ApplicationShortcut)
            self.assertFalse(shortcut.autoRepeat())
            self.assertIn(f'({key})', window._safety.buttons[name].toolTip())

        window._shortcuts['ZERO FUEL'].activated.emit()
        self.zero_fuel.assert_called_once()
        self.zero_all.assert_not_called()
        window._shortcuts['ZERO ALL'].activated.emit()
        self.zero_all.assert_called_once()

        # The keys are the same after the window has been rebuilt.
        shortcuts = dict(window._shortcuts)
        with patch.object(window, '_run_is_live', return_value=False):
            window.set_mode('light')
        self.assertEqual(window._shortcuts, shortcuts)
        window._shortcuts['ZERO ALL'].activated.emit()
        self.assertEqual(self.zero_all.call_count, 2)

        # Not armed, a key does what its button does: nothing.
        self.session._set_estop_armed(False)
        window.operation_tab._cards['A'].entry.setText('9')
        for shortcut in window._shortcuts.values():
            shortcut.activated.emit()
        self.assertFalse(window._send_button.is_holding())
        self.assertFalse(window._key_hold)
        self.zero_fuel.assert_called_once()
        self.assertEqual(self.zero_all.call_count, 2)

    def _release(self, key):
        """Deliver the release of ``key`` to the application."""
        event = QKeyEvent(QEvent.Type.KeyRelease, key,
                          Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(self.window, event)

    def test_the_send_key_has_to_be_held_as_the_button_is(self):
        window = self.window
        tab = window.operation_tab
        button = window._send_button
        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        tab._cards['A'].entry.setText('3.5')

        with patch.object(tab, 'send_all') as send, \
                patch.object(HoldButton, 'HOLD_MS', 60):
            # Down and straight up again: the bar starts and is taken back.
            window._shortcuts['SET ALL FLOWS'].activated.emit()
            self.assertTrue(button.is_holding())
            self.assertTrue(window.send_preview.isVisible())
            # Some other key coming up is not the release.
            self._release(Qt.Key.Key_F9)
            self.assertTrue(button.is_holding())
            self._release(Qt.Key.Key_F5)
            self.assertFalse(button.is_holding())
            QTest.qWait(150)
            send.assert_not_called()
            # The preview stays to be read after a tap.
            self.assertTrue(window.send_preview.isVisible())

            # Held until the bar has crossed, it sends once.
            window._shortcuts['SET ALL FLOWS'].activated.emit()
            QTest.qWait(200)
            send.assert_called_once_with()
            self.assertFalse(window._key_hold)
            self.assertFalse(window.send_preview.isVisible())
            self._release(Qt.Key.Key_F5)
            send.assert_called_once_with()

    def test_holding_again_works_while_the_preview_card_is_still_showing(self):
        window = self.window
        tab = window.operation_tab
        button = window._send_button
        preview = window.send_preview
        window.activateWindow()
        self.app.processEvents()
        if self.app.activeWindow() is not window:
            self.skipTest('this platform does not make the window active')

        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        tab._cards['A'].entry.setText('3.5')

        with patch.object(tab, 'send_all') as send, \
                patch.object(HoldButton, 'HOLD_MS', 120):
            # Release a key hold early: the preview stays visible, and
            # pressing the key again straight away must still hold and send
            # without losing window activation.
            QTest.keyPress(window, Qt.Key.Key_F5)
            self.app.processEvents()
            self.assertTrue(button.is_holding())
            QTest.qWait(40)
            QTest.keyRelease(window, Qt.Key.Key_F5)
            self.app.processEvents()
            self.assertFalse(button.is_holding())
            self.assertTrue(preview.isVisible())
            self.assertIs(self.app.activeWindow(), window)

            QTest.keyPress(window, Qt.Key.Key_F5)
            self.app.processEvents()
            self.assertTrue(button.is_holding())
            self.assertIs(self.app.activeWindow(), window)
            for _ in range(80):
                if not button.is_holding():
                    break
                QTest.qWait(20)
            send.assert_called_once_with()
            self.assertFalse(preview.isVisible())
            self.assertIs(self.app.activeWindow(), window)
            QTest.keyRelease(window, Qt.Key.Key_F5)
            self.app.processEvents()

            # Same for the pointer: releasing early leaves the preview up,
            # and pressing again while it is still showing must hold and send.
            button.hovered.emit(True)
            self.app.processEvents()
            self.assertTrue(preview.isVisible())
            QTest.mousePress(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertTrue(button.is_holding())
            self.assertIs(self.app.activeWindow(), window)
            QTest.qWait(40)
            QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertFalse(button.is_holding())
            self.assertTrue(preview.isVisible())

            QTest.mousePress(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertTrue(button.is_holding())
            self.assertIs(self.app.activeWindow(), window)
            for _ in range(80):
                if not button.is_holding():
                    break
                QTest.qWait(20)
            self.assertEqual(send.call_count, 2)
            self.assertFalse(preview.isVisible())
            self.assertIs(self.app.activeWindow(), window)
            QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
            self.app.processEvents()

            # Even back-to-back present() calls while already visible must not
            # orphan a body widget into a top-level window that steals focus.
            rows = window._send_rows()
            preview.present(rows, button)
            self.app.processEvents()
            preview.present(rows, button)
            preview.present(rows, button, SendPreview.HOLDING)
            self.app.processEvents()
            self.assertIs(self.app.activeWindow(), window)
            preview.hide()

    def test_the_keys_are_changed_in_the_settings_menu_and_remembered(self):
        window = self.window
        saved = self.folder / 'ui_theme.json'
        chosen = {'SET ALL FLOWS': 'Ctrl+Return', 'ZERO FUEL': 'F7',
                  'ZERO ALL': ''}

        def choose(dialog):
            self.assertEqual(dialog.keys(), SAFETY_KEYS)
            # Two commands on one key, or a bare letter, are turned down.
            dialog.edits['ZERO FUEL'].setKeySequence(QKeySequence('F5'))
            dialog.save_button.click()
            self.assertFalse(dialog.saved)
            self.assertIn('cannot share', dialog.error.text())
            dialog.edits['ZERO FUEL'].setKeySequence(QKeySequence('Z'))
            dialog.save_button.click()
            self.assertFalse(dialog.saved)
            self.assertIn('function key', dialog.error.text())
            dialog.defaults_button.click()
            self.assertEqual(dialog.keys(), SAFETY_KEYS)
            for name, key in chosen.items():
                dialog.edits[name].setKeySequence(QKeySequence(key))
            dialog.save_button.click()

        with patch.object(qt_shortcuts.ShortcutsDialog, 'exec', new=choose):
            self._entry(window, 'Keyboard shortcuts…').trigger()

        self.assertEqual(window.keys(), chosen)
        self.assertEqual(json.loads(saved.read_text())['keys'], {
            'set_all': 'Ctrl+Return', 'zero_fuel': 'F7', 'zero_all': ''})
        buttons = window._safety.buttons
        for name, key in chosen.items():
            self.assertEqual(window._shortcuts[name].key().toString(), key)
            hint = buttons[name].findChild(QLabel, 'KeyHint')
            self.assertEqual(hint.text(), qt_shortcuts.shown(key))
        self.assertIn('(F7)', buttons['ZERO FUEL'].toolTip())
        self.assertNotIn('(', buttons['ZERO ALL'].toolTip())

        # Cancelling the dialog changes nothing.
        with patch.object(qt_shortcuts.ShortcutsDialog, 'exec',
                          new=lambda dialog: dialog.reject()):
            window.edit_shortcuts()
        self.assertEqual(window.keys(), chosen)
        # A set that cannot be used is refused whole.
        self.assertIn('cannot share', window.set_keys(
            {'SET ALL FLOWS': 'F5', 'ZERO FUEL': 'F5', 'ZERO ALL': 'F12'}))
        self.assertEqual(window.keys(), chosen)

        # The keys are still there after a rebuild, and in a new window.
        with patch.object(window, '_run_is_live', return_value=False):
            window.set_mode('light')
        hint = window._safety.buttons['ZERO FUEL'].findChild(QLabel, 'KeyHint')
        self.assertEqual(hint.text(), 'F7')
        self.assertEqual(json.loads(saved.read_text())['keys']['zero_fuel'],
                         'F7')
        other = MainWindow(self.session)
        self.addCleanup(other.deleteLater)
        self.assertEqual(other.keys(), chosen)

    def test_keys_in_a_hand_edited_file_that_cannot_be_used_are_ignored(self):
        defaults = qt_config.defaults()
        self.assertEqual(qt_shortcuts.from_config(defaults), SAFETY_KEYS)
        for keys in ({'set_all': 'F9'}, {'zero_all': 'q'},
                     {'zero_fuel': ['F9']}, 'F5'):
            config = qt_config.merge(defaults, {'keys': keys})
            self.assertEqual(qt_shortcuts.from_config(config), SAFETY_KEYS)
        config = qt_config.merge(defaults, {'keys': {'zero_all': 'alt+f4'}})
        self.assertEqual(qt_shortcuts.from_config(config)['ZERO ALL'],
                         'Alt+F4')

    def test_a_function_key_pressed_in_the_window_reaches_its_command(self):
        window = self.window
        window.activateWindow()
        if not QTest.qWaitForWindowActive(window, 2000):
            self.skipTest('this platform does not make the window active')
        QTest.keyClick(window, Qt.Key.Key_F12)
        self.zero_all.assert_called_once()
        QTest.keyClick(window, Qt.Key.Key_F9)
        self.zero_fuel.assert_called_once()

    def test_a_mode_chosen_during_a_run_waits_for_the_run_to_stop(self):
        window = self.window
        saved = self.folder / 'ui_theme.json'
        self.assertTrue(window._run_is_live())
        tabs = window._tabs
        window.set_mode('light')
        # Remembered at once, applied later: nothing on screen has changed.
        self.assertEqual(json.loads(saved.read_text())['mode'], 'light')
        self.assertEqual(theme.MODE, 'dark')
        self.assertIs(window._tabs, tabs)
        self.assertTrue(window._theme_pending)
        # The menu is ticked for what has been chosen, not for what shows.
        self.assertIn('Light', self._ticked(window))

        # Changing your mind during the run leaves nothing waiting.
        window.set_mode('dark')
        self.assertFalse(window._theme_pending)
        self.assertEqual(json.loads(saved.read_text())['mode'], 'dark')

        # Two choices made during the run are both kept.
        window.set_mode('light')
        window.set_opaque(False)
        self.assertEqual(json.loads(saved.read_text()),
                         {'mode': 'light', 'opaque': False})
        self.assertEqual(theme.MODE, 'dark')
        self.assertTrue(theme.OPAQUE)
        with patch.object(window, '_run_is_live', return_value=False):
            window._rebuild_if_still_idle()
        self.assertEqual(theme.MODE, 'light')
        self.assertFalse(theme.OPAQUE)
        self.assertIsNot(window._tabs, tabs)
        self.assertFalse(window._theme_pending)

    def test_saving_the_mode_keeps_the_rest_of_the_file(self):
        saved = self.folder / 'ui_theme.json'
        saved.write_text(json.dumps(
            {'mode': 'dark', 'colors': {'accent': '#123456'}}))
        self.assertIsNone(qt_config.save_appearance(mode='light'))
        self.assertEqual(json.loads(saved.read_text()),
                         {'mode': 'light', 'colors': {'accent': '#123456'}})
        config, error = qt_config.load()
        self.assertIsNone(error)
        self.assertEqual(config['mode'], 'light')
        # A hand-set colour is for the dark look; light mode has its own.
        self.assertEqual(config['colors']['accent'], '#123456')
        self.assertEqual(qt_config.resolved(config)['colors']['accent'],
                         qt_config.defaults()['light']['colors']['accent'])
        # The opaque choice is saved beside it, each leaving the other.
        self.assertIsNone(qt_config.save_appearance(opaque=False))
        self.assertEqual(json.loads(saved.read_text()),
                         {'mode': 'light', 'opaque': False,
                          'colors': {'accent': '#123456'}})
        self.assertFalse(qt_config.load()[0]['opaque'])
        self.assertTrue(qt_config.defaults()['opaque'])
        saved.write_text('not json')
        self.assertIsNone(qt_config.save_appearance(mode='dark'))
        self.assertEqual(json.loads(saved.read_text()), {'mode': 'dark'})

    def test_labels_keep_the_size_and_face_they_ask_for(self):
        reading = label('32.030', size=17, bold=True, monospace=True)
        caption = label('SP', size=7)
        self.assertEqual(reading.property('pt'), 17)
        self.assertEqual(reading.property('face'), 'mono')
        self.assertEqual(caption.property('pt'), 7)
        self.assertIn('QLabel[pt="17"]', theme.STYLESHEET)
        self.assertIn('QLabel[face="mono"]', theme.STYLESHEET)
        # Nothing is set smaller than can be read across the lab.
        self.assertIn(f'QLabel[pt="7"] {{ font-size: {theme.font_pt(8)}pt; }}',
                      theme.STYLESHEET)

    # -- window frame -----------------------------------------------------
    def test_window_buttons_follow_the_platform(self):
        window = self.window
        # Not managed by Windows here, so the platform's own frame is kept
        # and ours are not drawn on top of it.
        self.assertFalse(window._native)
        self.assertFalse(window._window_buttons.isVisible())
        self.assertFalse(bool(window.windowFlags()
                              & Qt.WindowType.FramelessWindowHint))
        self.assertEqual(
            [button.kind() for button in (window._min_btn, window._max_btn,
                                          window._close_btn)],
            ['minimise', 'maximise', 'close'])
        window._max_btn.set_kind('restore')
        self.assertEqual(window._max_btn.toolTip(), 'Restore down')

    def test_only_empty_parts_of_the_first_row_drag_the_window(self):
        window = self.window
        window.resize(1400, 800)
        self.app.processEvents()
        bar = window.findChild(QWidget, 'TitleBar')
        ratio = window.devicePixelRatioF()

        def at(widget, point):
            spot = widget.mapTo(window, point)
            return window._over_caption(spot.x() * ratio, spot.y() * ratio)

        nav = window._nav_tabs
        gap = QPoint((nav.geometry().right()
                      + window._log_button.geometry().left()) // 2,
                     bar.height() // 2)
        self.assertTrue(at(bar, gap))
        self.assertFalse(at(nav, nav.tabRect(1).center()))
        self.assertFalse(at(window._log_button,
                            window._log_button.rect().center()))
        self.assertFalse(at(window._send_button,
                            window._send_button.rect().center()))
        # The sidebar's brand row is part of the same strip.
        self.assertTrue(at(window.sidebar, QPoint(60, bar.height() // 2)))
        # Below the first row nothing moves the window.
        self.assertFalse(at(window._tabs, QPoint(200, 200)))

    def test_sidebar_width_and_camera_view_survive_a_rebuild(self):
        window = self.window
        # Wide enough that the sidebar has room to grow whatever fonts the
        # test platform substitutes.
        window.resize(2600, 900)
        self.app.processEvents()
        window._split.setSizes([330, 2270])
        window._remember_sidebar()
        window.sidebar.camera_toggle.click()
        self.assertTrue(window.sidebar.camera_open())
        self.assertFalse(window.sidebar._camera_view.isHidden())
        window._rebuild()
        self.app.processEvents()
        self.assertAlmostEqual(window._split.sizes()[0], 330, delta=3)
        self.assertTrue(window.sidebar.camera_open())
        self.assertGreaterEqual(window.sidebar.minimumWidth(), 200)

    # -- saved sequences in the sidebar -----------------------------------
    def test_sidebar_lists_saved_sequences_newest_first(self):
        rows = self.window.sidebar._rows
        self.assertEqual([Path(row.path).name for row in rows],
                         ['newer.fcseq.json', 'older.fcseq.json'])
        self.assertEqual(rows[0].sub._full, '2:05 · 3 keyframes')
        self.assertEqual(rows[1].sub._full, '0:30 · 2 keyframes')
        self.assertEqual(self.window.sidebar._count.text(), '2 saved')

        self._save('newest', [(0, 2.0), (10, 2.0)])
        self.window.operation_tab._refresh_saved()
        self.assertEqual(
            Path(self.window.sidebar._rows[0].path).name, 'newest.fcseq.json')
        self.assertEqual(self.window.sidebar._count.text(), '3 saved')

    def test_clicking_a_name_opens_it_in_the_editor_and_moves_nothing(self):
        window = self.window
        window._tabs.setCurrentWidget(window.connection_tab)
        row = window.sidebar._rows[1]
        with patch.object(self.session, 'start_replay') as replay, \
                patch.object(self.session, 'queue_setpoint') as queued:
            QTest.mouseClick(row.name, Qt.MouseButton.LeftButton)
            self.app.processEvents()
        replay.assert_not_called()
        queued.assert_not_called()
        self.assertEqual(self.session.sequence.name, 'older')
        self.assertIs(window._tabs.currentWidget(), window.operation_tab)
        self.assertTrue(window.operation_tab.sequence_btn.isChecked())
        self.assertEqual(self.session.sequence_state, SEQ_IDLE)

    def test_the_run_button_goes_through_the_operation_tabs_checks(self):
        window = self.window
        row = window.sidebar._rows[0]
        with patch.object(window.operation_tab, '_confirm_start',
                          return_value=False) as confirm, \
                patch.object(window.operation_tab.sequence_panel,
                             'request_replay') as replay:
            # The rig reads nothing, the sequence opens at zero: no mismatch.
            row.button.click()
            self.assertEqual(self.session.sequence.name, 'newer')
            confirm.assert_not_called()
            replay.assert_called_once_with(repeats=1)
            self.assertIs(window._tabs.currentWidget(), window.operation_tab)

            # 'older' opens at 1.0 SLPM and the rig is at zero: it has to ask,
            # and a "no" starts nothing.
            replay.reset_mock()
            self._readings({unit: 0.0 for unit in SELECTION})
            window.sidebar._rows[1].button.click()
            confirm.assert_called_once()
            replay.assert_not_called()

    def test_a_running_sequence_shows_progress_and_a_stop(self):
        window = self.window
        path = window.sidebar._rows[0].path
        self.assertTrue(window.operation_tab.open_saved(path))
        with patch.object(type(self.session), 'sequence_state',
                          new=SEQ_REPLAYING):
            self.session.sequence_state_changed.emit(SEQ_REPLAYING)
            self.session.sequence_progress.emit(12.0, 125.0)
            running, other = window.sidebar._rows
            self.assertEqual(running.sub._full, 'running · 0:12 / 2:05')
            self.assertEqual(running.property('on'), '1')
            self.assertTrue(running.button.isEnabled())
            self.assertFalse(other.button.isEnabled())
            with patch.object(self.session, 'stop_replay') as stop:
                running.button.click()
            stop.assert_called_once_with()
        self.session.sequence_state_changed.emit(SEQ_IDLE)
        running, other = window.sidebar._rows
        self.assertEqual(running.sub._full, '2:05 · 3 keyframes')
        self.assertTrue(other.button.isEnabled())

    def _listed(self):
        return [Path(row.path).name[:-len('.fcseq.json')]
                for row in self.window.sidebar._rows]

    def test_a_sequence_goes_all_the_way_round_in_this_window(self):
        """Record, save, open, edit, save again, rename, replay, delete."""
        window, session = self.window, self.session
        tab, sidebar = window.operation_tab, window.sidebar
        panel = tab.sequence_panel
        monitoring = patch.object(session, 'is_monitoring', True)
        monitoring.start()
        self.addCleanup(monitoring.stop)

        # Record two commands from the panel's own button; stopping saves it
        # and the sidebar lists it without being asked.
        panel._on_record()
        self.assertEqual(session.sequence_state, SEQ_RECORDING)
        self.assertTrue(session.queue_setpoint('A', 2.0))
        time.sleep(0.05)
        self.assertTrue(session.queue_setpoint('A', 3.0))
        time.sleep(0.05)
        panel._on_record()
        self.assertEqual(session.sequence_state, SEQ_IDLE)
        self.app.processEvents()
        recorded = session.sequence.name
        self.assertEqual(self._listed()[0], recorded)
        self.assertEqual(len(self._listed()), 3)

        # Open another one from the sidebar and edit it in the editor.
        window._tabs.setCurrentWidget(window.connection_tab)
        row = next(row for row in sidebar._rows
                   if Path(row.path).name == 'newer.fcseq.json')
        QTest.mouseClick(row.name, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertIs(window._tabs.currentWidget(), tab)
        self.assertTrue(tab.sequence_btn.isChecked())
        sequence = session.sequence
        self.assertEqual(sequence.name, 'newer')
        track = sequence.tracks[0]
        panel.editor.set_active(track.key)
        panel.editor._delete_point(1)
        self.assertEqual([(frame.t, frame.value)
                          for frame in track.sorted_frames()],
                         [(0.0, 0.0), (125.0, 8.0)])
        self.assertIn('newer *', panel.name_label.text())
        panel._on_speed(2.0)
        self.assertAlmostEqual(sequence.duration, 62.5)

        # Save it under another name: a new entry, the edit is on disk, and
        # the file it was opened from is as it was.
        target = session.sequence_dir / 'edited.fcseq.json'
        with patch('flow_controller.ui.qt_sequence_panel.QFileDialog'
                   '.getSaveFileName', return_value=(str(target), '')):
            panel._on_save()
        self.app.processEvents()
        self.assertIn('edited', self._listed())
        on_disk = Sequence.load(target)
        self.assertEqual(len(on_disk.tracks[0].keyframes), 2)
        self.assertAlmostEqual(on_disk.duration, 62.5)
        untouched = Sequence.load(session.sequence_dir / 'newer.fcseq.json')
        self.assertEqual(len(untouched.tracks[0].keyframes), 3)
        self.assertAlmostEqual(untouched.duration, 125.0)

        # Rename it: one entry changes its name, none is added or lost.
        self.assertTrue(tab._rename_saved_to(target, 'kept'))
        self.app.processEvents()
        self.assertIn('kept', self._listed())
        self.assertNotIn('edited', self._listed())
        self.assertEqual(len(self._listed()), 4)
        kept = session.sequence_dir / 'kept.fcseq.json'
        self.assertEqual(Sequence.load(kept).name, 'kept')

        # Replay it from the sidebar, watch it run there, stop it there.
        row = next(row for row in sidebar._rows if Path(row.path) == kept)
        with patch.object(tab, '_confirm_start', return_value=True):
            row.button.click()
        self.app.processEvents()
        self.assertEqual(session.sequence_state, SEQ_REPLAYING)
        self.assertEqual(session.sequence.name, 'kept')
        row = next(row for row in sidebar._rows if Path(row.path) == kept)
        self.assertEqual(row.property('on'), '1')
        self.assertTrue(row.sub._full.startswith('running'))
        row.button.click()
        self.app.processEvents()
        self.assertEqual(session.sequence_state, SEQ_IDLE)

        # Delete it: gone from disk and from the sidebar, nothing else is.
        def press_delete(box):
            box._pressed = next(button for button in box.buttons()
                                if button.text() == 'Delete')
        pressing = patch.object(QMessageBox, 'exec', new=press_delete)
        pressed = patch.object(QMessageBox, 'clickedButton',
                               new=lambda box: box._pressed)
        with pressing, pressed:
            tab._delete_saved(kept)
        self.app.processEvents()
        self.assertFalse(kept.exists())
        self.assertEqual(sorted(self._listed()),
                         sorted(['newer', 'older', recorded]))

    def test_rename_and_delete_are_on_the_sidebar_row(self):
        window, tab = self.window, self.window.operation_tab
        self.assertFalse(hasattr(tab, 'saved_list'))
        row = next(row for row in window.sidebar._rows
                   if Path(row.path).name == 'older.fcseq.json')
        with patch.object(QInputDialog, 'getText',
                          return_value=('renamed', True)):
            row.rename_button.click()
        self.app.processEvents()
        self.assertEqual(sorted(self._listed()), ['newer', 'renamed'])

        row = next(row for row in window.sidebar._rows
                   if Path(row.path).name == 'renamed.fcseq.json')

        def press_delete(box):
            box._pressed = next(button for button in box.buttons()
                                if button.text() == 'Delete')
        pressing = patch.object(QMessageBox, 'exec', new=press_delete)
        pressed = patch.object(QMessageBox, 'clickedButton',
                               new=lambda box: box._pressed)
        with pressing, pressed:
            row.delete_button.click()
        self.app.processEvents()
        self.assertEqual(self._listed(), ['newer'])

        # Neither is offered while a recording or a replay owns the clock.
        row = window.sidebar._rows[0]
        with patch.object(type(self.session), 'sequence_state',
                          new=SEQ_REPLAYING):
            self.session.sequence_state_changed.emit(SEQ_REPLAYING)
            self.assertFalse(row.rename_button.isEnabled())
            self.assertFalse(row.delete_button.isEnabled())
        self.session.sequence_state_changed.emit(SEQ_IDLE)
        self.assertTrue(row.rename_button.isEnabled())

    # -- stops and send ---------------------------------------------------
    def _side_groups(self):
        return [widget.text()
                for widget in self.window.sidebar.findChildren(QLabel)
                if widget.objectName() == 'SideGroup'
                and not widget.isHidden()]

    def test_the_sidebar_has_a_row_per_controller_grouped_by_stage(self):
        window = self.window
        sidebar, tab = window.sidebar, window.operation_tab
        groups = tab.card_groups()
        self.assertGreater(len(groups), 1)
        self.assertEqual(self._side_groups(),
                         [title.upper() for title, _cards in groups])
        self.assertEqual(list(sidebar.flow_rows()),
                         [unit for _title, cards in groups
                          for unit, _card in cards])
        self.assertEqual(sorted(sidebar.flow_rows()), sorted(SELECTION))
        self.assertFalse(sidebar._flows_box.isHidden())

        # Standard mode has no stages: one plain list, as on the page.
        self.session.set_operating_mode(MODE_STANDARD)
        self.app.processEvents()
        self.assertEqual(self._side_groups(), [])
        self.assertEqual(sorted(sidebar.flow_rows()), sorted(SELECTION))

        # The rows are there only while the controllers are connected.
        self.session.controllers_connected = False
        self.session.connection_changed.emit(False)
        self.assertTrue(sidebar._flows_box.isHidden())
        self.session.controllers_connected = True
        self.session.connection_changed.emit(True)
        self.assertFalse(sidebar._flows_box.isHidden())

    def test_a_sidebar_row_reads_the_flow_and_sends_a_set_point(self):
        window = self.window
        tab = window.operation_tab
        # On another page: the cards are not being repainted, the rows are.
        window._tabs.setCurrentWidget(window.optimiser_tab)
        samples = {unit: {'flow': 2.0, 'sp': 2.0, 'press': 14.7, 'temp': 21.0}
                   for unit in SELECTION}
        self.session.is_monitoring = True
        samples['A']['flow'] = 37.25
        self.session._publish_pass(datetime.now(), samples, list(samples))
        self.app.processEvents()
        row, card = window.sidebar.flow_rows()['A'], tab._cards['A']
        self.assertEqual(row.reading.text(), '37.25')
        # Shaded against the span of the card's own bar, which has grown to
        # hold this reading although its page is not showing.
        self.assertEqual(row._span, card.bar_scale())
        self.assertGreater(row._span, 37.25)

        # The same readings again restyle nothing.
        with patch.object(row.entry, 'setStyleSheet') as restyled, \
                patch.object(card.entry, 'setStyleSheet') as card_restyled:
            self.session._publish_pass(datetime.now(), samples, list(samples))
            self.app.processEvents()
        restyled.assert_not_called()
        card_restyled.assert_not_called()

        # A number typed in the row is the card's number, and is unsent.
        row.entry.setText('3.5')
        row.entry.textEdited.emit('3.5')
        self.assertEqual(card.entry.text(), '3.5')
        self.assertTrue(card.has_unsent())
        self.assertIn(theme.WARN, row.entry.styleSheet())
        self.assertEqual(window._send_button.text().strip(),
                         'Set all flows · 1')
        # Typed on the card, it shows in the row.
        card.entry.setText('4.25')
        self.assertEqual(row.entry.text(), '4.25')

        with patch.object(self.session, 'set_role_setpoint') as send:
            row.entry.returnPressed.emit()
        send.assert_called_once_with(tab._card_keys['A'], 4.25)
        self.assertFalse(card.has_unsent())
        self.assertEqual(row.entry.styleSheet(), '')
        self.assertEqual(window._send_button.text().strip(), 'Set all flows')

        # Something that is not a number goes nowhere and is marked.
        row.entry.setText('abc')
        row.entry.textEdited.emit('abc')
        with patch.object(self.session, 'set_role_setpoint') as send:
            row.entry.returnPressed.emit()
        send.assert_not_called()
        self.assertIn(theme.DANGER, row.entry.styleSheet())

    def test_a_controller_that_stops_answering_keeps_no_flow_on_screen(self):
        window = self.window
        page = window.connection_tab
        self._readings({'A': 5.0, 'B': 2.0})
        window._tabs.setCurrentWidget(page)
        # The rows a scan and a connection would have put on the page.
        for unit in 'AB':
            page._live_rows[unit] = LiveRow(unit, 'Air', theme.TEXT, page)
        silent = {'flow': None, 'sp': None, 'press': None, 'temp': None}
        answer = {'flow': 2.0, 'sp': 2.0, 'press': 14.7, 'temp': 21.0}

        def shown(unit):
            row = page._live_rows[unit]
            return window.sidebar.flow_rows()[unit]._flow, row._flow.text()

        self.session._publish_pass(
            datetime.now(), {'A': silent, 'B': answer}, ['B'])
        self.assertEqual(shown('A')[0], 5.0)
        self.assertIn('5.0', shown('A')[1])
        self.session._publish_pass(
            datetime.now(), {'A': silent, 'B': answer}, ['B'])
        self.assertIsNone(shown('A')[0])
        self.assertNotRegex(shown('A')[1], r'\d')
        self.assertEqual(shown('B')[0], 2.0)
        self.assertIn('2.0', shown('B')[1])

        self.session.stop_monitoring()
        self.assertIsNone(shown('B')[0])
        self.assertNotRegex(shown('B')[1], r'\d')

    def test_pure_red_is_kept_for_the_stops(self):
        window = self.window
        # One blue is the accent in both modes, so red is free for Zero all.
        for mode, accent in (('dark', '#bbd5da'), ('light', '#bbd5da')):
            with self.subTest(mode=mode):
                if theme.MODE != mode:
                    with patch.object(window, '_run_is_live',
                                      return_value=False):
                        window.set_mode(mode)
                self.assertEqual(theme.MODE, mode)
                self.assertEqual(theme.ACCENT, accent)
                self.assertEqual(theme.STOP, '#ff0000')
                sheet = theme.STYLESHEET
                stop = sheet[sheet.index('#StopAll {'):]
                stop = stop[:stop.index('}')]
                self.assertIn('background-color: #ff0000', stop)
                # Nothing else in the sheet is drawn in it.
                self.assertEqual(
                    sheet.count('#ff0000'),
                    sheet[sheet.index('#StopAll {'):
                          sheet.index('#StopAll:hover')].count('#ff0000'))
                # The green of a tick and of a healthy reading is unchanged.
                self.assertNotEqual(theme.OK, theme.ACCENT)

    def test_the_three_batch_buttons_are_blue_orange_and_red(self):
        window = self.window

        def rule(sheet, selector):
            body = sheet[sheet.index(selector + ' {'):]
            return body[:body.index('}')]

        def hue(colour):
            return QColor(colour).hslHue()

        for mode in ('dark', 'light'):
            with self.subTest(mode=mode):
                if theme.MODE != mode:
                    with patch.object(window, '_run_is_live',
                                      return_value=False):
                        window.set_mode(mode)
                sheet = theme.STYLESHEET
                # Zero fuel is an orange of its own, not the amber of a
                # warning and not the red of Zero all.
                fuel = rule(sheet, '#StopFuel')
                self.assertIn(f'color: {theme.STOP_FUEL}', fuel)
                self.assertNotIn(theme.WARN, fuel)
                self.assertTrue(15 <= hue(theme.STOP_FUEL) <= 35,
                                hue(theme.STOP_FUEL))
                self.assertEqual(hue(theme.STOP), 0)
                # Set all flows is in the accent's blue with nothing to
                # send, as an outline, and the filled accent button with.
                idle = rule(sheet, '#SideSend[variant="plain"]')
                self.assertIn(f'color: {theme.ACCENT_LINE}', idle)
                self.assertTrue(180 <= hue(theme.ACCENT_LINE) <= 200)
                self.assertTrue(180 <= hue(theme.ACCENT) <= 200)
                send = window._send_button
                self.assertEqual(send.objectName(), 'SideSend')
                self.assertEqual(send.property('variant'), 'plain')
                # Text on the accent fill can be read: 4.5 to 1 or better.
                self.assertGreaterEqual(
                    self._contrast(theme.ON_ACCENT, theme.ACCENT), 4.5)

    @staticmethod
    def _contrast(first, second):
        def luminance(colour):
            parts = []
            for part in QColor(colour).getRgbF()[:3]:
                parts.append(part / 12.92 if part <= 0.03928
                             else ((part + 0.055) / 1.055) ** 2.4)
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
        high, low = sorted((luminance(first), luminance(second)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    def test_a_ticked_box_carries_a_tick(self):
        # The dark fill is pale, and a pale box with nothing in it would
        # read as an empty one.
        sheet = theme.STYLESHEET
        rule = sheet[sheet.index('QCheckBox::indicator:checked {'):]
        rule = rule[:rule.index('}')]
        self.assertIn('image: url("', rule)
        self.assertTrue(Path(rule.split('url("')[1].split('")')[0]).is_file())

    def test_spin_boxes_carry_the_sheets_own_arrows(self):
        sheet = theme.STYLESHEET
        rule = sheet[sheet.index('QSpinBox::up-arrow, QDoubleSpinBox::up-arrow'):]
        rule = rule[:rule.index('}')]
        self.assertIn('image: url("', rule)
        path = Path(rule.split('url("')[1].split('")')[0])
        self.assertTrue(path.is_file(), path)

    def test_the_stops_sit_in_the_sidebar_and_act_at_once(self):
        window = self.window
        stops = window._safety
        self.assertTrue(window.sidebar.isAncestorOf(stops))
        self.assertEqual(list(stops.buttons),
                         ['SET ALL FLOWS', 'ZERO FUEL', 'ZERO ALL'])
        fuel, everything = stops.buttons['ZERO FUEL'], stops.buttons['ZERO ALL']
        self.assertTrue(stops.isAncestorOf(fuel))
        self.assertTrue(stops.isAncestorOf(everything))
        self.assertTrue(fuel.isEnabled() and everything.isEnabled())
        fuel.click()
        everything.click()
        self.zero_fuel.assert_called_once_with()
        self.zero_all.assert_called_once_with()
        # Disarmed with the link, like every other safety control.
        self.session.estop_armed_changed.emit(False)
        self.assertFalse(fuel.isEnabled() or everything.isEnabled()
                         or window._send_button.isEnabled())

    def test_typed_setpoints_are_marked_until_they_are_sent(self):
        window = self.window
        tab = window.operation_tab
        self._readings({unit: 2.0 for unit in SELECTION})
        self.assertEqual(tab.unsent_count(), 0)
        self.assertEqual(window._send_button.text().strip(), 'Set all flows')

        card = tab._cards['A']
        card.entry.setText('3.5')
        self.assertTrue(card.has_unsent())
        self.assertEqual(card._entry_caption.text(), 'NOT SENT')
        self.assertEqual(window._send_button.text().strip(),
                         'Set all flows · 1')
        self.assertEqual(window._send_button.property('variant'), 'accent')

        # Typing the value the controller already holds is nothing to send.
        card.entry.setText('2.0')
        self.assertFalse(card.has_unsent())
        self.assertEqual(card._entry_caption.text(), 'SETPOINT')

        card.entry.setText('4')
        with patch.object(tab, '_on_setpoint'):
            card._emit_setpoint()
        self.assertFalse(card.has_unsent())
        self.assertEqual(window._send_button.text().strip(), 'Set all flows')

        # A field that is not a number has gone nowhere either.
        card.entry.setText('abc')
        self.assertTrue(card.has_unsent())
        self.assertEqual(tab.unsent_count(), 1)

    def test_set_all_flows_is_sent_by_holding_and_not_by_a_click(self):
        window = self.window
        tab = window.operation_tab
        button = window._send_button
        preview = window.send_preview
        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        tab._cards['A'].entry.setText('3.5')
        tab._cards['B'].entry.setText('oops')
        window._tabs.setCurrentWidget(window.connection_tab)

        with patch.object(tab, 'send_all') as send:
            # A click, and a press let go early, send nothing.
            button.click()
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            send.assert_not_called()
            QTest.mousePress(button, Qt.MouseButton.LeftButton)
            self.assertTrue(button.is_holding())
            # What would change is listed above the button while it is held.
            self.assertTrue(preview.isVisible())
            self.assertLessEqual(
                preview.geometry().bottom(),
                button.mapTo(window.centralWidget(), QPoint(0, 0)).y())
            words = [widget.text() for widget in preview.findChildren(QLabel)]
            self.assertIn('Setting 1 flow: keep holding', words)
            self.assertIn('3.500', words)
            self.assertIn('+1.500', words)
            # Only the line that changes, under its zone; the field that
            # is not a number is said in a line, not listed.
            self.assertEqual(words.count('→'), 1)
            self.assertIn('ZONE 1', words)
            self.assertNotIn('ZONE 2', words)
            self.assertIn('Unit A', words)
            self.assertNotIn('Unit B', words)
            self.assertIn('1 field is not a number and will not be sent.',
                          words)
            tab._cards['D'].entry.setText('1.0')
            tab._cards['G'].entry.setText('0.5')
            preview.present(tab.send_rows(), button, SendPreview.HOLDING)
            words = [widget.text() for widget in preview.findChildren(QLabel)]
            zones = [word for word in words if word.isupper() and ' ' in word
                     or word == 'PILOT']
            self.assertEqual(zones, ['ZONE 1', 'ZONE 2', 'PILOT'])
            self.assertLess(words.index('ZONE 2'), words.index('Unit D'))
            self.assertLess(words.index('Unit D'), words.index('PILOT'))
            tab._cards['D'].entry.setText('2.0')
            tab._cards['G'].entry.setText('2.0')
            preview.present(tab.send_rows(), button, SendPreview.HOLDING)
            for _ in range(20):
                if button.progress() > 0.0:
                    break
                QTest.qWait(20)
            self.assertGreater(button.progress(), 0.0)
            self.assertLess(button.progress(), 1.0)
            QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
            self.assertFalse(button.is_holding())
            self.assertEqual(button.progress(), 0.0)
            QTest.qWait(40)
            send.assert_not_called()
            self.assertIn('Hold to set 1 flow', [
                widget.text() for widget in preview.findChildren(QLabel)])

            # Sliding off the button lets go of it too.
            QTest.mousePress(button, Qt.MouseButton.LeftButton)
            QTest.mouseMove(button, QPoint(-40, -40))
            self.assertFalse(button.is_holding())
            QTest.mouseRelease(button, Qt.MouseButton.LeftButton,
                               pos=QPoint(-40, -40))

            # Held until the bar has crossed, it sends, once, and the page
            # that was showing is still the one showing.
            self.assertTrue(self._hold())
            send.assert_called_once_with()
            self.assertFalse(preview.isVisible())
            self.assertIs(window._tabs.currentWidget(), window.connection_tab)

    def _ramp_send(self, tab):
        """Hold the send across with one field changed; how it was sent."""
        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        tab._cards['A'].entry.setText('3.5')
        with patch.object(tab, 'send_all') as send, \
                patch.object(HoldButton, 'HOLD_MS', 30):
            self.assertTrue(self.window._send_button.begin_hold())
            QTest.qWait(200)
        return send

    def test_the_send_ramps_every_line_once_its_ramp_is_turned_on(self):
        window = self.window
        tab = window.operation_tab
        word = window._ramp_hint
        fuel = window._safety.buttons['ZERO FUEL']
        self.assertEqual(word.text(), 'Ramp off')
        self.assertFalse(window._ramp_options.isVisible())
        self._ramp_send(tab).assert_called_once_with()
        stops_at = fuel.mapTo(window, QPoint(0, 0))

        # The word is clicked, and a click on it is not a hold of the button.
        QTest.mouseClick(word, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(window._send_button.is_holding())
        self.assertEqual(word.text(), 'Ramp on')
        self.assertTrue(window._ramp_options.isVisible())
        self.assertEqual(fuel.mapTo(window, QPoint(0, 0)), stops_at)
        self.assertIs(qt_config.batch_ramp(qt_config.load()[0])['on'], True)
        self._ramp_send(tab).assert_called_once_with(seconds=10.0)

        # The preview says how the lines would be moved.
        window._send_button.hovered.emit(True)
        words = [widget.text()
                 for widget in window.send_preview.findChildren(QLabel)]
        self.assertIn('Hold to ramp 1 flow over 10 s', words)
        window._send_button.hovered.emit(False)

        # A figure typed over, then the unit clicked for the other mode.
        options = window._ramp_options
        options.entry.setText('25')
        options.entry.editingFinished.emit()
        self._ramp_send(tab).assert_called_once_with(seconds=25.0)
        QTest.mouseClick(options.unit, Qt.MouseButton.LeftButton)
        self.assertEqual(options.unit.text(), 'SLPM/s')
        self._ramp_send(tab).assert_called_once_with(rate=0.5)
        self.assertEqual(qt_config.batch_ramp(qt_config.load()[0]), {
            'on': True, 'mode': 'rate', 'seconds': 25.0, 'rate': 0.5})

        # Something that is not a figure leaves the one in force.
        options.entry.setText('fast')
        options.entry.editingFinished.emit()
        self.assertEqual(options.entry.text(), '0.5')

        QTest.mouseClick(word, Qt.MouseButton.LeftButton)
        self.assertEqual(word.text(), 'Ramp off')
        self._ramp_send(tab).assert_called_once_with()

    def test_a_ramped_send_reaches_the_session_past_each_units_own_ramp(self):
        window = self.window
        tab = window.operation_tab
        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        tab._cards['A'].entry.setText('3.5')
        with patch.object(self.session, 'set_role_setpoint') as set_role:
            tab.send_all(rate=0.25)
            tab.send_all()
        ramped = set_role.call_args_list[:len(SELECTION)]
        plain = set_role.call_args_list[len(SELECTION):]
        self.assertTrue(all(call.kwargs == {'rate': 0.25} for call in ramped))
        self.assertTrue(all(call.kwargs == {} for call in plain))
        # The pilot would be moved quicker than its own card would move it.
        tab._cards['G'].entry.setText('4.0')
        self.assertEqual(
            tab.lines_ramped_faster_than_protected(seconds=2.0), ['CH4'])
        self.assertEqual(
            tab.lines_ramped_faster_than_protected(seconds=60.0), [])

    def test_a_field_that_changes_during_the_hold_stops_the_send(self):
        window = self.window
        tab = window.operation_tab
        button = window._send_button
        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        tab._cards['A'].entry.setText('3.5')
        with patch.object(tab, 'send_all') as send, \
                patch.object(HoldButton, 'HOLD_MS', 60):
            self.assertTrue(button.begin_hold())
            tab._cards['C'].entry.setText('40')
            QTest.qWait(200)
            send.assert_not_called()
        words = [widget.text()
                 for widget in window.send_preview.findChildren(QLabel)]
        self.assertIn('Not sent: the fields changed', words)
        self.assertIn('40.000', words)
        self.assertIn('Nothing was sent', window._message)

    def test_holding_sends_nothing_when_every_field_already_matches(self):
        window = self.window
        tab = window.operation_tab
        self._readings({unit: 2.0 for unit in SELECTION})
        for card in tab._cards.values():
            card.entry.setText('2.0')
        with patch.object(tab, 'send_all') as send:
            self.assertFalse(self._hold())
            send.assert_not_called()
        words = [widget.text()
                 for widget in window.send_preview.findChildren(QLabel)]
        self.assertIn('Nothing to send', words)
        self.assertEqual(window._send_button.progress(), 0.0)

    def test_the_preview_shows_while_the_send_button_is_pointed_at(self):
        window = self.window
        tab = window.operation_tab
        preview = window.send_preview
        self.assertIsInstance(preview, SendPreview)
        self.assertFalse(preview.isVisible())
        self.assertTrue(preview.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self._readings({unit: 2.0 for unit in SELECTION})
        tab._cards['D'].entry.setText('6.25')
        window._send_button.hovered.emit(True)
        self.assertTrue(preview.isVisible())
        self.assertIn('6.250', [widget.text()
                                for widget in preview.findChildren(QLabel)])
        window._send_button.hovered.emit(False)
        self.assertFalse(preview.isVisible())
        # Not armed, there is nothing to hold and nothing to show.
        self.session._set_estop_armed(False)
        window._send_button.hovered.emit(True)
        self.assertFalse(preview.isVisible())

    def test_send_all_itself_still_writes_every_field_at_once(self):
        tab = self.window.operation_tab
        for card in tab._cards.values():
            card.entry.setText('1.5')
        sent = []
        for card in tab._cards.values():
            card.setpoint_requested.connect(
                lambda unit, value: sent.append((unit, value)))
        with patch.object(tab, '_on_setpoint'):
            tab.send_all()
        self.assertEqual(sorted(sent),
                         sorted((unit, 1.5) for unit in SELECTION))
        self.assertEqual(tab.unsent_count(), 0)

    # -- logging state ----------------------------------------------------
    def test_not_logging_is_loud_only_while_the_monitor_runs(self):
        window = self.window
        button = window._log_button
        self.assertEqual(button.property('state'), 'idle')
        with patch.object(self.session, 'is_monitoring', True):
            window._on_monitoring(True)
            self.assertEqual(button.property('state'), 'off')
            self.assertEqual(button.text().strip(), 'Not logging')
        kind = type(self.session)
        with patch.object(kind, 'logging_active', new=True):
            with patch.object(kind, 'log_path', new='C:/runs/run_12.csv'):
                window._on_logging(True, 'C:/runs/run_12.csv')
                self.assertEqual(button.property('state'), 'rec')
                self.assertIn('run_12.csv', button.text())
        with patch.object(window.operation_tab.logging_btn, 'click') as click:
            button.click()
        click.assert_called_once_with()

    def test_optimiser_progress_shows_in_the_status_bar(self):
        window = self.window
        self.assertTrue(window._optimiser_label.isHidden())
        window.optimiser.progress.emit('Test 5/12 · measuring 20/30 s')
        self.assertFalse(window._optimiser_label.isHidden())
        self.assertEqual(window._optimiser_label.text(),
                         'Test 5/12 · measuring 20/30 s')
        window._rebuild()
        self.assertEqual(window._optimiser_label.text(),
                         'Test 5/12 · measuring 20/30 s')
        window.optimiser.progress.emit('')
        self.assertTrue(window._optimiser_label.isHidden())

    def test_a_narrow_column_folds_temperature_under_pressure(self):
        window, tab = self.window, self.window.operation_tab
        self._readings({unit: 5.0 for unit in SELECTION})
        card = tab._cards['A']
        viewport = tab._cards_scroll.viewport()

        window.resize(2600, 900)
        self.app.processEvents()
        full = tab._cards_scroll.widget().minimumSizeHint().width()
        row = card.minimumSizeHint().width()
        self.assertGreaterEqual(viewport.width(), full)
        self.assertFalse(card.is_stacked())
        self.assertFalse(card._reading_holders['temp'].isHidden())
        self.assertTrue(card._temp_under.isHidden())

        # Squeeze the column to just under a full row: the row narrows
        # itself, and no reading and no control is given up to do it.
        sizes = tab._columns_splitter.sizes()
        spare = viewport.width() - full + 20
        tab._columns_splitter.setSizes([sizes[0] + spare, sizes[1] - spare])
        self.app.processEvents()
        self.assertLess(viewport.width(), full)
        for each in tab._cards.values():
            self.assertTrue(each.is_stacked())
        self.assertTrue(card._reading_holders['temp'].isHidden())
        self.assertFalse(card._temp_under.isHidden())
        self.assertEqual(card._temp_twin.text(),
                         card._readings['temp'].text())
        self.assertIn('21.00', card._temp_twin.text())
        self.assertFalse(card._reading_holders['pressure'].isHidden())
        self.assertFalse(card.entry.isHidden())
        self.assertEqual(card.minimumSizeHint().width(),
                         row - card.stacking_saves())

        # A later pass reaches the folded reading too.
        self.session._publish_pass(
            datetime.now(),
            {'A': {'flow': 5.0, 'sp': 5.0, 'press': 14.7, 'temp': 33.5}},
            ['A'])
        self.app.processEvents()
        self.assertIn('33.50', card._temp_twin.text())

        tab._columns_splitter.setSizes(sizes)
        self.app.processEvents()
        self.assertFalse(card.is_stacked())
        self.assertFalse(card._reading_holders['temp'].isHidden())

    def test_grid_cards_are_left_as_they_are(self):
        tab = self.window.operation_tab
        tab._set_cards_view('grid')
        self.app.processEvents()
        card = tab._cards['A']
        self.assertFalse(card.can_stack())
        card.set_stacked(True)
        self.assertFalse(card.is_stacked())
        tab._fit_cards()

    # -- motion -----------------------------------------------------------
    def test_the_tab_highlight_slides_and_the_page_does_not_wait(self):
        window = self.window
        bar = window._nav_tabs
        self.assertIsInstance(bar, motion.SlidingTabBar)
        # The sheet leaves the current tab without a block; the bar paints it.
        self.assertIn('#TitleTabs::tab:selected { background-color: '
                      'transparent; }', theme.STYLESHEET)
        with patch.object(motion, 'enabled', return_value=True):
            bar.setCurrentIndex(0)
            QTest.qWait(motion.SLIDE_MS + 80)
            bar.grab()
            bar.setCurrentIndex(2)
            # The page is the new one at once; only the block is on its way.
            self.assertEqual(window._tabs.currentIndex(), 2)
            self.assertIsNotNone(bar._pill)
            QTest.qWait(motion.SLIDE_MS + 80)
        self.assertIsNone(bar._pill)
        self.assertEqual(bar.highlight_rect().toRect(),
                         bar.tabRect(2).adjusted(2, 0, -2, 0))

    def test_a_sent_set_point_is_marked_on_the_card_and_in_the_sidebar(self):
        window = self.window
        window._tabs.setCurrentWidget(window.operation_tab)
        self._readings({unit: 2.0 for unit in SELECTION})
        card = window.operation_tab._cards['A']
        row = window.sidebar.flow_rows()['A']
        card.entry.setText('12.5')
        self.app.processEvents()
        send = window._send_button
        self.assertIsInstance(send, motion.FadeButton)
        with patch.object(motion, 'enabled', return_value=True), \
                patch.object(self.session, 'set_role_setpoint') as sent:
            card.send_typed()
            sent.assert_called_once()
            for field in (card.entry, row.entry):
                mark = field.findChild(QWidget, 'SentFlash')
                self.assertIsNotNone(mark)
                self.assertTrue(mark.isVisible())
                self.assertEqual(mark.geometry(), field.rect())
            # With nothing left unsent the send button goes back to its
            # outline: the look is changed at once and the drawing fades.
            self.assertEqual(send.property('variant'), 'plain')
            self.assertIsNotNone(send._before)
            QTest.qWait(motion.SENT_HOLD_MS + motion.SENT_FADE_MS + 150)
        self.assertIsNone(send._before)
        self.assertFalse(card.entry.findChild(QWidget, 'SentFlash').isVisible())

        # A number that cannot be sent is not marked as sent.
        card.entry.setText('abc')
        with patch.object(motion, 'enabled', return_value=True):
            card.send_typed()
        self.assertFalse(card.entry.findChild(QWidget, 'SentFlash').isVisible())

    def test_the_stops_never_fade(self):
        window = self.window
        with patch.object(motion, 'enabled', return_value=True):
            for name in ('ZERO FUEL', 'ZERO ALL'):
                button = window._safety.buttons[name]
                button.click()
                self.assertIsNone(button._before)
        self.zero_fuel.assert_called_once()
        self.zero_all.assert_called_once()

    def test_scan_and_connect_show_a_busy_mark_that_ends_as_a_tick(self):
        tab = self.window.connection_tab
        session = self.session
        self.window._tabs.setCurrentWidget(tab)
        self.app.processEvents()
        busy, done, idle = (motion.BusyMark.BUSY, motion.BusyMark.DONE,
                            motion.BusyMark.IDLE)
        with patch.object(motion, 'enabled', return_value=True), \
                patch.object(QMessageBox, 'critical'):
            # Connecting.  "Not connected" is reported as the attempt starts
            # and is not its result.
            session.is_connecting = True
            session.connecting_changed.emit(True)
            session.connection_changed.emit(False)
            self.assertEqual(tab.conn_mark.state(), busy)
            self.assertTrue(tab.conn_mark.isVisible())
            session.is_connecting = False
            session.connecting_changed.emit(False)
            session.connection_changed.emit(True)
            self.assertEqual(tab.conn_mark.state(), done)

            # An attempt that fails takes the mark away with no tick.
            session.is_connecting = True
            session.connecting_changed.emit(True)
            session.connection_changed.emit(False)
            session.is_connecting = False
            session.connecting_changed.emit(False)
            session.connection_changed.emit(False)
            self.assertEqual(tab.conn_mark.state(), idle)
            # So does one that could not be started at all.
            session.is_connecting = True
            session.connecting_changed.emit(True)
            session.is_connecting = False
            session.connecting_changed.emit(False)
            session.failed.emit('Connection failed', 'no port')
            self.assertEqual(tab.conn_mark.state(), idle)

            # Scanning.
            session.scan_started.emit()
            self.assertEqual(tab.scan_mark.state(), busy)
            session.scan_finished.emit(None)
            self.assertEqual(tab.scan_mark.state(), idle)
            session.scan_started.emit()
            found = SimpleNamespace(unit='A', gas='NH3', flow=0.0,
                                    gas_table={}, raw='')
            with patch.object(tab, '_populate_rows'):
                session.scan_finished.emit(SimpleNamespace(
                    controllers=[found], error='', port='COM1',
                    baudrate=57600))
            self.assertEqual(tab.scan_mark.state(), done)
            # A scan that found nothing has not succeeded.
            session.scan_started.emit()
            with patch.object(tab, '_populate_rows'):
                session.scan_finished.emit(SimpleNamespace(
                    controllers=[], error='', port='COM1', baudrate=57600))
            self.assertEqual(tab.scan_mark.state(), idle)

    def test_menus_and_dialogs_fade_in(self):
        window = self.window
        with patch.object(motion, 'enabled', return_value=True):
            menu = window.appearance_menu()
            menu.aboutToShow.emit()
            self.assertLess(menu.windowOpacity(), 0.2)
            QTest.qWait(motion.SWAP_MS + 100)
            self.assertEqual(menu.windowOpacity(), 1.0)
            dialog = qt_shortcuts.ShortcutsDialog(window.keys(), window)
            dialog.show()
            self.assertLess(dialog.windowOpacity(), 0.2)
            QTest.qWait(motion.SWAP_MS + 100)
            self.assertEqual(dialog.windowOpacity(), 1.0)
            dialog.close()


if __name__ == '__main__':
    unittest.main()
