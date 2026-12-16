"""Regression checks for the persistent Qt controls and appearance settings."""

from __future__ import annotations

import os
import math
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox, QWidget

from flow_controller.core.combustion_prefs import (GEOMETRY_AREA,
                                                   SCOPE_STAGE2)
from flow_controller.core.session import (FlowSession, MODE_STAGED,
                                          MODE_STANDARD)
from flow_controller.core.sequence import Sequence
from flow_controller.domain.models import ControllerInfo, DiscoveryResult
from flow_controller.ui import qt_config
from flow_controller.ui.qt_main_window import MainWindow
from flow_controller.ui.qt_connection_tab import ConnectionTab, GasTableDialog
from flow_controller.ui.qt_operation_tab import (
    OperationTab, SafetyBar, _area_from_diameter, _sequence_stem,
)
from flow_controller.ui.qt_widgets import Card


class _SafetySession(QObject):
    estop_armed_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.estop_armed = True
        self.zero_fuel_calls = 0
        self.zero_all_calls = 0

    def zero_fuel(self):
        self.zero_fuel_calls += 1

    def zero_all(self):
        self.zero_all_calls += 1


class QtUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Clicking a controller's ramp spinner persists its value. Keep UI
        # tests out of the installed rig's preferences, even without a runner.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        preferences = patch.dict(os.environ, {
            'FLOW_CONTROLLER_CONNECTION_PREFS': str(Path(directory.name) / 'connection.json'),
            'FLOW_CONTROLLER_UNIT_PREFS': str(Path(directory.name) / 'units.json'),
            'FLOW_CONTROLLER_COMBUSTION_PREFS': str(Path(directory.name) / 'combustion.json'),
        })
        preferences.start()
        self.addCleanup(preferences.stop)

    def test_connected_badge_counts_assigned_controllers(self):
        session = SimpleNamespace(
            assigned_units=lambda: ['A', 'B'], controller_instances={},
            port='COM7', baudrate=57600)

        class Harness:
            def __init__(self):
                self.session = session
                self.link = None

            def _set_link(self, kind, text):
                self.link = kind, text

            def _settle_pending_theme(self):
                pass

        harness = Harness()
        MainWindow._on_connection(harness, True)
        self.assertEqual(
            harness.link,
            ('ok', '2 controllers · COM7 · 57600 baud'))

    def test_com_port_is_a_populated_non_editable_dropdown(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(session.shutdown)
        session.port = 'COM9'
        with patch('flow_controller.core.session.serial.tools.list_ports.comports',
                   return_value=[SimpleNamespace(device='COM7'), SimpleNamespace(device='COM9')]):
            tab = ConnectionTab(session)
        self.addCleanup(tab.close)
        combo = tab.port_combo
        self.assertFalse(combo.isEditable())
        self.assertIsNone(combo.lineEdit())
        self.assertEqual([combo.itemText(i) for i in range(combo.count())], ['COM7', 'COM9'])
        self.assertEqual(tab._port(), 'COM9')

        combo.setCurrentIndex(0)
        tab._on_ports(['COM9', 'COM7'])
        self.assertEqual(tab._port(), 'COM7')
        tab._on_ports(['COM11'])
        self.assertEqual(tab._port(), 'COM11')
        tab._on_ports([])
        self.assertEqual(tab._port(), '')
        self.assertEqual(combo.placeholderText(), 'No COM ports found')

    def test_connect_requires_gas_tables_from_the_selected_bus(self):
        worker = SimpleNamespace(shutdown=lambda: None, submit=Mock())
        session = FlowSession(worker=worker)
        self.addCleanup(session.shutdown)
        session.selection = {'A': ('Air', 'General')}
        session.last_scan = DiscoveryResult(
            [ControllerInfo('A', {'gas': 'Air'}, {0: 'Air'})],
            port='COM7', baudrate=57600)
        failures = []
        session.failed.connect(lambda title, message: failures.append((title, message)))
        for port, baudrate in (('COM9', 57600), ('COM7', 19200)):
            with self.subTest(port=port, baudrate=baudrate):
                self.assertFalse(session.connect_all(port, baudrate, accept_no_autocalc=True))
        worker.submit.assert_not_called()
        self.assertEqual([title for title, _ in failures], ['Scan required', 'Scan required'])

    def test_connection_retry_progress_stays_disabled_and_resets_on_completion(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(session.shutdown)
        with patch('flow_controller.core.session.serial.tools.list_ports.comports',
                   return_value=[SimpleNamespace(device='COM_TEST')]):
            tab = ConnectionTab(session)
        self.addCleanup(tab.close)

        session.is_connecting = True
        session.connecting_changed.emit(True)
        self.assertEqual(tab.connect_btn.text(), 'Connecting…')
        self.assertFalse(tab.connect_btn.isEnabled())

        session.connection_progress.emit('Waiting for COM_TEST…')
        self.assertEqual(tab.connect_btn.text(), 'Waiting for COM_TEST…')
        self.assertFalse(tab.connect_btn.isEnabled())
        self.assertFalse(tab.scan_btn.isEnabled())

        session.is_connecting = False
        session.connecting_changed.emit(False)
        self.assertEqual(tab.connect_btn.text(), 'Connect Selected')
        self.assertTrue(tab.connect_btn.isEnabled())
        session.connection_progress.emit('Waiting for COM_TEST…')
        self.assertEqual(tab.connect_btn.text(), 'Connect Selected')

    def test_a_gas_table_re_read_in_the_dialog_is_the_one_connect_uses(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(session.shutdown)
        with patch('flow_controller.core.session.serial.tools.list_ports.comports',
                   return_value=[SimpleNamespace(device='COM_TEST')]):
            tab = ConnectionTab(session)
        self.addCleanup(tab.close)
        # The scan found the unit on Air and read no gas table from it.
        scanned = ControllerInfo('A', {'gas': 'Air', 'mass_flow': 0.0}, {})
        result = DiscoveryResult([scanned], port='COM_TEST', baudrate=19200)
        session.last_scan = result
        session.scan_finished.emit(result)
        self.assertEqual(
            session._cached_gas_indexes({'A': 'H2'}), {})

        def reread_and_pick(dialog):
            # What "Re-read device" brings back.
            future = Future()
            future.set_result({0: 'Air', 6: 'H2'})
            dialog._on_table(future)
            dialog._manual.setText('H2')
            dialog._accept()
            return dialog.result()

        with patch.object(GasTableDialog, 'exec', new=reread_and_pick):
            tab._open_gas_dialog('A')

        self.assertEqual(tab._rows['A'].gas(), 'H2')
        self.assertEqual(session._cached_gas_indexes({'A': 'H2'}), {'A': 6})

    def test_connecting_starts_the_readings_and_disconnecting_stops_them(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(session.shutdown)
        jobs = []

        def submit(coroutine, callback=None):
            jobs.append(coroutine)
            self.addCleanup(coroutine.close)
            return Future()

        session._submit = submit
        with patch('flow_controller.core.session.serial.tools.list_ports.comports',
                   return_value=[SimpleNamespace(device='COM_TEST')]):
            tab = ConnectionTab(session)
        self.addCleanup(tab.close)

        # One button to begin with, and no separate switch for the monitor.
        self.assertFalse(hasattr(tab, 'monitor_btn'))
        self.assertFalse(tab.connect_btn.isHidden())
        self.assertTrue(tab.disconnect_btn.isHidden())
        self.assertTrue(tab.reconnect_btn.isHidden())

        session.port = 'COM_TEST'
        session.selection = {'A': ('Air', 'General')}
        session._rebuild_assignments()
        session._finish_connect(
            SimpleNamespace(result=lambda: ({'A': {'gas': 'Air'}}, {})))
        self.assertTrue(session.controllers_connected)
        self.assertTrue(session.is_monitoring)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(tab.connect_btn.isHidden())
        self.assertFalse(tab.disconnect_btn.isHidden())
        self.assertFalse(tab.reconnect_btn.isHidden())
        self.assertEqual(tab.conn_status.text(), 'Connected')

        # Stopped from elsewhere, the connection says it is reading nothing.
        session.stop_monitoring()
        self.assertEqual(tab.conn_status.text(),
                         'Connected — readings stopped')
        session.is_monitoring = True
        session.monitoring_changed.emit(True)
        self.assertEqual(tab.conn_status.text(), 'Connected')

        tab.disconnect_btn.click()
        session._monitor_future.set_result(None)
        self.assertFalse(session.is_monitoring)
        self.assertFalse(session.controllers_connected)
        self.assertEqual(tab.conn_status.text(), 'Not connected')
        self.assertFalse(tab.connect_btn.isHidden())
        self.assertTrue(tab.disconnect_btn.isHidden())
        self.assertTrue(tab.reconnect_btn.isHidden())

    def test_top_bar_owns_batch_and_zero_actions(self):
        session = _SafetySession()
        sent = []
        bar = SafetyBar(session, lambda: sent.append(True))

        self.assertEqual(
            list(bar.buttons), ['SET ALL FLOWS', 'ZERO FUEL', 'ZERO ALL'])
        # The send has to be held; a click on it does nothing.
        send = bar.buttons['SET ALL FLOWS']
        send.click()
        self.assertEqual(sent, [])
        with patch.object(type(send), 'HOLD_MS', 20):
            self.assertTrue(send.begin_hold())
            for _ in range(80):
                if not send.is_holding():
                    break
                QTest.qWait(25)
        self.assertEqual(sent, [True])
        self.assertFalse(send.is_holding())
        bar.buttons['ZERO FUEL'].click()
        bar.buttons['ZERO ALL'].click()
        self.assertEqual(sent, [True])
        self.assertEqual(session.zero_fuel_calls, 1)
        self.assertEqual(session.zero_all_calls, 1)

        session.estop_armed_changed.emit(False)
        self.assertTrue(all(not button.isEnabled()
                            for button in bar.buttons.values()))

    def test_the_interface_uses_the_system_face_by_default(self):
        config = qt_config.defaults()
        self.assertEqual(config['font']['ui_family'], 'Segoe UI Variable Text')
        self.assertEqual(config['font']['mono_family'], 'Cascadia Mono')

    def test_standard_is_the_startup_default_and_connection_keeps_it(self):
        worker = SimpleNamespace(shutdown=lambda: None)
        session = FlowSession(worker=worker)
        self.assertEqual(session.operating_mode, MODE_STANDARD)

        session.selection = {
            'A': ('NH3', 'Zone 1'), 'B': ('H2', 'Zone 1'),
            'C': ('Air', 'Zone 1'), 'D': ('NH3', 'Zone 2'),
            'E': ('H2', 'Zone 2'), 'F': ('Air', 'Zone 2'),
            'G': ('CH4', 'Pilot'),
        }
        session._rebuild_assignments()
        session.autocalc_available = True
        confirmed = {
            unit: {'gas': gas} for unit, (gas, _zone)
            in session.selection.items()
        }
        session._finish_connect(
            SimpleNamespace(result=lambda: (confirmed, {})))

        self.assertEqual(session.operating_mode, MODE_STANDARD)
        self.assertTrue(session.set_operating_mode(MODE_STAGED))
        self.assertEqual(session.operating_mode, MODE_STAGED)
        session.shutdown()

    def test_staged_combustion_is_grouped_by_pilot_and_stage(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        tab = OperationTab(session)
        self.assertFalse(hasattr(tab, '_ignition_card'))
        # Saved sequences are listed once, in the window's sidebar.
        self.assertFalse(hasattr(tab, '_sequence_card'))
        self.assertFalse(hasattr(tab, 'saved_list'))
        self.assertFalse(hasattr(tab, '_experiment_plan_card'))
        sizes = tab._columns_splitter.sizes()
        self.assertGreaterEqual(sizes[0] / sum(sizes), 0.39)

        groups = tab._combustion_card.findChildren(
            QWidget, 'CombustionStageCard')
        self.assertEqual(len(groups), 3)
        titles = tab._combustion_card.findChildren(
            QWidget, 'CombustionGroupTitle')
        self.assertEqual([title.text() for title in titles[:3]],
                         ['PILOT', 'STAGE 1', 'STAGE 2'])
        self.assertEqual(
            tab._combustion_card._title_label.text(), 'Combustion — Staged')
        subtitles = tab._combustion_card.findChildren(
            QWidget, 'CombustionGroupSubtitle')
        subtitle_text = [subtitle.text() for subtitle in subtitles]
        self.assertEqual(
            subtitle_text, ['SHARE OF STAGE 1 FUEL', 'PILOT INCLUDED'])
        self.assertNotIn('RICH', ' '.join(subtitle_text))
        self.assertNotIn('LEAN', ' '.join(subtitle_text))
        self.assertEqual(set(tab._combustion), {
            'pilot_split', 'phi1', 'vel1', 'power1',
            'phi2', 'vel2', 'power2',
        })
        self.assertEqual(set(tab._combustion_std), {'phi', 'vel', 'power'})
        self.assertEqual(len(tab.findChildren(
            QWidget, 'CombustionGeometryInput')), 3)
        self.assertEqual(len(tab.findChildren(
            QWidget, 'CombustionGeometryMode')), 3)
        self.assertEqual(len(tab.findChildren(
            QWidget, 'CombustionInletCountInput')), 1)
        self.assertEqual(len(tab.findChildren(QWidget, 'CardMenuButton')), 2)
        self.assertTrue(all(not menu.isVisible()
                            for menu in tab._combustion_menus))
        session.combustion_prefs['stage1_mm'] = 20.0
        session.combustion_prefs['stage2_mm'] = 20.0
        session.combustion_prefs['stage1_geometry'] = 'diameter'
        session.combustion_prefs['stage2_geometry'] = 'diameter'
        session.combustion_prefs['stage2_inlets'] = 4
        tab._apply_combustion_prefs()
        self.assertIn('314.2',
                      tab._combustion_area_labels['stage1'][0].text())
        self.assertIn('1257',
                      tab._combustion_area_labels['stage2'][0].text())
        self.assertAlmostEqual(
            session.combustion_effective_diameter(SCOPE_STAGE2), 40.0)
        session.combustion_prefs['stage2_geometry'] = GEOMETRY_AREA
        session.combustion_prefs['stage2_area_mm2'] = 400.0
        tab._apply_combustion_prefs()
        self.assertIn('1600',
                      tab._combustion_area_labels['stage2'][0].text())
        self.assertAlmostEqual(
            session.combustion_effective_diameter(SCOPE_STAGE2),
            math.sqrt(4.0 * 1600.0 / math.pi))
        tab._refresh_combustion_staged({}, flows={
            'h2_pilot': 1.0, 'ch4_stage1': 2.0,
            'nh3_rich': 7.0, 'h2_rich': 2.0,
        })
        self.assertEqual(tab._combustion['pilot_split'].value.text(), '8.3')
        self.assertTrue(tab._combustion_card.isHidden())

        session.set_operating_mode(MODE_STAGED)
        self.assertFalse(tab._combustion_card.isHidden())
        tab.close()
        session.shutdown()

    def test_controller_cards_toggle_between_list_and_grid(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        session.selection = {
            'A': ('NH3', 'Zone 1'),
            'B': ('Air', 'Zone 1'),
            'C': ('H2', 'Zone 1'),
        }
        session._rebuild_assignments()
        tab = OperationTab(session)

        self.assertEqual(tab._cards_view, 'list')
        self.assertTrue(tab._cards_view_buttons['list'].isChecked())
        self.assertTrue(all(not card._compact
                            for card in tab._cards.values()))
        self.assertTrue(all(not card.settings_button.isHidden()
                            for card in tab._cards.values()))
        self.assertTrue(all(not card.settings_menu.isVisible()
                            for card in tab._cards.values()))
        self.assertTrue(all(card.settings_menu.isAncestorOf(card.scale_spin)
                            and card.settings_menu.isAncestorOf(card.max_flow_spin)
                            and card.settings_menu.isAncestorOf(card.ramp_spin)
                            for card in tab._cards.values()))
        self.assertTrue(all(card.ramp_off_btn.isChecked()
                            for card in tab._cards.values()))
        card = tab._cards['A']
        self.assertTrue(card.ramp_spin.isEnabled())
        card.settings_button.click()
        self.app.processEvents()
        QTest.mouseClick(
            card.ramp_spin, Qt.MouseButton.LeftButton,
            pos=QPoint(card.ramp_spin.width() - 3,
                       card.ramp_spin.height() // 4))
        self.app.processEvents()
        self.assertTrue(card.settings_menu.isVisible())
        card.settings_menu.close()
        tab._cards['A'].entry.setText('1.25')

        tab._cards_view_buttons['grid'].click()

        self.assertEqual(tab._cards_view, 'grid')
        self.assertEqual(session.controller_cards_view, 'grid')
        self.assertTrue(tab._cards_view_buttons['grid'].isChecked())
        self.assertFalse(tab._cards_view_buttons['list'].isChecked())
        self.assertTrue(all(card._compact for card in tab._cards.values()))
        self.assertEqual(tab._cards['A'].entry.text(), '1.25')
        positions = {}
        for unit, card in tab._cards.items():
            index = tab._cards_layout.indexOf(card)
            row_number, column, _row_span, _column_span = (
                tab._cards_layout.getItemPosition(index))
            positions[unit] = row_number, column
        occupied_rows = {}
        for row_number, column in positions.values():
            occupied_rows.setdefault(row_number, set()).add(column)
        self.assertEqual(sorted(map(len, occupied_rows.values())), [1, 2])
        self.assertIn({0, 1}, occupied_rows.values())

        tab._cards_view_buttons['list'].click()
        self.assertTrue(all(not card._compact
                            for card in tab._cards.values()))
        tab.close()
        session.shutdown()

    def test_the_optimiser_has_its_own_page(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        window = MainWindow(session)
        self.assertIs(window.optimiser_pane, window.optimiser_tab.pane)
        self.assertEqual(window._tabs.indexOf(window.optimiser_tab), 5)
        self.assertEqual(window._nav_tabs.tabText(3), 'NO Analyser')
        self.assertEqual(window._nav_tabs.tabText(5), 'Bayesian Optimiser')
        self.assertFalse(window.operation_tab.isAncestorOf(window.optimiser_pane))
        self.assertFalse(hasattr(window.operation_tab, 'optimiser_pane'))
        self.assertFalse(hasattr(window, 'agent_manager'))
        self.assertFalse(hasattr(window, 'agent_gateway'))
        self.assertFalse(window.optimiser_pane.ask_button.isEnabled())
        window.close()
        self.app.processEvents()

    def test_window_waits_for_optimiser_worker_before_closing(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        window = MainWindow(session)
        window.optimiser.shutdown = Mock(return_value=False)
        event = Mock()

        with patch.object(QMessageBox, 'critical') as warning:
            window.closeEvent(event)

        event.ignore.assert_called_once_with()
        warning.assert_called_once()
        window.optimiser.shutdown = Mock(return_value=True)
        window.close()
        self.app.processEvents()

    def test_inlet_area_is_calculated_from_the_diameter(self):
        self.assertAlmostEqual(_area_from_diameter(20.0), math.pi * 100.0)
        self.assertIsNone(_area_from_diameter(None))

    def test_saved_sequence_rename_updates_file_metadata_and_open_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            original = Sequence(name='old name', notes='saved').save(
                folder / 'old name.fcseq.json')
            session = FlowSession(
                worker=SimpleNamespace(shutdown=lambda: None))
            session.sequence_dir = folder
            session.sequence = Sequence.load(original)
            session.sequence.notes = 'unsaved panel edit'
            tab = OperationTab(session)

            self.assertTrue(tab._rename_saved_to(original, 'new name'))
            destination = folder / 'new name.fcseq.json'
            self.assertFalse(original.exists())
            self.assertTrue(destination.exists())
            self.assertEqual(Sequence.load(destination).name, 'new name')
            self.assertEqual(session.sequence.name, 'new name')
            self.assertEqual(session.sequence.path, destination)
            self.assertEqual(session.sequence.notes, 'unsaved panel edit')
            self.assertEqual(tab.saved_paths(), [str(destination)])

            Sequence(name='already there').save(
                folder / 'already there.fcseq.json')
            self.assertFalse(
                tab._rename_saved_to(destination, 'already there'))
            self.assertTrue(destination.exists())

            tab.close()
            session.shutdown()

    def test_saved_sequence_names_reject_unsafe_filenames(self):
        self.assertEqual(_sequence_stem('  useful run.fcseq.json  '),
                         'useful run')
        for name in ('', 'bad/name', 'CON', 'trailing.'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    _sequence_stem(name)


if __name__ == '__main__':
    unittest.main()
