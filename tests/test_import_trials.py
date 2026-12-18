"""Tests imported from earlier campaigns."""

from copy import deepcopy
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import tempfile
import unittest

import numpy as np

from flow_controller.core.optimisation import (
    Experiment, IMPORT_METHOD, MeasurementWindow, validate_import_record)
from flow_controller.domain.bayesian import SearchConfig, corrected_no, suggest
from flow_controller.domain.convergence import replicate_noise
from flow_controller.domain.rql import stage1_bulk_velocity
from tests import test_qt_optimiser as qt_base
from tests.test_pressure_integration import dual_pressure_for
from tests.test_velocity_mapping import AREA_MM2


BOUNDS = ((.15, .65), (1.05, 1.6), (.5, .85))
POINTS = ([.3, 1.2, .7], [.4, 1.3, .6], [.5, 1.5, .8], [.2, 1.1, .55], [.6, 1.4, .75])


def campaign_config(**changes):
    values = dict(power_kw=10, bounds=BOUNDS, initial_points=4, window_seconds=5,
                  candidate_pool_size=128)
    values.update(changes)
    return SearchConfig(**values)


def run_test(experiment, point, no_ppm, o2_percent=10, *, repeat_of=None, loudness=1.0,
             with_pressure=True):
    """Record one completed test at ``point`` with flows exactly on target."""
    suggestion = {"point": list(point), "method": "test"}
    if repeat_of is not None:
        suggestion["repeat_of"] = repeat_of
    trial = experiment.add_trial(suggestion)
    targets = experiment.config.targets(point)
    window = MeasurementWindow(experiment.config, targets, {})
    start = datetime(2026, 9, 3, 12) + timedelta(minutes=trial["number"])
    for seconds in (0, 2, 5):
        window.add(start + timedelta(seconds=seconds), targets)
    experiment.record_window(window.finish())
    if with_pressure:
        pressure = dual_pressure_for(experiment)
        for item in pressure["transducers"]:
            item["metrics"]["rms_pa"] *= loudness
        experiment.attach_pressure(pressure)
    experiment.complete(no_ppm, o2_percent)
    return experiment.trials[-1]


def campaign(folder, name, config, points=POINTS, with_pressure=True):
    experiment = Experiment.create(Path(folder) / name, config)
    for index, point in enumerate(points):
        run_test(experiment, point, 40 + 12 * index, loudness=1 + .08 * index,
                 with_pressure=with_pressure)
    return experiment


class ImportEarlierTestsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = temporary.name
        self.source = campaign(self.folder, "earlier.json", campaign_config())

    def target(self, name="new.json", **changes):
        return Experiment.create(Path(self.folder) / name, campaign_config(**changes))

    def test_completed_tests_become_training_data(self):
        target = self.target(bounds=((.15, .55),) + BOUNDS[1:], reference_o2=3)
        imported, skipped = target.import_trials(self.source.path)
        self.assertEqual([trial["imported_from"]["trial_number"] for trial in imported], [1, 2, 3, 4])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0][0], 5)
        self.assertIn("outside the campaign bounds", skipped[0][1])
        reloaded = Experiment.load(target.path)
        self.assertEqual(reloaded.data, json.loads(json.dumps(target.data)))
        self.assertEqual((reloaded.imported_count, reloaded.completed_count), (4, 0))
        self.assertFalse(reloaded.plan_reached)
        for trial, original in zip(reloaded.trials, self.source.trials):
            origin = trial["imported_from"]
            validate_import_record(origin)
            self.assertEqual((trial["status"], trial["method"]), ("completed", IMPORT_METHOD))
            self.assertEqual((origin["experiment_id"], origin["trial_id"], origin["file"]),
                             (self.source.data["id"], original["id"], "earlier.json"))
            self.assertEqual(origin["source_point"], original["point"])
            self.assertNotEqual(trial["id"], original["id"])
            np.testing.assert_allclose(trial["point"], original["point"])
            self.assertEqual(trial["window"], original["window"])
            self.assertEqual(trial["pressure"], original["pressure"])
            # Raw readings are kept; the correction uses the new reference O2.
            self.assertEqual(trial["result"]["no_ppm"], original["result"]["no_ppm"])
            self.assertAlmostEqual(trial["result"]["corrected_no"], corrected_no(
                original["result"]["no_ppm"], original["result"]["o2_percent"], 3)[0])
            self.assertNotAlmostEqual(trial["result"]["corrected_no"],
                                      original["result"]["corrected_no"])
            self.assertEqual(trial["condition_log"]["suggestion"]["imported_from"], origin)
            for key in ("expected_improvement", "predicted_no"):
                self.assertNotIn(key, trial)
        self.assertEqual(reloaded.data["pressure_signature"], self.source.data["pressure_signature"])
        # Four imported tests complete the initial design, so the model chooses next.
        answer = suggest(reloaded.config, reloaded.trials, seed=2)
        self.assertEqual(answer["method"], "Bayesian noisy expected improvement")
        self.assertEqual(answer["training_trial_count"], 4)
        self.assertEqual(reloaded.convergence()["state"], "insufficient")

    def test_a_test_is_never_imported_twice(self):
        target = self.target()
        self.assertEqual(len(target.import_trials(self.source.path)[0]), 5)
        imported, skipped = target.import_trials(self.source.path)
        self.assertEqual(imported, [])
        self.assertEqual({reason for _number, reason in skipped},
                         {"This test is already in this campaign."})
        # Through a third campaign the tests keep their original identity.
        third = self.target("third.json")
        chained, _ = third.import_trials(target.path)
        self.assertEqual([trial["imported_from"]["experiment_id"] for trial in chained],
                         [self.source.data["id"]] * 5)
        Experiment.load(third.path)
        self.assertEqual(third.import_trials(self.source.path)[0], [])
        self.assertEqual(self.source.import_trials(third.path)[0], [])

    def test_tests_recorded_at_other_fixed_settings_are_skipped(self):
        for changes, reason in (({"power_kw": 12}, "thermal input .* differs"),
                                ({"split_rich": .8}, "fuel split .* differs"),
                                ({"window_seconds": 30}, "too short")):
            with self.subTest(changes=changes):
                target = self.target(f"{reason[:5]}.json", **changes)
                imported, skipped = target.import_trials(self.source.path)
                self.assertEqual(imported, [])
                self.assertEqual(len(skipped), 5)
                self.assertTrue(all(re.search(reason, text) for _number, text in skipped), skipped)
                self.assertEqual(target.trials, [])

    def test_import_needs_another_file_and_no_pending_test(self):
        target = self.target()
        with self.assertRaisesRegex(ValueError, "its own tests"):
            target.import_trials(target.path)
        with self.assertRaisesRegex(ValueError, "Invalid experiment file|Expecting"):
            broken = Path(self.folder) / "broken.json"
            broken.write_text("{", encoding="utf-8")
            target.import_trials(broken)
        target.add_trial({"point": POINTS[0], "method": "test"})
        with self.assertRaisesRegex(ValueError, "pending test"):
            target.import_trials(self.source.path)

    def test_measured_velocity_places_an_imported_test_in_a_velocity_campaign(self):
        velocities = [stage1_bulk_velocity(trial["window"]["mean_flows"], AREA_MM2)
                      for trial in self.source.trials]
        low, high = sorted(velocities)[1] - .01, max(velocities) + .01
        target = self.target(throughput="bulk_velocity", inlet_area_mm2=AREA_MM2,
                             bounds=BOUNDS + ((low, high),), initial_points=5)
        imported, skipped = target.import_trials(self.source.path)
        self.assertEqual(len(imported), 4)
        self.assertRegex(skipped[0][1], "bulk velocity .* is outside the campaign bounds")
        for trial in imported:
            number = trial["imported_from"]["trial_number"]
            self.assertEqual(len(trial["point"]), 4)
            self.assertAlmostEqual(trial["point"][3], velocities[number - 1])
            self.assertEqual(trial["imported_from"]["source_variable_names"],
                             ["h2_fraction", "phi_stage1", "phi_overall"])
        Experiment.load(target.path)

    def test_tests_are_imported_with_or_without_pressure(self):
        plain = campaign(self.folder, "plain.json", campaign_config(), POINTS[:2], with_pressure=False)
        target = Experiment.create(Path(self.folder) / "mixed.json", campaign_config())
        imported, skipped = target.import_trials(plain.path)
        self.assertEqual((len(imported), skipped), (2, []))
        imported, skipped = target.import_trials(self.source.path)
        self.assertEqual((len(imported), skipped), (5, []))
        self.assertEqual([bool(trial.get("pressure")) for trial in target.trials],
                         [False, False, True, True, True, True, True])
        reloaded = Experiment.load(target.path)
        answer = suggest(reloaded.config, reloaded.trials, seed=1)
        self.assertEqual(answer["method"], "Bayesian noisy expected improvement")
        self.assertEqual(answer["training_trial_count"], 7)

    def test_pressure_that_does_not_fit_the_campaign_is_dropped_not_skipped(self):
        other = Experiment.create(Path(self.folder) / "other.json", campaign_config())
        trial = other.add_trial({"point": POINTS[0], "method": "test"})
        targets = other.config.targets(POINTS[0])
        window = MeasurementWindow(other.config, targets, {})
        for seconds in (0, 2, 5):
            window.add(datetime(2026, 9, 4, 9) + timedelta(seconds=seconds), targets)
        other.record_window(window.finish())
        pressure = dual_pressure_for(other)
        pressure["transducers"][0]["calibration_id"] = "recalibrated"
        other.attach_pressure(pressure)
        other.complete(55, 10)
        self.assertEqual(trial["number"], 1)
        target = self.target()
        target.import_trials(self.source.path)
        imported, skipped = target.import_trials(other.path)
        self.assertEqual(skipped, [])
        self.assertEqual(len(imported), 1)
        self.assertNotIn("pressure", imported[0])
        self.assertEqual(imported[0]["result"]["no_ppm"], 55)
        reloaded = Experiment.load(target.path)
        self.assertEqual([bool(item.get("pressure")) for item in reloaded.trials],
                         [True] * 5 + [False])
        self.assertEqual(reloaded.data["pressure_signature"], self.source.data["pressure_signature"])

    def test_repeats_stay_grouped(self):
        repeated = campaign(self.folder, "repeated.json", campaign_config(), POINTS[:2])
        first = repeated.trials[0]
        run_test(repeated, first["point"], 44, repeat_of=first["id"])
        target = self.target()
        imported, _ = target.import_trials(repeated.path)
        self.assertEqual(imported[2]["repeat_of"], imported[0]["id"])
        self.assertEqual(replicate_noise(target.trials)[1], 1)
        Experiment.load(target.path)

    def test_an_edited_imported_test_is_rejected_on_load(self):
        target = self.target()
        target.import_trials(self.source.path)
        saved = json.loads(target.path.read_text(encoding="utf-8"))
        for change in (lambda trial: trial["point"].__setitem__(0, .31),
                       lambda trial: trial["imported_from"].pop("file_sha256"),
                       lambda trial: trial["imported_from"].update(trial_id="someone-else"),
                       lambda trial: trial["result"].update(corrected_no=1.0)):
            data = deepcopy(saved)
            change(data["trials"][0])
            target.path.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(change=change), self.assertRaises(ValueError):
                Experiment.load(target.path)
        duplicate = deepcopy(saved)
        duplicate["trials"][1]["imported_from"] = deepcopy(duplicate["trials"][0]["imported_from"])
        target.path.write_text(json.dumps(duplicate), encoding="utf-8")
        with self.assertRaises(ValueError):
            Experiment.load(target.path)

    def test_export_names_the_source_of_each_imported_test(self):
        target = self.target()
        target.import_trials(self.source.path)
        run_test(target, [.35, 1.25, .65], 70)
        destination = Path(self.folder) / "new.csv"
        target.export_csv(destination)
        with destination.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual((rows[0]["imported_from_file"], rows[0]["imported_from_test"],
                          rows[0]["imported_from_trial_id"]),
                         ("earlier.json", "1", self.source.trials[0]["id"]))
        self.assertEqual(rows[0]["method"], IMPORT_METHOD)
        self.assertEqual((rows[5]["imported_from_file"], rows[5]["imported_from_test"]), ("", ""))
        self.assertEqual((target.imported_count, target.completed_count), (5, 1))


