"""The dummy-rig rehearsal: its synthetic burner, and the real app running on it."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demos"))

import rehearsal  # noqa: E402  (importing it changes nothing; build() does)
from flow_controller.core.optimisation import Experiment  # noqa: E402
from flow_controller.domain.bayesian import SearchConfig  # noqa: E402


class DummyBurnerTests(unittest.TestCase):
    def setUp(self):
        self.config = SearchConfig(8, ((.1, .6), (1.1, 1.9), (.5, .85)), initial_points=4)

    def test_burner_recovers_the_condition_the_flows_were_calculated_for(self):
        point = [.3, 1.4, .7]
        raw, o2, condition = rehearsal.burner(self.config.targets(point))
        for name, expected in zip(("h2_fraction", "phi_stage1", "phi_overall"), point):
            self.assertAlmostEqual(condition[name], expected, places=6)
        self.assertAlmostEqual(condition["power_kw"], 8, places=6)
        self.assertAlmostEqual(condition["split_rich"], 1, places=6)
        self.assertTrue(0 < o2 < 20.9)
        # The app's oxygen correction returns the hidden value at 15% O2.
        self.assertAlmostEqual(raw * (20.9 - 15) / (20.9 - o2), rehearsal.hidden_no(**condition))

    def test_no_flame_reads_air(self):
        raw, o2, condition = rehearsal.burner({})
        self.assertEqual(raw, 0)
        self.assertIsNone(condition)
        self.assertGreater(o2, 20.9)  # so the app refuses the reading, as it would in air

    def test_hidden_minimum_lies_inside_the_limits_and_follows_the_reference(self):
        value, named = rehearsal.hidden_minimum(self.config, samples=4000)
        for (low, high), name in zip(self.config.bounds, ("h2_fraction", "phi_stage1", "phi_overall")):
            self.assertTrue(low <= named[name] <= high)
        self.assertAlmostEqual(value, rehearsal.hidden_no(**named))
        other = SearchConfig(8, self.config.bounds, initial_points=4, reference_o2=3)
        self.assertAlmostEqual(rehearsal.hidden_minimum(other, samples=4000)[0],
                               value * (20.9 - 3) / (20.9 - 15))


SCRIPT = textwrap.dedent("""
    import os, sys, time
    sys.path.insert(0, sys.argv[1])
    sys.path.insert(0, os.path.join(sys.argv[1], "demos"))
    from PySide6.QtWidgets import QApplication
    import rehearsal
    from flow_controller.domain.bayesian import SearchConfig

    app = QApplication([])
    window = rehearsal.build()
    session, controller = window.session, window.optimiser

    def wait(condition, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not condition():
            app.processEvents()
            time.sleep(.02)
        assert condition()

    try:
        assert session.unit_prefs["A"]["max_flow"] == 100
        wait(lambda: len(session.latest_samples()) == len(rehearsal.UNITS))
        session.queue_setpoint("A", 12.5)
        wait(lambda: abs(session.latest_samples()["A"]["flow"] - 12.5) < .1)
        wait(lambda: session.mexa.latest is not None)
        assert session.mexa.status == "MEXA live", session.mexa.status
        assert session.mexa.latest.log_path
        controller.create(sys.argv[2], SearchConfig(8, ((.1, .6), (1.1, 1.9), (.5, .85)),
                                                    initial_points=4))
        controller.ask()
        wait(lambda: controller.experiment.pending is not None and controller.worker is None, 60)
        controller.prepare_targets()
        window.operation_tab.send_all()
        wait(lambda: window.dummy_analyser.condition is not None)
        print("REHEARSAL-OK", flush=True)
    finally:
        session.is_monitoring = False
        time.sleep(.3)
        controller.shutdown()
        session.shutdown()
        os._exit(0)
""")


class RehearsalApplicationTests(unittest.TestCase):
    def test_real_window_runs_on_the_dummy_rig_and_its_files_stay_apart(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            campaign = folder / "rehearsal.fcbo.json"
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen",
                               FLOW_CONTROLLER_REHEARSAL_DIR=str(folder / "data"))
            done = subprocess.run([sys.executable, "-c", SCRIPT, str(ROOT), str(campaign)],
                                  env=environment, capture_output=True, text=True, timeout=180)
            self.assertIn("REHEARSAL-OK", done.stdout, done.stdout + done.stderr)
            self.assertIn(rehearsal.SCHEMA_TAG, campaign.read_text(encoding="utf-8"))
            # The normal application must refuse a rehearsal campaign file.
            with self.assertRaises(ValueError):
                Experiment.load(campaign)
            self.assertTrue((folder / "data" / "unit_prefs.json").exists())


if __name__ == "__main__":
    unittest.main()
