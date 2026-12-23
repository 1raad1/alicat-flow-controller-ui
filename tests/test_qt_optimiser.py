"""Offscreen Qt tests with fake telemetry and no serial worker."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import time
import uuid
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QMessageBox

from flow_controller.core.session import FlowSession, MODE_STAGED
from flow_controller.core.optimiser_controller import OptimiserController
from flow_controller.domain.bayesian import SearchConfig
from flow_controller.ui.qt_main_window import MainWindow
from flow_controller.domain.response_maps import predict_slice
from flow_controller.ui.qt_optimiser import (ExperimentDialog, OptimiserPane, SLICE_POINTS,
                                                _TargetRow)
from flow_controller.ui.qt_operation_tab import OperationTab
from flow_controller.core.optimisation import Experiment
from mexa_bridge.protocol import simulated_cycle
from mexa_bridge.records import ReceivedSample, make_packet


class QtOptimiserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        preferences = patch.dict(os.environ, {
            "FLOW_CONTROLLER_UNIT_PREFS": str(Path(self.directory.name) / "units.json"),
            "FLOW_CONTROLLER_COMBUSTION_PREFS": str(Path(self.directory.name) / "combustion.json"),
        })
        preferences.start()
        self.addCleanup(preferences.stop)
        self.session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.session.unit_prefs = {}
        self.session.selection = {"A": ("NH3", "Zone 1"), "B": ("H2", "Zone 1"),
                                  "C": ("Air", "Zone 1"), "D": ("Air", "Zone 2"),
                                  "P": ("CH4", "Pilot")}
        self.session._rebuild_assignments()
        self.session.set_operating_mode(MODE_STAGED)
        self.session.is_monitoring = True
        self.session.controllers_connected = True
        self.session.poll_interval_s = 1
        self.controller = OptimiserController(self.session)
        self.settings = SearchConfig(10, ((.15, .65), (1.05, 1.6), (.5, .85)),
                                     initial_points=4, window_seconds=5)
        self.controller.create(Path(self.directory.name) / "test.fcbo.json", self.settings)
        self.controller.experiment.add_trial({"point": [.3, 1.2, .7], "method": "test"})
        self.targets = self.settings.targets([.3, 1.2, .7])
        self.clock = datetime(2026, 8, 27, 12)
        self.datetime_patch = patch("flow_controller.core.optimiser_controller.datetime")
        self.mock_time = self.datetime_patch.start()
        self.mock_time.now.side_effect = lambda: self.clock
        self.addCleanup(self.datetime_patch.stop)
        self.addCleanup(self.cleanup_session)
        self.publish(0)

    def cleanup_session(self):
        self.controller.shutdown()
        self.session.is_monitoring = False
        self.session.controllers_connected = False
        self.session.shutdown()

    def publish(self, seconds, overrides=None):
        self.clock = datetime(2026, 8, 27, 12) + timedelta(seconds=seconds)
        samples = {}
        for role, unit in self.session.assignments.items():
            if unit:
                value = self.targets.get(role, 0)
                samples[unit] = {"flow": value, "sp": value}
        samples.update(overrides or {})
        self.session._publish_pass(self.clock, samples, list(samples))

    def test_prepare_populates_ui_but_never_queues_commands(self):
        tab = OperationTab(self.session, optimiser=self.controller)
        self.addCleanup(tab.close)
        self.controller.prepare_targets()
        self.assertTrue(self.session.setpoint_queue.empty())
        for unit, card in tab._cards.items():
            target = self.targets.get(tab._card_keys[unit], 0)
            self.assertEqual(card.entry.text(), f"{target:.2f}")
        self.assertEqual(float(tab._cards["P"].entry.text()), 0)

    def test_new_experiment_initial_points_follow_active_dimensions(self):
        dialog = ExperimentDialog()
        self.addCleanup(dialog.close)
        initial = dialog.entries["initial"]
        power = dialog.optional["power_kw"][0]
        split = dialog.optional["split_rich"][0]
        self.assertEqual(initial.text(), "6")
        for check, enabled, expected in (
                (power, True, "8"), (split, True, "10"),
                (power, False, "8"), (split, False, "6")):
            check.setChecked(enabled)
            self.assertEqual(initial.text(), expected)
        initial.setText("16")
        for check, enabled in ((split, True), (power, True), (split, False), (power, False)):
            check.setChecked(enabled)
            self.assertEqual(initial.text(), "16")

    def test_search_buttons_swap_the_fixed_value_for_bounds(self):
        dialog = ExperimentDialog(inlet_area_mm2=1963.5)
        self.addCleanup(dialog.close)
        form = dialog.settings_form
        for key, fixed in (("power_kw", "power"), ("split_rich", "split")):
            toggle, pair, _scale = dialog.optional[key]
            for searched in (False, True, False):
                with self.subTest(variable=key, searched=searched):
                    self.assertEqual(toggle.isChecked(), searched)
                    self.assertEqual(form.isRowVisible(dialog.entries[fixed]), not searched)
                    self.assertEqual([entry.isHidden() for entry in pair], [not searched] * 2)
                    self.assertEqual(toggle.property("variant"), "chosen" if searched else "")
                toggle.click()
            toggle.click()
        velocity, pair, _scale = dialog.optional["bulk_velocity"]
        area = dialog.entries["inlet_area"]
        self.assertTrue(area.isHidden() and dialog.area_label.isHidden())
        velocity.click()
        self.assertFalse(area.isHidden() or dialog.area_label.isHidden())
        self.assertEqual([entry.isHidden() for entry in pair], [False, False])
        # Thermal input is calculated from the velocity, so it is neither fixed nor searched.
        self.assertFalse(form.isRowVisible(dialog.entries["power"]))
        self.assertFalse(dialog.optional["power_kw"][0].isEnabled())
        velocity.click()
        self.assertTrue(area.isHidden())
        self.assertTrue(form.isRowVisible(dialog.entries["power"]))

    def test_config_seeded_dialog_preserves_initial_points_and_optional_dimensions(self):
        for count in (6, 16):
            with self.subTest(initial_points=count):
                settings = SearchConfig(
                    10, ((.15, .65), (1.05, 1.6), (.5, .85), (8, 12), (.75, 1.0)),
                    initial_points=count, optimise_power=True, optimise_split=True)
                dialog = ExperimentDialog(settings)
                self.addCleanup(dialog.close)
                self.assertEqual(dialog.entries["initial"].text(), str(count))
                for key in ("power_kw", "split_rich"):
                    self.assertTrue(dialog.optional[key][0].isChecked())

    def test_new_experiment_dialog_adds_power_and_split_dimensions(self):
        dialog = ExperimentDialog(self.session.autocalc_request)
        self.addCleanup(dialog.close)
        for pair, values in zip(dialog.bounds, ((15, 65), (1.05, 1.6), (.5, .85))):
            for entry, value in zip(pair, values):
                entry.setText(str(value))
        power_check, power_pair, _ = dialog.optional["power_kw"]
        split_check, split_pair, _ = dialog.optional["split_rich"]
        power_check.setChecked(True)
        split_check.setChecked(True)
        for entry, value in zip(power_pair, (8, 12)):
            entry.setText(str(value))
        for entry, value in zip(split_pair, (75, 100)):
            entry.setText(str(value))
        self.assertEqual(dialog.entries["initial"].text(), "10")
        dialog.entries["pool"].setText("2048")
        dialog.approved.setChecked(True)
        dialog.accept()
        self.assertEqual(dialog.config.dimensions, 5)
        # A searched variable has no fixed value: the file gets the middle of its bounds.
        self.assertEqual((dialog.config.power_kw, dialog.config.split_rich), (10.0, .875))
        self.assertEqual(dialog.config.initial_points, 10)
        self.assertEqual(dialog.config.variable_names[-2:], ("power_kw", "split_rich"))
        self.assertEqual(dialog.config.bounds[-2:], ((8.0, 12.0), (.75, 1.0)))
        self.assertEqual(dialog.config.candidate_pool_size, 2048)
        # A searched thermal input has no tolerance to enter: the row is hidden and unread.
        self.assertFalse(dialog.settings_form.isRowVisible(dialog.entries["power_tolerance"]))
        self.assertEqual(dialog.config.power_tolerance, .03)

    def test_new_experiment_dialog_sets_the_thermal_input_tolerance(self):
        dialog = ExperimentDialog(self.settings)
        self.addCleanup(dialog.close)
        entry = dialog.entries["power_tolerance"]
        self.assertEqual(entry.text(), "3")
        self.assertTrue(dialog.settings_form.isRowVisible(entry))
        dialog.approved.setChecked(True)
        entry.setText("60")
        dialog.accept()
        self.assertIsNone(dialog.config)
        self.assertIn("Thermal input tolerance must be 0 to 50%", dialog.error.text())
        entry.setText("7.5")
        dialog.accept()
        self.assertEqual(dialog.config.power_tolerance, .075)
        again = ExperimentDialog(dialog.config)
        self.addCleanup(again.close)
        self.assertEqual(again.entries["power_tolerance"].text(), "7.5")

    def test_power_dimension_round_trips_through_controller_window(self):
        settings = SearchConfig(
            10, ((.15, .65), (1.05, 1.6), (.5, .85), (8, 12)),
            initial_points=5, window_seconds=5, optimise_power=True,
            candidate_pool_size=128)
        self.controller.create(Path(self.directory.name) / "power.fcbo.json", settings)
        point = [.3, 1.2, .7, 11]
        self.controller.experiment.add_trial({"point": point, "method": "test"})
        self.targets = settings.targets(point)
        self.publish(0)
        self.controller.prepare_targets()
        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        window = self.controller.finish_window()
        self.assertEqual(len(settings.observed_vector(window)), 4)
        self.assertAlmostEqual(window["power_kw"], 11)
        self.controller.complete(100, 10, basis_confirmed=True)
        self.assertIsNone(self.controller.experiment.pending)

    def test_pilot_can_be_physically_unassigned_for_measurement(self):
        del self.session.selection["P"]
        self.session._rebuild_assignments()
        self.publish(0)
        self.controller.prepare_targets()
        self.controller.start_window(settled=True)
        self.assertIsNotNone(self.controller.capture)

    def test_one_tick_box_confirms_that_all_flows_are_settled(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertFalse(hasattr(pane, "pilot"))
        self.assertNotIn("Pilot off", [box.text() for box in pane.findChildren(QCheckBox)])
        pane.labview.setChecked(False)  # a window started by hand
        with self.assertRaisesRegex(ValueError, "Confirm"):
            pane._start()
        self.assertIsNone(self.controller.capture)
        pane.settled.setChecked(True)
        pane._start()
        self.assertIsNotNone(self.controller.capture)
        self.publish(2)
        self.publish(5)
        # The window makes no separate statement about the pilot.
        self.assertNotIn("pilot_off_confirmed", self.controller.finish_window())

    def test_a_campaign_whose_windows_carry_the_old_pilot_confirmation_still_opens(self):
        import json
        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        self.controller.finish_window()
        self.controller.complete(100, 10, basis_confirmed=True)
        data = json.loads(self.controller.experiment.path.read_text(encoding="utf-8"))
        trial = data["trials"][0]
        for window in (trial["window"], trial["condition_log"]["measurement_window"]):
            window["pilot_off_confirmed"] = True
        old = Path(self.directory.name) / "old.fcbo.json"
        old.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(Experiment.load(old).trials[0]["window"]["pilot_off_confirmed"])

    def test_nonzero_pilot_and_unconfirmed_window_rejected(self):
        with self.assertRaises(ValueError):
            self.controller.start_window()
        for gas in ("NH3", "H2", "CH4"):
            with self.subTest(gas=gas):
                self.session.selection["P"] = (gas, "Pilot")
                self.session._rebuild_assignments()
                self.publish(0, {"P": {"flow": 1.0, "sp": 1.0}})
                with self.assertRaisesRegex(ValueError, "pilot"):
                    self.controller.start_window(True)
                self.assertIsNone(self.controller.capture)
        self.publish(0, {"P": {"flow": .01, "sp": .01}})
        with self.assertRaisesRegex(ValueError, "pilot"):
            self.controller.start_window(True)

    def test_complete_flow_window_and_manual_result(self):
        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        window = self.controller.finish_window()
        self.assertEqual(window["duration_s"], 5)
        self.assertIsNotNone(self.controller.experiment.pending["window"])
        self.controller.complete(100, 10, basis_confirmed=True)
        self.assertIsNone(self.controller.experiment.pending)
        self.assertTrue(self.session.setpoint_queue.empty())

    def mexa(self, seq, **changes):
        source = getattr(self, "mexa_source", None) or str(uuid.uuid4())
        self.mexa_source = source
        packet = make_packet(simulated_cycle(seq), source, seq, simulated=False,
                             validated=True, dry=True, cycle_s=.7)
        packet["acquired_at"] = self.clock.astimezone(timezone.utc).isoformat()
        packet.update(changes)
        sample = ReceivedSample(packet, packet["acquired_at"], time.monotonic(),
                                str(Path(self.directory.name) / "received.jsonl"))
        self.session.mexa.latest = sample
        self.session.mexa.sample_received.emit(sample)
        return sample

    def start_live(self):
        clock = patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp())
        clock.start()
        self.addCleanup(clock.stop)
        self.mexa(1)
        self.controller.start_window(True, live=True)

    def test_reference_o2_copies_once_and_remains_manually_editable(self):
        dialog = ExperimentDialog(mexa=self.session.mexa)
        self.addCleanup(dialog.close)
        entry = dialog.entries["reference"]
        with patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp()):
            sample = self.mexa(1, o2_percent=8.123456789)
            dialog.record_reference_button.click()
            self.assertEqual(float(entry.text()), sample.packet["o2_percent"])
            self.assertIn(sample.packet["acquired_at"], dialog.reference_status.text())
            self.assertIn("fixed", dialog.reference_status.text())
            self.assertEqual(dialog.error.text(), "")

            self.mexa(2, o2_percent=9.87654321)
            self.app.processEvents()
            self.assertEqual(float(entry.text()), 8.123456789)
            dialog.record_reference_button.click()
            self.assertEqual(float(entry.text()), 9.87654321)

            self.assertFalse(entry.isReadOnly())
            entry.selectAll()
            QTest.keyClicks(entry, "12.5")
            self.assertEqual(entry.text(), "12.5")
            self.assertIn("Manually entered", dialog.reference_status.text())
            self.mexa(3, o2_percent=10.25)
            self.app.processEvents()
            self.assertEqual(entry.text(), "12.5")
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_reference_o2_rejects_unusable_samples_without_changing_input(self):
        dialog = ExperimentDialog(mexa=self.session.mexa)
        self.addCleanup(dialog.close)
        cases = (
            ("missing", {}, "Fresh MEXA data"),
            ("stale", {"acquired_at": (self.clock - timedelta(seconds=6)).astimezone(
                timezone.utc).isoformat()}, "Stale"),
            ("simulated", {"simulated": True}, "Simulated"),
            ("unvalidated", {"validated": False}, "Restart the analyser reader"),
            ("wrong_basis", {"basis": "unknown"}, "Uncorrected dry"),
            ("unlogged", {}, "Save received MEXA logs"),
            ("invalid", {"valid": False, "alarms": ["filter"]}, "filter"),
            ("at_air", {"o2_percent": 20.9}, "below 20.9"),
            ("above_air", {"o2_percent": 21.0}, "below 20.9"),
        )
        with patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp()):
            for name, changes, error in cases:
                with self.subTest(name=name):
                    sample = self.mexa(1, **changes)
                    if name == "missing":
                        self.session.mexa.latest = None
                    elif name == "unlogged":
                        self.session.mexa.latest = replace(sample, log_path="")
                    dialog.entries["reference"].setText("14.2500")
                    dialog.error.setText("")
                    dialog.record_reference_button.click()
                    self.assertEqual(dialog.entries["reference"].text(), "14.2500")
                    self.assertIn(error, dialog.error.text())
                    self.assertTrue(self.session.setpoint_queue.empty())

    def test_reference_o2_button_disabled_without_mexa(self):
        dialog = ExperimentDialog()
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.record_reference_button.isEnabled())
        self.assertFalse(dialog.entries["reference"].isReadOnly())

    def test_new_experiment_wires_mexa_and_persists_copied_reference(self):
        self.controller.invalidate("Replace fixture campaign")
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        path = Path(self.directory.name) / "copied-reference.fcbo.json"

        def accept_dialog(dialog):
            self.assertIs(dialog._mexa, self.session.mexa)
            dialog.record_reference_button.click()
            self.assertEqual(float(dialog.entries["reference"].text()), 7.654321)
            for pair, values in zip(dialog.bounds, ((15, 65), (1.05, 1.6), (.5, .85))):
                for entry, value in zip(pair, values):
                    entry.setText(str(value))
            dialog.entries["power"].setText("10")
            dialog.entries["split"].setText("100")
            dialog.approved.setChecked(True)
            dialog.accept()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual(dialog.config.reference_o2, 7.654321)
            return dialog.result()

        with patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp()), \
                patch.object(ExperimentDialog, "exec", accept_dialog), \
                patch("flow_controller.ui.qt_optimiser.QFileDialog.getSaveFileName",
                      return_value=(str(path), "")):
            self.mexa(1, o2_percent=7.654321)
            pane._new()
        self.assertEqual(self.controller.experiment.config.reference_o2, 7.654321)
        path = path.parent / "copied-reference" / path.name
        self.assertEqual(Experiment.load(path).config.reference_o2, 7.654321)
        self.assertTrue(self.session.setpoint_queue.empty())

    def finish_live(self):
        self.start_live()
        for seq, seconds in ((2, 1), (3, 3), (4, 6)):
            self.publish(seconds)
            self.mexa(seq)
        return self.controller.finish_window()

    def test_live_capture_saves_means_and_round_trips_without_actuation(self):
        window = self.finish_live()
        self.assertEqual(window["mexa"]["samples"], 3)
        self.assertEqual(window["mexa"]["no_ppm"], 103)
        self.assertTrue(self.session.setpoint_queue.empty())
        self.controller.complete_from_mexa("live test")
        reopened = Experiment.load(self.controller.experiment.path)
        self.assertEqual(reopened.trials[0]["result"]["source"], "mexa_stream")
        self.assertEqual(reopened.trials[0]["result"]["no_ppm"], 103)
        self.assertIsNone(reopened.trials[0]["result"]["no_sem"])
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_live_window_cannot_be_overridden_by_manual_input(self):
        self.finish_live()
        with self.assertRaisesRegex(ValueError, "saved MEXA means"):
            self.controller.complete(1, 5, basis_confirmed=True)
        self.assertIsNotNone(self.controller.experiment.pending)

    def test_live_link_loss_discards_window_without_touching_flows(self):
        self.start_live()
        self.session.mexa.interrupted.emit("Disconnected")
        self.assertIsNone(self.controller.capture)
        self.assertIsNone(self.controller.mexa_capture)
        self.assertIsNone(self.controller.experiment.pending["window"])
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_live_invalid_reading_discards_window_immediately(self):
        self.start_live()
        self.publish(1)
        self.mexa(2, valid=False, alarms=["filter"])
        self.assertIsNone(self.controller.capture)
        self.assertIn("filter", self.controller.last_message)

    def test_live_stalled_stream_discards_even_without_flow_event(self):
        self.start_live()
        self.clock += timedelta(seconds=6)
        self.controller._check_live_freshness()
        self.assertIsNone(self.controller.capture)
        self.assertIn("Stale", self.controller.last_message)

    def test_live_sequence_gap_discards_window(self):
        self.start_live()
        self.publish(1)
        self.mexa(3)
        self.assertIsNone(self.controller.capture)

    def test_live_missing_stream_never_falls_back_to_manual(self):
        with self.assertRaises(ValueError):
            self.controller.start_window(True, live=True)
        self.assertIsNone(self.controller.capture)

    def test_unlogged_preview_stream_cannot_start_an_optimiser_window(self):
        from dataclasses import replace
        with patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp()):
            sample = self.mexa(1)
            self.session.mexa.latest = replace(sample, log_path="")
            with self.assertRaisesRegex(ValueError, "Save received MEXA logs"):
                self.controller.start_window(True, live=True)
        self.assertIsNone(self.controller.capture)
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_simulated_stream_cannot_start_experimental_window(self):
        with patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp()):
            self.mexa(1, simulated=True)
            with self.assertRaisesRegex(ValueError, "Simulated"):
                self.controller.start_window(True, live=True)
        self.assertIsNone(self.controller.capture)

    def test_live_save_stores_utc_and_rejects_tampered_means_on_reload(self):
        import json
        self.finish_live()
        self.controller.complete_from_mexa()
        experiment = self.controller.experiment
        self.assertTrue(experiment.trials[0]["window"]["start"].endswith("+00:00"))
        experiment.data["trials"][0]["window"]["mexa"]["no_ppm"] += 1
        experiment.path.write_text(json.dumps(experiment.data))
        with self.assertRaisesRegex(ValueError, "captured means"):
            Experiment.load(experiment.path)

    def test_manual_capture_not_affected_by_unrelated_mexa_disconnect(self):
        self.controller.start_window(True)
        self.session.mexa.interrupted.emit("Disconnected")
        self.assertIsNotNone(self.controller.capture)

    def test_live_view_shows_the_analyser_reading_only_while_there_is_one(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        pane.show()
        self.assertTrue(pane.live_box.isHidden())
        reference = self.controller.experiment.config.reference_o2
        with patch("mexa_bridge.records.time.time", side_effect=lambda: self.clock.timestamp()):
            self.mexa(1, no_ppm=120.0, o2_percent=8.0)
            sample = self.mexa(2, no_ppm=130.0, o2_percent=5.0)
            self.assertFalse(pane.live_box.isHidden())
            self.assertEqual(pane.live_values["no"].text(), "130 ppm")
            self.assertEqual(pane.live_values["o2"].text(), "5.00 %")
            self.assertEqual(pane.live_values["corrected"].text(),
                             f"{130 * (20.9 - reference) / (20.9 - 5):.4g} ppm")
            self.assertIn(f"{reference:g}", pane.live_captions["corrected"].text())
            # The trace is the corrected NO, each reading by its own O2.
            for drawn, (no, o2) in zip(pane._live_curve.getData()[1], ((120, 8), (130, 5)),
                                       strict=True):
                self.assertAlmostEqual(drawn, no * (20.9 - reference) / (20.9 - o2))
            self.assertIn(f"NO at {reference:g} % O2", pane.live_plot.getAxis("left").labelText)
            self.assertEqual(pane.live_status.text(), "Usable for live capture.")
            # Folded, the heading keeps the NO and the rest is put away.
            self.addCleanup(setattr, OptimiserPane, "_live_folded", False)
            pane.live_toggle.click()
            self.assertTrue(pane.live_body.isHidden())
            self.assertEqual(pane.live_brief.text(),
                             f"NO at {reference:g} % O2  "
                             f"{130 * (20.9 - reference) / (20.9 - 5):.4g} ppm")
            self.assertFalse(pane.live_box.isHidden())
            pane.live_toggle.click()
            self.assertFalse(pane.live_body.isHidden())
            self.assertTrue(pane.live_brief.isHidden())
            # At the O2 of air there is nothing to correct: a break, not a spike.
            self.mexa(3, no_ppm=1.0, o2_percent=20.9)
            self.assertEqual(pane.live_values["corrected"].text(), "—")
            self.assertEqual(pane.live_values["no"].text(), "1 ppm")
            self.assertTrue(math.isnan(pane._live_curve.getData()[1][-1]))
            # A reading nothing has followed is not shown as the current value.
            self.clock += timedelta(seconds=30)
            self.session.mexa.changed.emit()
            self.assertEqual(pane.live_values["no"].text(), "—")
            self.assertIn("Stale", pane.live_status.text())
        self.assertIsNotNone(sample)
        self.session.mexa.latest = None
        self.session.mexa.changed.emit()
        self.assertTrue(pane.live_box.isHidden())
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_the_test_in_hand_draws_its_running_window_against_time(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        pane.show()
        timeline = pane.capture_timeline
        self.assertTrue(timeline.isHidden())
        self.controller.start_window(True)
        self.assertFalse(timeline.isHidden())
        self.assertIn("minimum window", timeline.caption.text())
        for state, said in (
                (dict(now_s=5, labview=True, delay_s=8, stop_s=None, end_s=38), "starts in 3 s"),
                (dict(now_s=47, labview=True, delay_s=8, stop_s=None, end_s=38), "runs on for 8 s"),
                (dict(now_s=64, labview=True, delay_s=8, stop_s=60, end_s=68), "stopped at 60 s"),
                (dict(now_s=70, labview=True, delay_s=8, stop_s=60, end_s=68), "Waiting"),
                (dict(now_s=40, labview=False, delay_s=0, stop_s=None, end_s=30), "Finish window")):
            timeline.set_timeline(state)
            timeline.canvas.grab()  # it paints in every state
            self.assertIn(said, timeline.caption.text())
        self.controller.cancel_window()
        self.assertTrue(timeline.isHidden())
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_live_ui_uses_saved_values_and_locks_inputs(self):
        window = self.finish_live()
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertTrue(pane.inputs["no"].isReadOnly())
        self.assertAlmostEqual(float(pane.inputs["no"].text()), window["mexa"]["no_ppm"])
        self.assertFalse(pane.live.isEnabled())
        # A live window needs no basis confirmation: the tickbox is gone and unticked.
        self.assertTrue(pane.basis.isHidden())
        self.assertFalse(pane.basis.isChecked())
        pane._save()
        self.assertIsNone(self.controller.experiment.pending)

    def test_resume_keeps_live_provenance_and_no_connection_required_to_save(self):
        self.finish_live()
        self.controller.load(self.controller.experiment.path)
        self.session.mexa.disconnect_bridge()
        self.controller.complete_from_mexa()
        self.assertEqual(self.controller.experiment.trials[0]["result"]["source"], "mexa_stream")

    def test_raw_readings_cannot_be_saved_without_window_and_basis_confirmation(self):
        with self.assertRaises(ValueError):
            self.controller.complete(0, 10, basis_confirmed=True)
        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        self.controller.finish_window()
        with self.assertRaises(ValueError):
            self.controller.complete(100, 10, basis_confirmed=False)
        self.assertEqual(self.controller.experiment.pending["status"], "pending")

    def test_a_reading_lost_at_finish_leaves_the_passes_already_kept(self):
        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        self.session._latest_samples["A"] = {"flow": None, "sp": None}
        window = self.controller.finish_window()
        self.assertEqual(window["samples"], 3)
        self.assertEqual(window["mean_flows"]["nh3_rich"], self.targets["nh3_rich"])

    def test_a_missing_reading_is_left_out_of_the_averages_not_counted_as_zero(self):
        self.controller.start_window(True)
        self.publish(2, {"A": {"flow": None, "sp": None}})
        self.assertEqual(len(self.controller.capture.rows), 1)
        self.assertIsNone(self.controller.experiment.pending["window"])
        self.assertIn("1 pass skipped for a missing reading", self.controller.window_deviations)
        with self.assertRaisesRegex(ValueError, "three fresh polling passes"):
            self.controller.finish_window()

    def test_timestamp_gap_and_configuration_change_discard_capture(self):
        self.controller.start_window(True)
        self.publish(20)
        self.assertIsNone(self.controller.capture)
        self.controller.start_window(True)
        self.session.assignments_changed.emit(dict(self.session.assignments))
        self.assertIsNone(self.controller.capture)

    def test_limits_rechecked_and_duplicate_assignments_rejected(self):
        self.session.unit_prefs["C"] = {"max_flow": 1}
        with self.assertRaisesRegex(ValueError, "MAX FLOW"):
            self.controller.prepare_targets()
        self.session.unit_prefs.clear()
        self.session.selection["E"] = ("NH3", "Zone 1")
        self.session._rebuild_assignments()
        with self.assertRaisesRegex(ValueError, "Exactly one"):
            self.controller.prepare_targets()

    def test_stale_telemetry_and_a_lit_pilot_block_a_window_but_a_wrong_flow_does_not(self):
        self.clock += timedelta(seconds=30)
        with self.assertRaisesRegex(ValueError, "Fresh"):
            self.controller.start_window(True)
        self.publish(30, {"P": {"flow": 1, "sp": 1}})
        with self.assertRaisesRegex(ValueError, "pilot and all additional gas lines must be off"):
            self.controller.start_window(True)
        self.publish(31, {"A": {"flow": None, "sp": None}})
        with self.assertRaisesRegex(ValueError, "Unit A gave no reading"):
            self.controller.start_window(True)
        self.publish(32, {"A": {"flow": 0, "sp": self.targets["nh3_rich"]}})
        self.controller.start_window(True)
        self.assertIn("NH3 Stage 1 reads 0 SLPM", self.controller.last_message)

    def drifted(self, share, setpoint=None):
        """Unit A's sample with its flow ``share`` away from the target."""
        target = self.targets["nh3_rich"]
        return {"A": {"flow": target * (1 + share), "sp": target if setpoint is None else setpoint}}

    def test_a_flow_that_never_arrives_is_saved_at_the_condition_it_measured(self):
        # Stage-1 NH3 sits at 40 % of its target for the whole window.
        self.publish(0, self.drifted(-.6))
        self.controller.start_window(True)
        self.publish(2, self.drifted(-.6))
        self.publish(5, self.drifted(-.6))
        window = self.controller.finish_window()
        departures = self.controller.window_departures(window)
        self.assertTrue(any("thermal input" in item for item in departures), departures)
        self.assertIn("kept at its measured condition", self.controller.last_message)
        self.controller.complete(100, 10, basis_confirmed=True)
        trial = Experiment.load(self.controller.experiment.path).trials[0]
        self.assertEqual(trial["status"], "completed")
        self.assertAlmostEqual(trial["window"]["mean_flows"]["nh3_rich"],
                               .4 * self.targets["nh3_rich"])
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        shown = [item.text() for item in pane._entries[trial["id"]][1].findChildren(QLabel)]
        self.assertTrue(any("thermal input" in text and "differs" in text for text in shown), shown)

    def test_a_flow_outside_tolerance_is_recorded_with_the_window_not_discarded(self):
        target = self.targets["nh3_rich"]
        self.publish(0, self.drifted(.05))
        self.controller.start_window(True)
        self.assertIn("Outside tolerance, recorded anyway: NH3 Stage 1 reads",
                      self.controller.last_message)
        said = []
        self.controller.progress.connect(said.append)
        self.publish(2, self.drifted(-.1))
        self.assertIn("Outside tolerance now: NH3 Stage 1: flow off by up to -", said[-1])
        self.assertTrue(self.controller.window_deviations)
        self.publish(5)
        self.assertNotIn("Outside tolerance now", said[-1])
        window = self.controller.finish_window()
        record = window["flow_deviations"]["nh3_rich"]
        self.assertEqual((record["passes"], record["setpoint_passes"]), (2, 0))
        self.assertAlmostEqual(record["worst_slpm"], -.1 * target)
        self.assertAlmostEqual(record["band_slpm"], .03 * target)
        self.assertEqual(set(window["flow_deviations"]), {"nh3_rich"})
        self.assertIn("Redo window", self.controller.last_message)
        # The record and the saved statistics must agree when the file is read back.
        reopened = Experiment.load(self.controller.experiment.path)
        saved = reopened.data["trials"][0]
        for change in (lambda w: w.pop("flow_deviations"),
                       lambda w: w["flow_deviations"]["nh3_rich"].update(worst_slpm=.01),
                       lambda w: w["flow_deviations"]["nh3_rich"].update(band_slpm=9.0),
                       lambda w: w["flow_deviations"].update(
                           h2_rich=dict(w["flow_deviations"]["nh3_rich"]))):
            trial = deepcopy(saved)
            change(trial["window"])
            with self.assertRaises(ValueError):
                reopened._validate_loaded_trial(trial, 1, reopened.data, set(), set())
        self.controller.complete(100, 10, basis_confirmed=True)
        self.assertIsNone(self.controller.experiment.pending)

    def test_a_changed_setpoint_is_recorded_with_the_window(self):
        self.controller.start_window(True)
        self.publish(2, self.drifted(0, setpoint=self.targets["nh3_rich"] * 1.2))
        self.publish(5)
        record = self.controller.finish_window()["flow_deviations"]["nh3_rich"]
        self.assertEqual((record["passes"], record["setpoint_passes"]), (0, 1))
        self.assertAlmostEqual(record["worst_setpoint_slpm"], .2 * self.targets["nh3_rich"])

    def test_each_meter_has_its_own_tolerance_saved_with_the_window(self):
        self.controller.set_flow_tolerance("nh3_rich", .08, .05)
        self.controller.start_window(True)
        self.publish(2, self.drifted(.07))
        self.publish(5, {"B": {"flow": self.targets["h2_rich"] * 1.07, "sp": self.targets["h2_rich"]}})
        window = self.controller.finish_window()
        self.assertEqual(window["tracking_tolerances"]["nh3_rich"],
                         {"relative": .08, "absolute_slpm": .05})
        self.assertEqual(window["tracking_tolerances"]["h2_rich"],
                         {"relative": .03, "absolute_slpm": .05})
        self.assertEqual(set(window["flow_deviations"]), {"h2_rich"})

    def test_a_missed_reading_or_a_fault_does_not_end_the_window(self):
        self.controller.start_window(True)
        self.publish(1, {"A": {}})
        self.session.communication_fault.emit("read error on Unit A: ValueError")
        self.assertIsNotNone(self.controller.capture)
        self.publish(2)
        self.publish(5)
        self.publish(6, {"A": {}})
        window = self.controller.finish_window()
        self.assertEqual((window["samples"], window["missed_passes"], window["communication_faults"]),
                         (3, 2, 1))
        self.assertNotIn("flow_deviations", window)
        self.assertIn("2 passes skipped", self.controller.last_message)
        Experiment.load(self.controller.experiment.path)

    def test_a_meter_that_stays_silent_still_ends_the_window(self):
        self.controller.start_window(True)
        self.publish(3, {"A": {}})
        self.publish(7)
        self.assertIsNone(self.controller.capture)
        self.assertIn("gap in flow telemetry", self.controller.last_message)

    def test_a_fault_while_armed_does_not_disarm_labview(self):
        self.controller.arm_labview(True)
        self.session.communication_fault.emit("read error on Unit A: ValueError")
        self.assertTrue(self.controller.labview_armed)

    def test_redo_drops_the_saved_window_and_keeps_the_test(self):
        with self.assertRaisesRegex(ValueError, "no saved window"):
            self.controller.redo_window()
        self.controller.start_window(True)
        self.publish(2, self.drifted(.1))
        self.publish(5)
        self.controller.finish_window()
        capture_id = self.controller.experiment.pending.get("capture_id")
        self.controller.redo_window()
        pending = self.controller.experiment.pending
        self.assertEqual((pending["number"], pending["status"]), (1, "pending"))
        self.assertNotIn("window", pending)
        self.assertNotEqual(pending["capture_id"], capture_id)
        self.controller.start_window(True)
        self.publish(7)
        self.publish(11)
        self.assertNotIn("flow_deviations", self.controller.finish_window())

    def test_flow_tolerances_are_bounded_remembered_and_fixed_during_a_window(self):
        from PySide6.QtCore import QSettings
        store = QSettings(str(Path(self.directory.name) / "optimiser.ini"),
                          QSettings.Format.IniFormat)
        controller = OptimiserController(self.session, preferences=store)
        self.addCleanup(controller.shutdown)
        self.assertEqual(controller.tolerance_for("nh3_rich"), (.03, .05))
        for relative, absolute in ((.6, .05), (-.01, .05), (.03, 0), (.03, 51), (float("nan"), .05)):
            with self.subTest(relative=relative, absolute=absolute), self.assertRaises(ValueError):
                controller.set_flow_tolerance("nh3_rich", relative, absolute)
        with self.assertRaises(ValueError):
            controller.set_flow_tolerance("no_such_meter", .03, .05)
        controller.set_flow_tolerance("nh3_rich", .1, .2)
        again = OptimiserController(self.session, preferences=store)
        self.addCleanup(again.shutdown)
        self.assertEqual(again.tolerance_for("nh3_rich"), (.1, .2))
        self.assertEqual(again.tolerance_for("h2_rich"), (.03, .05))
        store.setValue("flow_tolerance/nh3_rich/relative", 9)
        fallback = OptimiserController(self.session, preferences=store)
        self.addCleanup(fallback.shutdown)
        self.assertEqual(fallback.tolerance_for("nh3_rich"), (.03, .05))
        again.reset_flow_tolerances()
        cleared = OptimiserController(self.session, preferences=store)
        self.addCleanup(cleared.shutdown)
        self.assertEqual(cleared.flow_tolerances, {})

        self.controller.start_window(True)
        for change in (lambda: self.controller.set_flow_tolerance("nh3_rich", .1, .2),
                       self.controller.reset_flow_tolerances):
            with self.assertRaisesRegex(ValueError, "before changing a flow tolerance"):
                change()
        self.assertEqual(self.controller.tolerance_for("nh3_rich"), (.03, .05))

    def test_the_tolerances_tab_edits_each_meter_and_locks_during_a_window(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertEqual(pane.tabs.tabText(pane.tabs.count() - 1), "Tolerances")
        percent, slpm = pane.tolerance_boxes["rich_air"]
        self.assertEqual((percent.value(), slpm.value()), (3.0, .05))
        self.assertEqual(pane.tolerance_units["rich_air"].text(), "C")
        self.assertEqual(pane.tolerance_units["h2_lean"].text(), "—")
        percent.setValue(7.5)
        slpm.setValue(.2)
        self.assertEqual(self.controller.tolerance_for("rich_air"), (.075, .2))
        self.assertEqual(self.controller.tolerance_for("nh3_rich"), (.03, .05))
        self.assertIn("Air Stage 1 tolerance set to ±7.5%", pane.status.text())
        self.controller.start_window(True)
        self.assertFalse(percent.isEnabled() or pane.tolerance_reset_button.isEnabled())
        self.controller.cancel_window()
        pane.tolerance_reset_button.click()
        self.assertEqual((percent.value(), slpm.value()), (3.0, .05))
        pane.tolerance_all_percent.setValue(5)
        pane.tolerance_all_slpm.setValue(.1)
        pane.tolerance_reset_button.click()
        self.assertEqual((percent.value(), slpm.value()), (5.0, .1))
        self.assertEqual(self.controller.tolerance_for("nh3_rich"), (.05, .1))
        self.assertIn("Every flow tolerance set to ±5%", pane.status.text())

    def test_the_tolerances_tab_sets_the_campaigns_thermal_input_tolerance(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        box = pane.power_tolerance_box
        self.assertEqual(box.value(), 3.0)
        self.assertTrue(box.isEnabled())
        box.setValue(8)
        self.assertEqual(self.controller.experiment.config.power_tolerance, .08)
        self.assertEqual(Experiment.load(self.controller.experiment.path).config.power_tolerance,
                         .08)
        self.assertIn("Thermal input tolerance set to ±8% of the fixed 10 kW", pane.status.text())
        # One window is judged against one value.
        self.controller.start_window(True)
        self.assertFalse(box.isEnabled())
        with self.assertRaisesRegex(ValueError, "Finish the calculation or measurement"):
            self.controller.set_power_tolerance(.02)
        self.controller.cancel_window()
        self.assertTrue(box.isEnabled())
        self.assertEqual((box.value(), self.controller.experiment.config.power_tolerance),
                         (8.0, .08))

    def test_the_page_shows_how_far_off_a_window_was_and_offers_a_redo(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertTrue(pane.deviation_label.isHidden())
        self.assertFalse(pane.redo_button.isEnabled())
        self.controller.start_window(True)
        self.publish(2, self.drifted(.1))
        self.assertIn("the window keeps recording", pane.deviation_label.text())
        self.publish(5)
        self.controller.finish_window()
        self.assertFalse(pane.deviation_label.isHidden())
        self.assertIn("NH3 Stage 1: flow off by up to +", pane.deviation_label.text())
        self.assertIn("(+10.0%)", pane.deviation_label.text())
        self.assertTrue(pane.redo_button.isEnabled() and pane.save_button.isEnabled())
        with patch("flow_controller.ui.qt_optimiser.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            pane.redo_button.click()
        self.assertNotIn("window", self.controller.experiment.pending)
        self.assertTrue(pane.deviation_label.isHidden())
        self.assertFalse(pane.redo_button.isEnabled())

    def test_worker_returns_one_persisted_trial_without_actuation(self):
        self.controller.invalidate("Skip fixture point")
        loop = QEventLoop()
        self.controller.ask()
        self.controller.worker.finished.connect(loop.quit)
        QTimer.singleShot(15000, loop.quit)
        loop.exec()
        self.app.processEvents()
        self.assertFalse(self.controller.busy, self.controller.last_message)
        self.assertIsNotNone(self.controller.experiment.pending, self.controller.last_message)
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_the_lane_has_one_entry_per_finished_test_and_the_test_in_hand(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        # setUp left one suggested test waiting: it is the entry in hand.
        self.assertEqual(pane._entries, {})
        self.assertFalse(pane.current_item.isHidden())
        self.assertEqual(pane.current_title.text(), "Test 01")
        shown = [row.role for row in pane.current_targets.findChildren(_TargetRow)]
        self.assertIn("nh3_rich", shown)
        self.assertFalse([role for role in shown if role.endswith("pilot")])
        headings = [item.text() for item in pane.current_targets.findChildren(QLabel)]
        self.assertIn("STAGE 1", headings)
        self.assertNotIn("PILOT", headings)
        self.assertEqual(pane.start_button.property("variant"), "accent")
        self.assertIsNone(pane.ask_button.property("variant"))

        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        self.controller.finish_window()
        self.assertEqual(pane.save_button.property("variant"), "accent")
        self.controller.complete(100, 10, basis_confirmed=True)
        first = self.controller.experiment.trials[0]["id"]
        self.assertEqual(list(pane._entries), [first])
        self.assertEqual(pane._entries[first][1].state, "best")
        self.assertTrue(pane._entries[first][1].last)
        self.assertTrue(pane.current_item.isHidden())
        self.assertEqual(pane.ask_button.property("variant"), "accent")
        # The finished test shows the condition its meters recorded over the asked one.
        window = self.controller.experiment.trials[0]["window"]
        shown = [item.text() for item in pane._entries[first][1].findChildren(QLabel)]
        self.assertIn("Measured over the window", shown)
        self.assertIn(f"{window['observed_point'][1]:.4g}", shown)
        self.assertIn(f"{window['power_kw']:.4g} kW", shown)
        self.assertTrue(any(text.startswith("target ") for text in shown))
        self.assertTrue(any(text.startswith("Measured flows ") for text in shown))

        self.controller.experiment.add_trial({"point": [.4, 1.1, .8], "method": "test"})
        self.controller.invalidate("flame lifted")
        second = self.controller.experiment.trials[1]["id"]
        self.assertEqual(list(pane._entries), [first, second])
        self.assertEqual(pane._entries[second][1].state, "invalid")
        self.assertNotIn("Measured over the window", [
            item.text() for item in pane._entries[second][1].findChildren(QLabel)])
        self.assertFalse(pane._entries[first][1].last)
        # An entry already drawn is kept, not rebuilt, when nothing about it changed.
        kept = pane._entries[first][1]
        pane.refresh()
        self.assertIs(pane._entries[first][1], kept)

    def test_the_model_view_draws_the_fit_and_its_band(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertEqual(pane.model_axis.count(), 3)
        # A test is waiting and none is complete: there is nothing to fit.
        self.assertIsNone(pane._model_request())
        self.assertIn("second completed test", pane.model_note.text())

        self.controller.start_window(True)
        self.publish(2)
        self.publish(5)
        self.controller.finish_window()
        self.controller.complete(100, 10, basis_confirmed=True)
        experiment = self.controller.experiment
        first = experiment.trials[0]
        for number, (point, no) in enumerate((([.2, 1.4, .6], 30.0), ([.5, 1.1, .8], 140.0)),
                                             start=2):
            extra = deepcopy(first)
            extra.update(id=uuid.uuid4().hex, number=number, point=point)
            extra["window"]["observed_point"] = list(point)
            extra["result"]["corrected_no"] = no
            experiment.trials.append(extra)
        self.controller.changed.emit()

        config, trials, points, context = pane._model_request()
        self.assertEqual(points.shape, (SLICE_POINTS, 3))
        # Only the variable the view is drawn along moves; with no test
        # waiting, the others stay at the lowest test's measured point.
        self.assertEqual(float(points[0, 0]), .15)
        self.assertEqual(float(points[-1, 0]), .65)
        np.testing.assert_allclose(points[:, 1:], np.tile([1.4, .6], (SLICE_POINTS, 1)))
        self.assertIn("test 2, the lowest so far", context["origin"])
        self.assertIsNone(context["next"])
        # The page is not showing, so no fit was started in the background.
        self.assertIsNone(pane.model_worker)

        result = predict_slice(config, trials, points)
        pane._draw_model((result, context))
        self.assertEqual(pane._model_drawn, context["signature"])
        x, mean = pane._mean.getData()
        self.assertEqual(len(x), SLICE_POINTS)
        np.testing.assert_allclose(x, np.linspace(15, 65, SLICE_POINTS))
        low, high = pane._band_low.getData()[1], pane._band_high.getData()[1]
        wide_low, wide_high = pane._wide_low.getData()[1], pane._wide_high.getData()[1]
        self.assertTrue(np.all(low <= mean) and np.all(mean <= high))
        self.assertTrue(np.all(wide_low <= low) and np.all(high <= wide_high))
        self.assertEqual(len(pane._tests.getData()[0]), 3)
        np.testing.assert_allclose(pane._lowest.getData(), ([20.0], [30.0]))
        self.assertFalse(pane._next.isVisible())
        self.assertIn("standard deviations", pane.model_note.text())
        # Three tests of a four-test initial design: the search is not using the fit yet.
        self.assertIn("4 initial tests", pane.model_note.text())
        # Lowest NO against tests: the running minimum as steps, and the tests.
        steps, tests = pane.plot.listDataItems()
        measured = first["result"]["corrected_no"]
        np.testing.assert_allclose(steps.getData()[1], [measured, measured, 30, 30, 30, 30])
        self.assertEqual(len(tests.getData()[0]), 3)

        # Drawn along another variable, a fit that was asked for the first is dropped.
        pane.model_axis.setCurrentIndex(1)
        self.assertNotEqual(pane._model_request()[3]["signature"], context["signature"])
        pane._model_drawn = None
        pane._draw_model((result, context))
        self.assertIsNone(pane._model_drawn)

        # A suggested test fixes the other variables and is marked on the chart.
        experiment.add_trial({"point": [.3, 1.25, .7], "method": "test"})
        self.controller.changed.emit()
        _config, _trials, points, context = pane._model_request()
        self.assertEqual(context["next"], 1.25)
        np.testing.assert_allclose(points[:, [0, 2]], np.tile([.3, .7], (SLICE_POINTS, 1)))

    def test_the_model_views_sit_beside_the_lane(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertEqual([pane.tabs.tabText(i) for i in range(pane.tabs.count())],
                         ["Model", "History", "Maps", "Response time", "Tolerances"])
        self.assertIs(pane.splitter.widget(1), pane.tabs.parentWidget())
        self.assertTrue(pane.splitter.widget(0).isAncestorOf(pane.lane_scroll))
        self.assertTrue(pane.splitter.widget(0).isAncestorOf(pane.ask_button))

    def test_retheme_preserves_campaign_and_manual_text(self):
        self.session.is_monitoring = False
        self.session.controllers_connected = False
        window = MainWindow(self.session)
        self.addCleanup(window.close)
        window.optimiser.load(self.controller.experiment.path)
        window.optimiser_pane.inputs["no"].setText("123")
        old_controller = window.optimiser
        window._rebuild()
        self.app.processEvents()
        self.assertIs(window.optimiser, old_controller)
        self.assertEqual(window.optimiser_pane.inputs["no"].text(), "123")
        self.assertFalse(hasattr(window, "agent_manager"))


if __name__ == "__main__":
    unittest.main()
