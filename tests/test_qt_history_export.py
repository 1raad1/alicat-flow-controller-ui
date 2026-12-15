"""History export UI state across file selection, rebuilds and shutdown."""

import os
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from flow_controller.core.session import FlowSession
from flow_controller.ui import qt_toast
from flow_controller.ui.qt_logging_tab import EXPORT_TOAST, LoggingTab
from flow_controller.ui.qt_main_window import MainWindow


class DeferredExporter(QObject):
    active_changed = Signal(bool)
    completed = Signal(str, int)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.active = False
        self.cancelling = False
        self.active_path = None
        self.active_samples = 0
        self.jobs = []
        self.can_shutdown = True
        self.cancel_requested = False

    def start(self, snapshot, path):
        self.jobs.append((snapshot, path))
        self.active = True
        self.cancelling = False
        self.active_path = Path(path)
        self.active_samples = len(snapshot.times)
        self.active_changed.emit(True)
        return True

    def shutdown(self):
        return self.can_shutdown

    def cancel(self):
        self.cancel_requested = True
        if self.active:
            self.cancelling = True
        return self.active


class HistoryExportUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(self.session.shutdown)
        self.exporter = DeferredExporter()
        self.session.history_export = self.exporter
        self.session.history.set_units(['A'])
        self.session.history.push(1, datetime(2026, 9, 7), {'A': {'flow': 2.0}})

    def test_cancelled_file_dialog_does_not_prepare_or_start_export(self):
        tab = LoggingTab(self.session)
        self.addCleanup(tab.close)
        with (patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                    return_value=('', '')),
              patch.object(self.session.history, 'export_snapshot') as snapshot):
            tab._export()
        snapshot.assert_not_called()
        self.assertEqual(self.exporter.jobs, [])

    def test_export_snapshot_and_busy_state_survive_widget_rebuild(self):
        window = MainWindow(self.session)
        self.addCleanup(window.close)
        with patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                   return_value=('history.csv', 'CSV (*.csv)')):
            window.logging_tab._export()
        snapshot, path = self.exporter.jobs[0]
        self.assertEqual(path, Path('history.csv'))
        self.assertFalse(window.logging_tab._export_button.isEnabled())
        # One toast for the export, with the way to stop it.
        busy = window.toasts.toast(EXPORT_TOAST)
        self.assertEqual(busy.kind, qt_toast.BUSY)
        self.assertEqual(busy.detail.full_text(), '1 sample · history.csv')
        self.assertEqual(busy.button.text(), 'Cancel')
        self.session.history.clear()
        self.assertEqual(list(snapshot.iter_rows())[0][1], 2.0)

        stack = window.toasts
        window._rebuild()
        self.assertFalse(window.logging_tab._export_button.isEnabled())
        # The rebuild made a new stack, and the toast is back on it with detail.
        self.assertIsNot(window.toasts, stack)
        restored = window.toasts.toast(EXPORT_TOAST)
        self.assertEqual(restored.kind, qt_toast.BUSY)
        self.assertEqual(restored.detail.full_text(), '1 sample · history.csv')
        self.assertEqual(restored.toolTip(), 'history.csv')
        window.logging_tab._export()
        self.assertEqual(len(self.exporter.jobs), 1)
        self.exporter.active = False
        self.exporter.active_changed.emit(False)
        self.exporter.completed.emit('history.csv', 1)
        self.assertTrue(window.logging_tab._export_button.isEnabled())
        # The same toast now says it is done; no second one arrived.
        done = window.toasts.toast(EXPORT_TOAST)
        self.assertEqual(window.toasts.toasts(), [done])
        self.assertEqual(done.kind, qt_toast.OK)
        self.assertEqual(done.title.full_text(), 'Exported 1 sample')
        self.assertEqual(done.detail.full_text(), 'history.csv')
        self.assertEqual(done.button.text(), 'Open folder')

    def test_a_failed_export_is_a_toast_and_a_line_in_the_status_bar(self):
        window = MainWindow(self.session)
        self.addCleanup(window.close)
        with patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                   return_value=('history.csv', 'CSV (*.csv)')):
            window.logging_tab._export()
        self.exporter.active = False
        self.exporter.active_changed.emit(False)
        self.exporter.failed.emit('the file is open in Excel')
        failed = window.toasts.toast(EXPORT_TOAST)
        self.assertEqual(failed.kind, qt_toast.ERROR)
        self.assertEqual(failed.detail.full_text(), 'the file is open in Excel')
        self.assertEqual(window._message,
                         'Export failed: the file is open in Excel')

    def test_cancel_on_the_toast_asks_the_worker_to_stop(self):
        window = MainWindow(self.session)
        self.addCleanup(window.close)
        with patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                   return_value=('history.csv', 'CSV (*.csv)')):
            window.logging_tab._export()
        toast = window.toasts.toast(EXPORT_TOAST)
        toast.button.click()
        self.assertTrue(self.exporter.cancel_requested)
        # Still there, still busy, and with nothing left to press.
        self.assertIs(window.toasts.toast(EXPORT_TOAST), toast)
        self.assertEqual(toast.title.full_text(), 'Cancelling export')
        self.assertTrue(toast.button.isHidden())
        self.assertFalse(
            window.logging_tab._cancel_export_button.isEnabled())
        # Rebuilding while cancelling keeps the cancelling state rather than
        # offering Cancel again.
        window._rebuild()
        restored = window.toasts.toast(EXPORT_TOAST)
        self.assertEqual(restored.kind, qt_toast.BUSY)
        self.assertEqual(restored.title.full_text(), 'Cancelling export')
        self.assertTrue(restored.button.isHidden())
        self.assertFalse(window.logging_tab._cancel_export_button.isEnabled())
        self.assertEqual(window.logging_tab._cancel_export_button.text(), 'Cancelling…')
        self.exporter.active = False
        self.exporter.cancelling = False
        self.exporter.active_changed.emit(False)
        self.exporter.cancelled.emit()
        self.assertEqual(restored.kind, qt_toast.INFO)
        self.assertEqual(restored.title.full_text(), 'Export cancelled')

    def test_synchronous_export_start_failure_posts_error_toast(self):
        window = MainWindow(self.session)
        self.addCleanup(window.close)
        with (patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                    return_value=('history.csv', 'CSV (*.csv)')),
              patch.object(self.exporter, 'start', side_effect=OSError('disk full'))):
            window.logging_tab._export()
        failed = window.toasts.toast(EXPORT_TOAST)
        self.assertEqual(failed.kind, qt_toast.ERROR)
        self.assertEqual(failed.detail.full_text(), 'disk full')
        self.assertEqual(window._message, 'Export failed: disk full')

    def test_clear_during_file_dialog_does_not_start_empty_export(self):
        tab = LoggingTab(self.session)
        self.addCleanup(tab.close)

        def select_file(*_args):
            self.session.history.clear()
            return 'history.csv', 'CSV (*.csv)'

        with patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                   side_effect=select_file):
            tab._export()
        self.assertEqual(self.exporter.jobs, [])

    def test_cancel_control_keeps_export_disabled_until_worker_finishes(self):
        tab = LoggingTab(self.session)
        self.addCleanup(tab.close)
        with patch('flow_controller.ui.qt_logging_tab.QFileDialog.getSaveFileName',
                   return_value=('history', 'Excel workbook (*.xlsx)')):
            tab._export()
        self.assertEqual(self.exporter.jobs[0][1], Path('history.xlsx'))
        tab._cancel_export_button.click()
        self.assertTrue(self.exporter.cancel_requested)
        self.assertFalse(tab._export_button.isEnabled())
        self.assertFalse(tab._cancel_export_button.isEnabled())
        self.exporter.active = False
        self.exporter.active_changed.emit(False)
        self.exporter.cancelled.emit()
        self.assertTrue(tab._export_button.isEnabled())
        self.assertTrue(tab._cancel_export_button.isHidden())

    def test_close_defers_session_shutdown_until_export_worker_stops(self):
        window = MainWindow(self.session)
        self.addCleanup(window.close)
        self.exporter.can_shutdown = False
        event = QCloseEvent()
        try:
            with patch.object(self.session.experiment_plans, 'shutdown') as plans:
                window.closeEvent(event)
                plans.assert_not_called()
            self.assertFalse(event.isAccepted())
        finally:
            self.exporter.can_shutdown = True


if __name__ == '__main__':
    unittest.main()
