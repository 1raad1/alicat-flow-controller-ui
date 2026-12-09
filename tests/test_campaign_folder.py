"""The campaign folder: one folder per tested case, and importing those folders elsewhere."""

import csv
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from flow_controller.core import campaign_export
from flow_controller.core.campaign_export import (campaign_folder, initial_test_folders,
                                                  new_campaign_path)
from flow_controller.core.optimisation import Experiment
from flow_controller.core.optimiser_controller import OptimiserController
from flow_controller.core.session import FlowSession, MODE_STAGED
from flow_controller.domain.bayesian import SearchConfig
from mexa_bridge.protocol import simulated_cycle
from mexa_bridge.records import ReceivedSample, make_packet


def read(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return reader.fieldnames, list(reader)


class CampaignFolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        preferences = patch.dict(os.environ, {
            "FLOW_CONTROLLER_UNIT_PREFS": str(self.root / "units.json"),
            "FLOW_CONTROLLER_COMBUSTION_PREFS": str(self.root / "combustion.json"),
        })
        preferences.start()
        self.addCleanup(preferences.stop)
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        session.unit_prefs = {}
        session.log_dir = self.root
        session.selection = {"A": ("NH3", "Zone 1"), "B": ("H2", "Zone 1"),
                             "C": ("Air", "Zone 1"), "D": ("Air", "Zone 2"),
                             "P": ("CH4", "Pilot")}
        session._rebuild_assignments()
        session.set_operating_mode(MODE_STAGED)
        session.is_monitoring = True
        session.controllers_connected = True
        session.poll_interval_s = 1
        self.session = session
        self.controller = OptimiserController(session)
        self.settings = SearchConfig(10, ((.15, .65), (1.05, 1.6), (.5, .85)),
                                     initial_points=4, window_seconds=5)
        self.path = self.root / "burner.fcbo.json"
        self.controller.create(self.path, self.settings)
        self.point = [.3, 1.2, .7]
        self.controller.experiment.add_trial({"point": self.point, "method": "test"})
        self.targets = self.settings.targets(self.point)
        self.clock = datetime(2026, 8, 27, 12)
        clock = patch("flow_controller.core.optimiser_controller.datetime")
        clock.start().now.side_effect = lambda: self.clock
        self.addCleanup(clock.stop)
        self.addCleanup(self._shutdown)
        self.publish(0)

    def _shutdown(self):
        self.controller.shutdown()
        self.session.is_monitoring = False
        self.session.controllers_connected = False
        self.session.shutdown()

    def publish(self, seconds):
        self.clock = datetime(2026, 8, 27, 12) + timedelta(seconds=seconds)
        samples = {unit: {"flow": self.targets.get(role, 0), "sp": self.targets.get(role, 0),
                          "press": 1.5, "temp": 21.0}
                   for role, unit in self.session.assignments.items() if unit}
        self.session._publish_pass(self.clock, samples, list(samples))

    def analyser(self, seq):
        packet = make_packet(simulated_cycle(seq), str(uuid.UUID(int=7)), seq, simulated=False,
                             validated=True, dry=True, cycle_s=.7)
        self.controller._mexa_sample(ReceivedSample(packet, packet["acquired_at"],
                                                    time.monotonic(), "received.jsonl"))

    def measure(self, start=0):
        self.controller.start_window(True)
        self.publish(start + 2)
        self.publish(start + 5)
        self.controller.finish_window()

    @property
    def test_one(self):
        return self.root / "burner" / "burner test 001"

    # -- where things go -----------------------------------------------------
    def test_a_new_campaign_is_a_folder_of_its_own(self):
        chosen = self.root / "elsewhere" / "rig.fcbo.json"
        self.assertEqual(new_campaign_path(chosen), self.root / "elsewhere" / "rig" / "rig.fcbo.json")
        self.assertEqual(new_campaign_path(self.root / "rig"), self.root / "rig" / "rig.fcbo.json")
        # Choosing a file already inside its folder does not nest another one.
        inside = self.root / "rig" / "rig.fcbo.json"
        self.assertEqual(new_campaign_path(inside), inside)
        self.assertEqual(campaign_folder(inside), self.root / "rig")
        # A campaign saved before folders existed gets one beside it.
        self.assertEqual(campaign_folder(self.path), self.root / "burner")
        self.assertTrue((self.root / "burner" / "initial tests").is_dir())

    # -- one folder per test ------------------------------------------------
    def test_a_saved_window_gets_a_folder_with_raw_processed_and_flow_log(self):
        self.measure()
        self.assertEqual(sorted(path.name for path in self.test_one.iterdir()),
                         ["flow_log.csv", "processed.csv", "raw.csv", "test.json"])
        trial = self.controller.experiment.trials[0]

        header, rows = read(self.test_one / "flow_log.csv")
        self.assertEqual(header[:5], ["test", "trial_id", "phase", "timestamp_utc", "timestamp"])
        self.assertIn("NH3_Zone1_UA_flow", header)
        self.assertIn("phi_global_live", header)
        self.assertFalse(any(column.startswith("mexa_") for column in header))
        # Every pass of the window, whether or not the acquisition log was on.
        self.assertFalse(self.session.logging_active)
        self.assertEqual(len(rows), 3)
        self.assertEqual({row["phase"] for row in rows}, {"window"})
        self.assertEqual({row["trial_id"] for row in rows}, {trial["id"]})
        self.assertEqual(rows[0]["timestamp"], "2026-08-27 12:00:00.000")
        self.assertEqual(float(rows[1]["NH3_Zone1_UA_flow"]), round(self.targets["nh3_rich"], 4))
        self.assertEqual(rows[1]["NH3_Zone1_UA_press"], "1.5000")

        # The result is not in yet: processed says so, and raw has no average.
        _header, processed = read(self.test_one / "processed.csv")
        self.assertEqual([(row["test"], row["status"]) for row in processed], [("1", "pending")])
        self.assertEqual(read(self.test_one / "raw.csv")[1], [])

        self.controller.complete(100, 10, basis_confirmed=True)
        _header, processed = read(self.test_one / "processed.csv")
        self.assertEqual(processed[0]["status"], "completed")
        self.assertTrue(float(processed[0]["corrected_no_ppm"]) > 0)
        _header, raw = read(self.test_one / "raw.csv")
        self.assertEqual([(row["phase"], row["source"], row["no_ppm"], row["o2_percent"])
                          for row in raw], [("entered average", "manual", "100.0", "10.0")])
        record = json.loads((self.test_one / "test.json").read_text(encoding="utf-8"))
        self.assertEqual(record["trial"], self.controller.experiment.trials[0])
        self.assertEqual(record["campaign"]["id"], self.controller.experiment.data["id"])

        # The campaign folder has the whole table, one row per test, kept current.
        table = self.root / "burner" / "processed.csv"
        self.controller.experiment.add_trial({"point": [.4, 1.3, .6], "method": "test"})
        header, rows = read(table)
        self.assertEqual([(row["test"], row["status"]) for row in rows],
                         [("1", "completed"), ("2", "pending")])
        self.assertEqual(header, read(self.test_one / "processed.csv")[0])
        self.assertFalse((self.root / "burner" / "burner test 002").exists())

    def test_every_analyser_record_of_the_window_is_in_raw(self):
        self.controller.start_window(True)
        self.analyser(1)
        self.publish(2)
        self.analyser(2)
        self.publish(5)
        self.controller.finish_window()
        self.analyser(3)  # after the window: not this test's
        header, raw = read(self.test_one / "raw.csv")
        self.assertIn("co2_percent", header)
        self.assertIn("raw_channels", header)
        self.assertEqual([(row["seq"], row["phase"], row["source"]) for row in raw],
                         [("1", "window", "mexa_stream"), ("2", "window", "mexa_stream")])

    def test_a_discarded_window_leaves_nothing_behind(self):
        self.controller.start_window(True)
        self.publish(2)
        self.controller.cancel_window()
        self.assertFalse(self.test_one.exists())
        self.publish(20)
        self.measure(start=20)
        _header, rows = read(self.test_one / "flow_log.csv")
        self.assertEqual([row["timestamp"][-12:] for row in rows],
                         ["12:00:20.000", "12:00:22.000", "12:00:25.000"])

    # -- importing test folders into another campaign -----------------------
    def test_test_folders_pasted_into_initial_tests_are_imported(self):
        self.measure()
        self.controller.complete(100, 10, basis_confirmed=True)
        source = self.controller.experiment

        second = new_campaign_path(self.root / "second.fcbo.json")
        self.controller.create(second, self.settings)
        initial = self.root / "second" / "initial tests"
        shutil.copytree(self.test_one, initial / "burner test 001")
        self.assertEqual(self.controller.import_initial_tests(), 1)

        experiment = self.controller.experiment
        trial = experiment.trials[0]
        self.assertEqual(trial["imported_from"]["experiment_id"], source.data["id"])
        self.assertEqual(trial["imported_from"]["file"], "burner.fcbo.json")
        self.assertEqual(trial["result"]["no_ppm"], 100)
        copied = self.root / "second" / "second test 001"
        _header, rows = read(copied / "flow_log.csv")
        self.assertEqual(len(rows), 3)
        self.assertEqual({(row["test"], row["trial_id"]) for row in rows}, {("1", trial["id"])})
        _header, raw = read(copied / "raw.csv")
        self.assertEqual([row["phase"] for row in raw], ["entered average"])

        # The same folder is not taken twice, and a whole campaign folder can be pasted in.
        shutil.copytree(self.root / "burner", initial / "burner")
        self.assertEqual(len(initial_test_folders(second)), 2)
        self.assertEqual(self.controller.import_initial_tests(), 0)
        self.assertIn("2 × This test is already in this campaign.", self.controller.last_message)
        # It survives a reload.
        self.assertEqual(len(Experiment.load(second).trials), 1)

    def test_an_unreadable_test_folder_is_reported_and_the_rest_imported(self):
        self.measure()
        self.controller.complete(100, 10, basis_confirmed=True)
        second = new_campaign_path(self.root / "second.fcbo.json")
        self.controller.create(second, self.settings)
        initial = self.root / "second" / "initial tests"
        shutil.copytree(self.test_one, initial / "good")
        (initial / "broken").mkdir()
        (initial / "broken" / "test.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.controller.import_initial_tests(), 1)
        self.assertIn("Not read: broken: test.json is not valid JSON.", self.controller.last_message)

    def test_an_empty_initial_tests_folder_says_where_to_put_them(self):
        self.controller.experiment.invalidate("not needed")
        self.assertEqual(self.controller.import_initial_tests(), 0)
        self.assertIn("No test folders in", self.controller.last_message)
        self.assertIn("initial tests", self.controller.last_message)

    # -- a file open in Excel ------------------------------------------------
    def test_a_locked_file_never_stops_the_save_and_is_retried(self):
        self.measure()
        real = os.replace

        def locked(source, target):
            if Path(target).name == "processed.csv":
                raise PermissionError(13, "Permission denied")
            return real(source, target)

        with patch.object(campaign_export.os, "replace", side_effect=locked):
            self.controller.complete(100, 10, basis_confirmed=True)
        self.assertEqual(Experiment.load(self.path).trials[0]["status"], "completed")
        self.assertIn("Could not update the campaign folder", self.controller.last_message)
        self.assertIn("Permission denied", self.controller.last_message)
        self.assertEqual(read(self.test_one / "processed.csv")[1][0]["status"], "pending")

        self.assertIsNone(self.controller.experiment.refresh_exports())
        self.assertEqual(read(self.test_one / "processed.csv")[1][0]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