class QtImportTests(unittest.TestCase):
    setUpClass = classmethod(qt_base.QtOptimiserTests.setUpClass.__func__)
    setUp = qt_base.QtOptimiserTests.setUp
    cleanup_session = qt_base.QtOptimiserTests.cleanup_session
    publish = qt_base.QtOptimiserTests.publish

    def test_window_imports_earlier_tests_and_reports_them(self):
        from flow_controller.ui.qt_optimiser import OptimiserPane
        folder = self.directory.name
        source = campaign(folder, "earlier.fcbo.json", campaign_config())
        self.controller.create(Path(folder) / "new.fcbo.json",
                               campaign_config(bounds=((.15, .55),) + BOUNDS[1:]))
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertTrue(pane.import_trials_button.isEnabled())
        missing = Path(folder) / "missing.fcbo.json"
        self.assertEqual(self.controller.import_trials([source.path, missing]), 4)
        message = self.controller.last_message
        self.assertIn("Imported 4 earlier tests", message)
        self.assertIn("Skipped 1: 1 × Measured H2 fraction 0.6 is outside", message)
        self.assertIn("Not read: missing.fcbo.json", message)
        self.assertEqual(pane.history.count(), 4)
        self.assertIn("· imported", pane.history.item(0).text())
        self.assertIn("Combustor", pane.history.item(0).text())
        self.assertIn("0 tests completed · 4 imported", pane.plan_status.text())
        self.assertTrue(pane.ask_button.isEnabled())
        self.controller.experiment.add_trial({"point": POINTS[0], "method": "test"})
        pane.refresh()
        self.assertFalse(pane.import_trials_button.isEnabled())
        with self.assertRaisesRegex(ValueError, "pending test"):
            self.controller.import_trials([source.path])


if __name__ == "__main__":
    unittest.main()
