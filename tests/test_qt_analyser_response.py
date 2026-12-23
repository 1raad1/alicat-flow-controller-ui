"""Offscreen integration tests for the guarded analyser-response workflow."""

import csv
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import math
import os
from pathlib import Path
from queue import Empty
import tempfile
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox

from flow_controller.core.campaign_export import case_folder
from flow_controller.core.optimisation import Experiment
from flow_controller.core.optimiser_controller import OptimiserController
from flow_controller.core.session import FlowSession, MODE_STAGED
from flow_controller.domain.analyser_response import ResponseCriteria
from flow_controller.domain.bayesian import SearchConfig
from mexa_bridge.protocol import simulated_cycle
from mexa_bridge.records import ReceivedSample, make_packet
from flow_controller.ui.qt_optimiser import OptimiserPane
from flow_controller.ui import qt_theme as theme


class QtAnalyserResponseTests(unittest.TestCase):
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
        self.session.selection = {
            "A": ("NH3", "Zone 1"), "B": ("H2", "Zone 1"),
            "C": ("Air", "Zone 1"), "D": ("Air", "Zone 2"),
            "P": ("CH4", "Pilot"),
        }
        self.session._rebuild_assignments()
        self.session.set_operating_mode(MODE_STAGED)
        self.session.is_monitoring = True
        self.session.controllers_connected = True
        self.session._set_estop_armed(True)
        self.session.poll_interval_s = 1
        self.wall = datetime(2026, 8, 27, 12)
        self.mono = 1000.0
        self.datetime_patches = [
            patch("flow_controller.core.optimiser_controller.datetime"),
            patch("flow_controller.core.analyser_response_controller.datetime"),
        ]
        for item in self.datetime_patches:
            mocked = item.start()
            mocked.now.side_effect = lambda tz=None: (
                self.wall.replace(tzinfo=timezone.utc) if tz else self.wall)
            self.addCleanup(item.stop)
        self.time_patch = patch(
            "mexa_bridge.records.time.time",
            side_effect=lambda: self.wall.astimezone(timezone.utc).timestamp())
        self.time_patch.start()
        self.addCleanup(self.time_patch.stop)
        self.controller = OptimiserController(self.session, clock=lambda: self.mono)
        config = SearchConfig(
            10, ((.15, .65), (1.05, 1.6), (.5, .85)),
            initial_points=4, window_seconds=5)
        self.controller.create(Path(self.directory.name) / "response.fcbo.json", config)
        self.controller.experiment.add_trial({"point": [.3, 1.2, .7], "method": "test"})
        self.targets = config.targets([.3, 1.2, .7])
        self.source = str(uuid.uuid4())
        self.seq = 0
        self.addCleanup(self.cleanup_session)
        self.publish(0, self.targets)

    def cleanup_session(self):
        self.session._ramps.cancel_all()
        self.controller.shutdown()
        self.session.is_monitoring = False
        self.session.controllers_connected = False
        self.session.shutdown()

    def publish(self, seconds, role_flows):
        self.wall = datetime(2026, 8, 27, 12) + timedelta(seconds=seconds)
        samples = {}
        for role, unit in self.session.assignments.items():
            if unit:
                value = float(role_flows.get(role, 0.0))
                samples[unit] = {"flow": value, "sp": value}
        self.session._publish_pass(self.wall, samples, list(samples))

    def mexa(self, seconds, *, no_ppm=50.0, seq=None, log=True, **changes):
        self.wall = datetime(2026, 8, 27, 12) + timedelta(seconds=seconds)
        self.seq = self.seq + 1 if seq is None else seq
        packet = make_packet(
            simulated_cycle(self.seq), self.source, self.seq,
            simulated=False, validated=True, dry=True, cycle_s=.7)
        packet["acquired_at"] = self.wall.astimezone(timezone.utc).isoformat()
        packet["no_ppm"] = no_ppm
        packet.update(changes)
        sample = ReceivedSample(
            packet, packet["acquired_at"], time.monotonic(),
            str(Path(self.directory.name) / "received.jsonl") if log else "")
        self.session.mexa.latest = sample
        self.session.mexa.sample_received.emit(sample)
        return sample

    def conditions(self, *, role="nh3_rich", delta=5.0):
        first = dict(self.targets)
        second = dict(first)
        second[role] += delta
        self.publish(0, first)
        self.controller.response.store_condition("A")
        self.publish(0, second)
        self.controller.response.store_condition("B")
        self.publish(0, first)
        return first, second

    def start_response(self, *, role="nh3_rich"):
        first, second = self.conditions(role=role)
        self.mexa(0)
        self.controller.response.start(confirmed=True)
        return first, second

    def baseline_until_command(self):
        for second in range(1, 17):
            self.mexa(second, no_ppm=50 + .02 * math.sin(second))
        self.assertEqual(self.controller.response.phase, "response")

    def drain_commands(self):
        result = []
        while True:
            try:
                result.append(self.session.setpoint_queue.get_nowait())
            except Empty:
                return result

    def response_run(self, delay=5.0):
        samples = [
            {"timestamp": 100.0, "elapsed_s": -1.0, "no_ppm": 50.0,
             "seq": 1, "phase": "baseline", "flow_stable": True},
            {"timestamp": 101.0, "elapsed_s": 0.0, "no_ppm": 50.0,
             "seq": 2, "phase": "response", "flow_stable": False},
            {"timestamp": 102.0, "elapsed_s": 1.0, "no_ppm": 80.0,
             "seq": 3, "phase": "response", "flow_stable": True},
        ]
        return {
            "successful": True, "source_id": self.source,
            "recommended_delay_s": delay, "command_to_change_s": .5,
            "command_to_stable_s": 3.0, "flow_to_stable_s": 2.0,
            "t10_s": .6, "t50_s": 1.0, "t90_s": 2.0,
            "rise_10_90_s": 1.4, "baseline_no_ppm": 50.0,
            "final_no_ppm": 80.0, "criteria": {"fixture": 1},
            "caveat": "Synthetic controller fixture", "raw_samples": samples,
        }

    def test_storing_conditions_is_read_only_and_start_guards_confirmation_a_and_mexa(self):
        first, second = self.conditions()
        self.assertEqual(self.drain_commands(), [])
        self.mexa(0)
        with self.assertRaisesRegex(ValueError, "Confirm"):
            self.controller.response.start(confirmed=False)
        self.assertEqual(self.drain_commands(), [])
        self.publish(0, second)
        with self.assertRaisesRegex(ValueError, "condition A"):
            self.controller.response.start(confirmed=True)
        self.assertEqual(self.drain_commands(), [])
        self.publish(0, first)
        self.session.mexa.latest = replace(self.session.mexa.latest, log_path="")
        with self.assertRaisesRegex(ValueError, "Save received MEXA logs"):
            self.controller.response.start(confirmed=True)
        self.assertEqual(self.drain_commands(), [])
        self.mexa(0)
        self.publish(6, first)
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.controller.response.start(confirmed=True)
        self.assertEqual(self.drain_commands(), [])

    def test_baseline_commands_b_through_normal_session_api(self):
        _first, second = self.start_response()
        with patch.object(
                self.session, "set_role_setpoint",
                wraps=self.session.set_role_setpoint) as setter:
            self.baseline_until_command()
        setter.assert_called_once_with("nh3_rich", second["nh3_rich"])
        self.assertEqual(self.drain_commands(), [("A", second["nh3_rich"])])

    def test_configured_ramp_policy_is_not_bypassed(self):
        self.session.set_ramp_disabled("C", False)
        self.start_response(role="rich_air")
        self.assertIn("ramped", self.controller.response.transition_text())
        with patch.object(self.session, "start_ramp", return_value=True) as ramp:
            self.baseline_until_command()
        self.assertTrue(ramp.called)
        self.assertEqual(ramp.call_args.args[:2], ("rich_air", self.controller.response.condition("B")["target_flows"]["rich_air"]))
        self.assertEqual(self.drain_commands(), [])

    def test_b_flow_gate_then_detector_result_is_persisted_and_selected(self):
        _first, condition_b = self.start_response()
        self.baseline_until_command()
        for timestamp in range(17, 40):
            value = 50.0 + 50.0 * (1.0 - math.exp(-(timestamp - 16) / 2.0))
            self.mexa(timestamp, no_ppm=value)
        self.assertIsNone(self.controller.experiment.selected_response_run)
        self.publish(40, condition_b)
        self.publish(44, condition_b)
        for timestamp in range(40, 66):
            self.mexa(timestamp, no_ppm=100.0)
            if self.controller.response.phase == "complete":
                break
        run = self.controller.experiment.selected_response_run
        self.assertIsNotNone(run)
        self.assertGreaterEqual(run["recommended_delay_s"], 5)
        self.assertEqual(self.controller.experiment.response_delay_seconds, run["recommended_delay_s"])
        self.assertEqual(run["provenance"], str(Path(self.directory.name) / "received.jsonl"))

    def test_cancel_link_loss_and_configuration_change_send_no_recovery_commands(self):
        for event in ("cancel", "link", "configuration"):
            with self.subTest(event=event):
                self.start_response()
                self.drain_commands()
                if event == "cancel":
                    self.controller.response.cancel()
                elif event == "link":
                    self.session.mexa.interrupted.emit("lost")
                else:
                    self.session.mode_changed.emit(self.session.operating_mode)
                self.assertFalse(self.controller.response.active)
                self.assertEqual(self.drain_commands(), [])
                self.controller.response.cancel() if self.controller.response.active else None

    def test_flow_outside_confirmed_transition_envelope_cancels(self):
        _first, second = self.start_response()
        self.baseline_until_command()
        self.drain_commands()
        outside = dict(second)
        outside["nh3_rich"] += 20  # its setpoint too: something else commanded it
        self.publish(17, outside)
        self.assertFalse(self.controller.response.active)
        self.assertIn("transition envelope", self.controller.response.last_message)
        self.assertEqual(self.drain_commands(), [])

    def read_flow(self, seconds, setpoints, role, flow):
        """Publish ``setpoints`` with one line's measured flow away from its own."""
        self.wall = datetime(2026, 8, 27, 12) + timedelta(seconds=seconds)
        samples = {unit: {"flow": float(setpoints.get(name, 0.0)), "sp": float(setpoints.get(name, 0.0))}
                   for name, unit in self.session.assignments.items() if unit}
        samples[self.session.unit_for_role(role)]["flow"] = flow
        self.session._publish_pass(self.wall, samples, list(samples))

    def test_a_controller_overshoot_after_the_step_does_not_end_the_test(self):
        response = self.controller.response
        _first, second = self.start_response()
        self.baseline_until_command()
        elapsed = 17
        while response.active and elapsed < 120:
            # Three times the commanded change at first, then settled from 25 s.
            over = 10.0 if elapsed < 25 else 0.0
            self.read_flow(elapsed, second, "nh3_rich", second["nh3_rich"] + over)
            self.assertEqual(response.flow_reached_at is not None, elapsed >= 28 or not response.active)
            self.mexa(elapsed, no_ppm=80 + .02 * math.sin(elapsed))
            elapsed += 1
        self.assertEqual(response.phase, "complete", response.last_message)
        run = self.controller.experiment.selected_response_run
        self.assertEqual([row["flow_stable"] for row in run["raw_samples"]
                          if 0 < row["elapsed_s"]][:9], [False] * 8 + [True])

    def test_an_overshoot_that_does_not_end_or_a_line_b_leaves_alone_ends_the_test(self):
        response = self.controller.response
        _first, second = self.start_response()
        self.baseline_until_command()
        for elapsed in range(17, 48):
            self.read_flow(elapsed, second, "nh3_rich", second["nh3_rich"] + 10)
            self.assertTrue(response.active, response.last_message)
            self.mexa(elapsed)
        self.read_flow(48, second, "nh3_rich", second["nh3_rich"] + 10)
        self.assertFalse(response.active)
        self.assertIn("outside for over 30 s", response.last_message)

        self.seq = 0
        self.source = str(uuid.uuid4())
        self.start_response()
        self.baseline_until_command()
        self.read_flow(17, second, "h2_rich", second["h2_rich"] + 10)
        self.assertFalse(response.active)
        self.assertIn("transition envelope", response.last_message)

    def test_invalid_simulated_unlogged_and_gapped_mexa_are_rejected(self):
        variants = [
            ("simulated", {"simulated": True}, "Simulated"),
            ("unvalidated", {"validated": False}, "Restart the analyser reader"),
            ("invalid", {"valid": False, "alarms": ["filter"]}, "filter"),
        ]
        for name, changes, message in variants:
            with self.subTest(name=name):
                self.conditions()
                self.mexa(0, **changes)
                with self.assertRaisesRegex(ValueError, message):
                    self.controller.response.start(confirmed=True)
        self.start_response()
        self.mexa(1)
        self.mexa(2, seq=self.seq + 2)
        self.assertFalse(self.controller.response.active)
        self.assertIn("sequence", self.controller.response.last_message)

    def test_unstable_baseline_times_out_without_actuation(self):
        first, _second = self.conditions()
        self.publish(0, first)
        self.mexa(0)
        clock = [0.0]
        self.controller.response._wall_clock = lambda: clock[0]
        self.controller.response.start(confirmed=True)
        clock[0] = 121.0
        self.controller.response._tick()
        self.assertFalse(self.controller.response.active)
        self.assertIn("baseline", self.controller.response.last_message)
        self.assertEqual(self.drain_commands(), [])

    def test_response_timeout_uses_elapsed_time_across_clock_offset(self):
        clock = [2_000_000_000.0]
        self.controller.response._wall_clock = lambda: clock[0]
        first, _second = self.start_response()
        self.baseline_until_command()
        self.publish(16, first)
        clock[0] += 1.0
        self.controller.response._tick()
        self.assertTrue(self.controller.response.active)

    def test_response_ui_exists_and_confirmation_refusal_sends_nothing(self):
        self.conditions()
        self.mexa(0)
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertGreaterEqual(pane.tabs.indexOf(pane.response_start_button.parentWidget()), -1)
        self.assertEqual(set(pane.response_store_buttons), {"A", "B"})
        self.assertEqual(pane.response_start_button.text(), "Start A → B response test")
        with patch("flow_controller.ui.qt_optimiser.QMessageBox.warning",
                   return_value=QMessageBox.StandardButton.No):
            pane._start_response()
        self.assertFalse(self.controller.response.active)
        self.assertEqual(self.drain_commands(), [])

    def test_settling_limits_are_bounded_remembered_and_fixed_during_a_test(self):
        from PySide6.QtCore import QSettings
        store = QSettings(str(Path(self.directory.name) / "optimiser.ini"),
                          QSettings.Format.IniFormat)

        def fresh():
            controller = OptimiserController(self.session, preferences=store)
            self.addCleanup(controller.shutdown)
            return controller.response

        response = fresh()
        self.assertEqual(response.criteria, ResponseCriteria())
        for name, value in (("stable_drift_rel_amplitude", .009), ("stable_drift_rel_amplitude", .21),
                            ("stable_drift_ppm", .4), ("stable_drift_ppm", 51),
                            ("stable_drift_unit", "SLPM"), ("stable_window_max_s", 19), ("stable_window_max_s", 601),
                            ("stable_confirm_s", 0), ("stable_confirm_s", float("nan")),
                            ("timeout_s", 100)):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                response.set_setting(name, value)
        self.assertEqual(response.criteria, ResponseCriteria())
        response.set_setting("stable_drift_rel_amplitude", .08)
        response.set_setting("stable_window_max_s", 600)
        response.set_setting("stable_confirm_s", 20)
        response.set_setting("stable_drift_unit", "ppm")
        response.set_setting("stable_drift_ppm", 4)
        expected = replace(ResponseCriteria(), stable_drift_rel_amplitude=.08,
                           stable_drift_unit="ppm", stable_drift_ppm=4.0,
                           stable_window_max_s=600.0, stable_confirm_s=20.0)
        self.assertEqual(fresh().criteria, expected)
        store.setValue("response_test/stable_confirm_s", "nonsense")
        self.assertEqual(fresh().criteria, replace(expected, stable_confirm_s=10.0))
        response.reset_settings()
        self.assertEqual(response.criteria, ResponseCriteria())
        self.assertEqual(fresh().criteria, ResponseCriteria())

        self.start_response()
        running = self.controller.response
        for change in (lambda: running.set_setting("stable_confirm_s", 20), running.reset_settings):
            with self.assertRaisesRegex(ValueError, "before changing its limits"):
                change()
        self.assertEqual(running.criteria, ResponseCriteria())

    def test_settling_limits_judge_the_next_test_and_are_saved_with_it(self):
        self.controller.response.set_setting("stable_drift_rel_amplitude", .1)
        self.controller.response.set_setting("stable_confirm_s", 30)
        _first, second = self.start_response()
        self.baseline_until_command()
        self.assertEqual(self.controller.response.detector.criteria,
                         self.controller.response.criteria)
        elapsed = 17
        while self.controller.response.active and elapsed < 120:
            self.publish(elapsed, second)
            self.mexa(elapsed, no_ppm=80 + .02 * math.sin(elapsed))
            elapsed += 1
        run = self.controller.experiment.selected_response_run
        self.assertEqual(run["criteria"]["stable_drift_rel_amplitude"], .1)
        self.assertEqual(run["criteria"]["stable_confirm_s"], 30.0)
        # The 20 s plateau, then the 30 s it had to stay settled.
        self.assertGreaterEqual(elapsed - 17, 50)

    def test_the_response_tab_edits_the_settling_limits_and_locks_them_during_a_test(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        boxes = [pane.response_setting_boxes[name][0] for name in (
            "stable_drift_rel_amplitude", "stable_window_max_s", "stable_confirm_s")]
        self.assertEqual([box.text() for box in boxes], ["5.0 %", "300 s", "10 s"])
        for box, value in zip(boxes, (7.5, 480, 15)):
            box.setValue(value)
        criteria = self.controller.response.criteria
        self.assertAlmostEqual(criteria.stable_drift_rel_amplitude, .075)
        self.assertEqual((criteria.stable_window_max_s, criteria.stable_confirm_s), (480, 15))
        percent, ppm = boxes[0], pane.response_setting_boxes["stable_drift_ppm"][0]
        unit = pane.response_drift_unit
        self.assertEqual((percent.isHidden(), ppm.isHidden()), (False, True))
        unit.setCurrentIndex(unit.findData("ppm"))
        self.assertEqual((percent.isHidden(), ppm.isHidden()), (True, False))
        self.assertEqual(ppm.text(), "1.5 ppm")
        ppm.setValue(4)
        criteria = self.controller.response.criteria
        self.assertEqual((criteria.stable_drift_unit, criteria.stable_drift_ppm), ("ppm", 4))
        boxes += [ppm, unit]
        self.start_response()
        self.assertFalse(any(box.isEnabled() for box in boxes)
                         or pane.response_settings_reset_button.isEnabled())
        self.controller.response.cancel()
        self.assertTrue(all(box.isEnabled() for box in boxes))
        pane.response_settings_reset_button.click()
        self.assertEqual([box.value() for box in boxes[:4]], [5, 300, 10, 1.5])
        self.assertEqual((unit.currentData(), percent.isHidden()), ("percent", False))
        self.assertEqual(self.controller.response.criteria, ResponseCriteria())

    def press_start(self, pane, answer=QMessageBox.StandardButton.Yes):
        with patch("flow_controller.ui.qt_optimiser.QMessageBox.warning",
                   return_value=answer) as asked:
            pane._start_response()
        return asked

    def test_a_refused_start_is_explained_on_the_response_tab_before_any_confirmation(self):
        first = dict(self.targets)
        second = dict(first, nh3_rich=first["nh3_rich"] + 5.0)
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        lane = pane.status.text()
        # The natural order: settle A, store it, settle B, store it, press Start.
        self.publish(0, first)
        pane.response_store_buttons["A"].click()
        self.publish(0, second)
        pane.response_store_buttons["B"].click()
        self.mexa(0)

        asked = self.press_start(pane)
        said = pane.response_status.text()
        self.assertIn("did not start", said)
        self.assertIn("The rig is at condition B", said)
        self.assertIn("set the flows back to condition A", said)
        self.assertIn(f"{first['nh3_rich']:g}", said)
        self.assertIn(theme.WARN, pane.response_status.styleSheet())

        halfway = dict(first, nh3_rich=first["nh3_rich"] + 2.0)
        self.publish(0, halfway)
        self.press_start(pane)
        said = pane.response_status.text()
        self.assertIn("not at stored condition A", said)
        self.assertIn(f"reads {halfway['nh3_rich']:g} SLPM", said)

        self.publish(0, first)
        self.mexa(0, no_ppm=-1.0, valid=False, alarms=["no_out_of_range"])
        self.press_start(pane)
        said = pane.response_status.text()
        self.assertIn("The NO analyser reading cannot be used", said)
        self.assertIn("-1.0 ppm", said)

        asked_again = self.press_start(pane)
        asked.assert_not_called()
        asked_again.assert_not_called()
        self.assertFalse(self.controller.response.active)
        self.assertEqual(self.drain_commands(), [])
        self.assertEqual(pane.status.text(), lane)

        # Once the rig is back at A with a usable reading, the same button starts the test.
        self.mexa(0)
        self.assertTrue(self.press_start(pane).called)
        self.assertTrue(self.controller.response.active)
        self.assertIn("baseline", pane.response_status.text())
        self.assertEqual(pane.response_status.styleSheet(), "")

    def test_a_refused_store_and_a_discarded_run_are_explained_on_the_response_tab(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertEqual(pane.response_start_button.toolTip(), "Store conditions A and B first.")
        units = [unit for unit in self.session.assignments.values() if unit]
        self.session._publish_pass(self.wall, {unit: {"flow": 1.0, "sp": 2.0} for unit in units}, units)
        pane.response_store_buttons["A"].click()
        said = pane.response_status.text()
        self.assertIn("Condition A was not stored", said)
        self.assertIn("reads 1 SLPM with setpoint 2", said)
        self.assertIsNone(self.controller.response.condition("A"))

        first, _second = self.start_response()
        self.assertEqual(pane.response_start_button.toolTip(),
                         "Finish the running calculation, measurement or response test first.")
        self.publish(1, dict(first, nh3_rich=first["nh3_rich"] + 3.0))
        said = pane.response_status.text()
        self.assertTrue(said.startswith("Response measurement discarded"), said)
        self.assertIn("Condition A did not remain settled", said)
        self.assertIn("reads", said)
        self.assertIn(theme.WARN, pane.response_status.styleSheet())
        self.assertEqual(pane.response_start_button.toolTip(), "")

        rebuilt = OptimiserPane(self.controller)
        self.addCleanup(rebuilt.close)
        self.assertIn(theme.WARN, rebuilt.response_status.styleSheet())

    def test_a_real_analyser_cadence_completes_and_progress_says_what_is_awaited(self):
        """A 0.74 s cycle puts no two readings a whole number of seconds apart."""
        first, second = self.start_response()
        said = []
        self.controller.response.progress.connect(said.append)
        elapsed = 0.0
        while self.controller.response.phase == "baseline" and elapsed < 60:
            elapsed += 0.74
            self.publish(elapsed, first)
            self.mexa(elapsed, no_ppm=50.0)
        self.assertEqual(self.controller.response.phase, "response",
                         self.controller.response.last_message)
        self.assertTrue(any("Waiting: " in text and "baseline needs 6 over 15 s" in text
                            for text in said), said[:3])
        command = elapsed
        while self.controller.response.phase == "response" and elapsed - command < 120:
            elapsed += 0.74
            self.publish(elapsed, second)
            self.mexa(elapsed, no_ppm=round(50 + 50 * (1 - math.exp(-(elapsed - command) / 2.0))))
        self.assertEqual(self.controller.response.phase, "complete",
                         self.controller.response.last_message)
        self.assertTrue(any("plateau has" in text for text in said))
        run = self.controller.experiment.selected_response_run
        self.assertLess(run["command_to_stable_s"], 20)
        self.assertEqual(run["recommended_delay_s"] % 5, 0)

    def test_clock_offset_in_either_direction_completes_without_discarding(self):
        """A flow PC ahead of or behind the analyser PC still finishes accurately."""
        for offset_s in (3.5, -0.7):
            with self.subTest(offset_s=offset_s):
                self.seq = 0
                self.source = str(uuid.uuid4())
                first, second = self.start_response()

                def mexa_skewed(true_s, no_ppm):
                    # Analyser clock is behind this PC by offset_s.
                    self.wall = datetime(2026, 8, 27, 12) + timedelta(seconds=true_s)
                    self.seq += 1
                    packet = make_packet(
                        simulated_cycle(self.seq), self.source, self.seq,
                        simulated=False, validated=True, dry=True, cycle_s=0.7)
                    acquired = self.wall - timedelta(seconds=offset_s)
                    packet["acquired_at"] = acquired.astimezone(timezone.utc).isoformat()
                    packet["no_ppm"] = no_ppm
                    sample = ReceivedSample(
                        packet, self.wall.astimezone(timezone.utc).isoformat(),
                        time.monotonic(), str(Path(self.directory.name) / "received.jsonl"))
                    self.session.mexa.latest = sample
                    self.session.mexa.sample_received.emit(sample)

                elapsed = 0.0
                while self.controller.response.phase == "baseline" and elapsed < 60:
                    elapsed += 1.0
                    self.publish(elapsed, first)
                    mexa_skewed(elapsed, 50.0)
                self.assertEqual(self.controller.response.phase, "response")
                command = elapsed
                # Ramp finishes late enough that, with +3.5 s offset, raw
                # flow_reached_at on this PC's clock exceeds stable_window_end
                # on the analyser PC's clock.
                while self.controller.response.phase == "response" and elapsed - command < 90:
                    elapsed += 1.0
                    since = elapsed - command
                    flow_target = second if since >= 21.0 else dict(
                        first, nh3_rich=first["nh3_rich"] + 5.0 * min(1.0, since / 21.0))
                    self.publish(elapsed, flow_target)
                    mexa_skewed(elapsed, 95.0 if since >= 2.0 else 50.0)
                self.assertEqual(self.controller.response.phase, "complete",
                                 self.controller.response.last_message)
                run = self.controller.experiment.selected_response_run
                self.assertGreaterEqual(run["flow_to_stable_s"], 0.0)
                self.assertTrue(any(row["flow_stable"] for row in run["raw_samples"]))

    def test_timeouts_and_envelope_discards_say_what_was_missing(self):
        clock = [0.0]
        self.controller.response._wall_clock = lambda: clock[0]
        first, second = self.start_response()
        for tick in range(1, 20):
            self.publish(tick, first)
            self.mexa(tick, no_ppm=50.0 + 3.0 * tick)
        clock[0] = 121.0
        self.controller.response._tick()
        said = self.controller.response.last_message
        self.assertIn("stable NO baseline was not found within 120 seconds", said)
        self.assertRegex(said, r"drifting \d+\.\d ppm over \d+ s \(limit")

        self.seq = 0
        self.source = str(uuid.uuid4())
        self.publish(0, first)
        self.mexa(0)
        clock[0] = 0.0
        self.controller.response.start(confirmed=True)
        self.baseline_until_command()
        self.publish(16, second)
        clock[0] += 901.0
        self.controller.response._tick()
        said = self.controller.response.last_message
        self.assertIn("No stable NO plateau was accepted within 900 seconds", said)
        self.assertIn("no sustained NO change yet", said)

        self.seq = 0
        self.source = str(uuid.uuid4())
        self.publish(0, first)
        self.mexa(0)
        self.controller.response.start(confirmed=True)
        self.baseline_until_command()
        overshoot = dict(second, nh3_rich=second["nh3_rich"] * 1.1)
        self.publish(17, overshoot)
        said = self.controller.response.last_message
        self.assertIn("left the confirmed A-to-B transition envelope", said)
        self.assertIn(f"read {overshoot['nh3_rich']:g} SLPM", said)
        self.assertIn("it may be", said)
        self.assertEqual(self.drain_commands(), [("A", second["nh3_rich"])] * 2)

    def test_calibrated_delay_excludes_transient_samples_and_records_provenance(self):
        self.conditions()
        run = self.controller.experiment.record_response_run(self.response_run(delay=5))
        self.publish(0, self.targets)
        self.mexa(0, no_ppm=10)
        self.controller.start_window(True, live=True)
        self.assertIsNotNone(self.controller.settle_wait)
        self.assertIsNone(self.controller.capture)
        self.mono += 4
        self.mexa(4, no_ppm=999)
        self.controller._check_live_freshness()
        self.assertIsNone(self.controller.mexa_capture)
        self.mono += 1
        self.publish(5, self.targets)
        self.controller._check_live_freshness()
        self.assertIsNotNone(self.controller.mexa_capture)
        self.mexa(5, no_ppm=100)
        for second, value in ((7, 102), (10, 104)):
            self.publish(second, self.targets)
            self.mexa(second, no_ppm=value)
        window = self.controller.finish_window()
        self.assertEqual(window["mexa"]["no_ppm"], 102)
        self.assertEqual(window["pre_window_delay_s"], 5)
        self.assertEqual(window["response_run_id"], run["id"])
        self.assertEqual(window["total_observation_s"], 10)
        # The test's folder keeps the transient too, marked apart from the averaged window.
        folder = case_folder(self.controller.experiment.path, 1)
        with (folder / "raw.csv").open(encoding="utf-8-sig", newline="") as handle:
            raw = [(row["no_ppm"], row["phase"]) for row in csv.DictReader(handle)]
        self.assertEqual(raw, [("999", "response delay"), ("100", "window"),
                               ("102", "window"), ("104", "window")])
        with (folder / "flow_log.csv").open(encoding="utf-8-sig", newline="") as handle:
            phases = [row["phase"] for row in csv.DictReader(handle)]
        self.assertEqual(phases, ["response delay", "window", "window", "window"])

    def test_delay_cancellation_and_freshness_fault_discard_cleanly(self):
        self.conditions()
        self.controller.experiment.record_response_run(self.response_run(delay=5))
        for fault in ("cancel", "link", "stale"):
            with self.subTest(fault=fault):
                self.publish(0, self.targets)
                self.mexa(0)
                self.controller.start_window(True, live=True)
                if fault == "cancel":
                    self.controller.cancel_window()
                elif fault == "link":
                    self.session.mexa.interrupted.emit("lost")
                else:
                    self.wall += timedelta(seconds=6)
                    self.controller._check_live_freshness()
                self.assertIsNone(self.controller.settle_wait)
                self.assertIsNone(self.controller.capture)
                self.assertIsNone(self.controller.mexa_capture)
                self.assertIsNone(self.controller.experiment.pending["window"])
                self.assertEqual(self.drain_commands(), [])


if __name__ == "__main__":
    unittest.main()
