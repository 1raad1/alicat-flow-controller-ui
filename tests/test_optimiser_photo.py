"""A burner photo with each Bayesian measurement window, with no camera attached."""

import csv
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QApplication, QLabel

from flow_controller.core.optimisation import Experiment
from flow_controller.core.optimiser_controller import OptimiserController
from flow_controller.core.recording_photo import RecordingPhoto
from flow_controller.core.session import FlowSession, MODE_STAGED
from flow_controller.domain.bayesian import SearchConfig
from flow_controller.ui.qt_optimiser import OptimiserPane


class FakeCamera(QObject):
    captured = Signal(str)
    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.state = {"selected": "usb:camera", "capabilities": ["CaptureInRam"],
                      "capture_in_ram": True, "workflow": "", "recording": False,
                      "bulb_active": False}
        self.busy = False
        self.accept_actions = True
        self.calls = []

    def action(self, name, **parameters):
        self.calls.append((name, parameters))
        return self.accept_actions


class OptimiserPhotoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.settings_dir = tempfile.TemporaryDirectory()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat,
                          QSettings.Scope.UserScope, cls.settings_dir.name)

    @classmethod
    def tearDownClass(cls):
        cls.settings_dir.cleanup()

    def setUp(self):
        QSettings("FlowController", "Camera").clear()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        preferences = patch.dict(os.environ, {
            "FLOW_CONTROLLER_UNIT_PREFS": str(self.folder / "units.json"),
            "FLOW_CONTROLLER_COMBUSTION_PREFS": str(self.folder / "combustion.json"),
        })
        preferences.start()
        self.addCleanup(preferences.stop)
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        session.unit_prefs = {}
        session.log_dir = self.folder
        session.selection = {"A": ("NH3", "Zone 1"), "B": ("H2", "Zone 1"),
                             "C": ("Air", "Zone 1"), "D": ("Air", "Zone 2"),
                             "P": ("CH4", "Pilot")}
        session._rebuild_assignments()
        session.set_operating_mode(MODE_STAGED)
        session.is_monitoring = True
        session.controllers_connected = True
        session.poll_interval_s = 1
        self.session = session
        self.messages = []
        session.logged.connect(lambda _channel, text: self.messages.append(text))

        self.camera = FakeCamera()
        self.now = 100.0
        self.photos = RecordingPhoto(session, self.camera, clock=lambda: self.now)
        session.recording_photo = self.photos

        self.controller = OptimiserController(session)
        self.settings = SearchConfig(10, ((.15, .65), (1.05, 1.6), (.5, .85)),
                                     initial_points=4, window_seconds=5)
        self.path = self.folder / "test.fcbo.json"
        self.controller.create(self.path, self.settings)
        self.controller.experiment.add_trial({"point": [.3, 1.2, .7], "method": "test"})
        self.targets = self.settings.targets([.3, 1.2, .7])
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
        samples = {unit: {"flow": self.targets.get(role, 0), "sp": self.targets.get(role, 0)}
                   for role, unit in self.session.assignments.items() if unit}
        self.session._publish_pass(self.clock, samples, list(samples))

    def window(self):
        self.controller.start_window(True, True)
        self.publish(2)
        self.publish(5)

    @property
    def pending(self):
        return self.controller.experiment.pending

    def logged(self, *parts):
        return any(all(part in line for part in parts) for line in self.messages)

    # -- the option -------------------------------------------------------
    def test_off_by_default_and_no_photo_is_asked_for(self):
        self.assertFalse(self.controller.photo_mode)
        self.assertTrue(self.controller.photo_available)
        self.window()
        self.controller.finish_window()
        self.assertEqual(self.camera.calls, [])
        self.assertNotIn("photo", self.pending)
        self.assertNotIn("Burner photo", self.controller.last_message)

    def test_the_option_is_remembered(self):
        self.controller.photo_mode = True
        self.assertTrue(RecordingPhoto(self.session, FakeCamera()).window_enabled)
        # It is a separate choice from the photo with each data log.
        self.assertFalse(self.photos.enabled)
        self.controller.photo_mode = False
        self.assertFalse(RecordingPhoto(self.session, FakeCamera()).window_enabled)

    def test_without_a_camera_the_option_does_nothing(self):
        del self.session.recording_photo
        self.assertFalse(self.controller.photo_available)
        self.controller.photo_mode = True
        self.assertFalse(self.controller.photo_mode)
        self.window()
        self.assertIsNotNone(self.controller.capture)

    # -- one photo per window ---------------------------------------------
    def test_each_window_gets_one_photo_kept_with_its_test(self):
        self.controller.photo_mode = True
        self.window()
        self.assertEqual(self.camera.calls, [("capture", {"capture_in_ram": True})])
        self.assertIn("Burner photo requested.", self.controller.last_message)
        self.assertNotIn("photo", self.pending)

        self.camera.captured.emit("C:/photos/IMG_0007.JPG")
        photo = self.pending["photo"]
        self.assertEqual(photo["path"], "C:/photos/IMG_0007.JPG")
        self.assertEqual(photo["capture_id"], self.pending["capture_id"])
        self.assertEqual(set(photo), {"capture_id", "path", "requested_at", "saved_at"})
        self.assertTrue(self.logged("Burner photo for test 1 saved", "IMG_0007.JPG"))
        # More samples of the same window ask for nothing more.
        self.publish(6)
        self.assertEqual(len(self.camera.calls), 1)

        self.controller.finish_window()
        self.controller.complete(100, 10, basis_confirmed=True)
        trial = self.controller.experiment.trials[0]
        self.assertEqual(trial["photo"], photo)
        # The condition log carries it, and not as part of the suggestion.
        self.assertEqual(trial["condition_log"]["photo"], photo)
        self.assertNotIn("photo", trial["condition_log"]["suggestion"])

        # The file opens again, and the export names the photo.
        reopened = Experiment.load(self.path)
        self.assertEqual(reopened.trials[0]["photo"], photo)
        export = self.folder / "tests.csv"
        reopened.export_csv(export)
        with export.open(encoding="utf-8-sig", newline="") as handle:
            row = next(csv.DictReader(handle))
        self.assertEqual(row["photo_file"], "C:/photos/IMG_0007.JPG")
        self.assertEqual(row["photo_saved_at"], photo["saved_at"])

        # The next test gets a photo of its own.
        self.controller.experiment.add_trial({"point": [.4, 1.3, .6], "method": "test"})
        self.targets = self.settings.targets([.4, 1.3, .6])
        self.publish(20)
        self.controller.start_window(True, True)
        self.assertEqual(len(self.camera.calls), 2)
        self.camera.captured.emit("C:/photos/IMG_0008.JPG")
        self.assertEqual(self.pending["photo"]["path"], "C:/photos/IMG_0008.JPG")
        self.assertEqual(self.controller.experiment.trials[0]["photo"], photo)

    def test_a_photo_that_arrives_after_the_window_is_still_kept(self):
        self.controller.photo_mode = True
        self.window()
        self.controller.finish_window()
        self.camera.captured.emit("C:/photos/late.jpg")
        self.assertEqual(self.pending["photo"]["path"], "C:/photos/late.jpg")

    def test_a_photo_for_a_saved_test_is_reported_and_not_attached(self):
        self.controller.photo_mode = True
        self.window()
        self.controller.finish_window()
        self.controller.complete(100, 10, basis_confirmed=True)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.camera.captured.emit("C:/photos/too-late.jpg")
        self.assertNotIn("photo", self.controller.experiment.trials[0])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), saved)
        self.assertTrue(self.logged("too-late.jpg", "was not recorded with test 1"))

    def test_the_photo_of_a_discarded_window_is_not_the_next_windows(self):
        self.controller.photo_mode = True
        self.controller.start_window(True, True)
        self.camera.captured.emit("C:/photos/first.jpg")
        self.assertIn("photo", self.pending)
        self.controller.cancel_window()
        self.assertNotIn("photo", self.pending)

        # A window discarded while its photo is still on the way.
        self.publish(10)
        self.controller.start_window(True, True)
        self.controller.cancel_window()
        self.camera.captured.emit("C:/photos/second.jpg")
        self.assertNotIn("photo", self.pending)
        self.assertTrue(self.logged("second.jpg", "was not recorded"))

        self.publish(20)
        self.controller.start_window(True, True)
        self.assertEqual(len(self.camera.calls), 3)
        self.camera.captured.emit("C:/photos/third.jpg")
        self.assertEqual(self.pending["photo"]["path"], "C:/photos/third.jpg")

    # -- a photo is an extra: it never stops the window ---------------------
    def test_no_camera_busy_camera_and_refusal_skip_the_photo_only(self):
        for name, setup, reason in (
                ("not selected", lambda c: c.state.update(selected=""),
                 "connect and select a camera"),
                ("busy", lambda c: setattr(c, "busy", True), "the camera is busy"),
                ("refused", lambda c: setattr(c, "accept_actions", False),
                 "did not accept the capture request")):
            with self.subTest(name=name):
                self.setUp()
                self.controller.photo_mode = True
                setup(self.camera)
                self.window()
                self.assertIsNotNone(self.controller.capture)
                self.assertIn("Burner photo skipped", self.controller.last_message)
                self.assertIn(reason, self.controller.last_message)
                self.assertTrue(self.logged("Burner photo skipped for test 1", reason,
                                            "The measurement window continues."))
                self.assertIsNone(self.photos._pending_window)
                self.assertFalse(self.photos._timeout.isActive())
                window = self.controller.finish_window()
                self.assertEqual(window["duration_s"], 5)
                self.assertNotIn("photo", self.pending)
                self.doCleanups()

    def test_a_failed_transfer_is_reported_and_the_window_goes_on(self):
        for name, fail in (("error", lambda: self.camera.error.emit("USB transfer failed")),
                           ("timeout", lambda: self.photos._timeout.timeout.emit())):
            with self.subTest(name=name):
                self.setUp()
                self.controller.photo_mode = True
                self.controller.start_window(True, True)
                fail()
                self.assertIn("Burner photo for test 1 failed", self.controller.last_message)
                self.assertIn("The measurement window continues.",
                              self.controller.last_message)
                self.assertIsNone(self.photos._pending_window)
                self.publish(2)
                self.publish(5)
                self.controller.finish_window()
                self.assertNotIn("photo", self.pending)
                self.doCleanups()

    # -- with the photo that a data log takes -------------------------------
    def test_a_log_and_a_window_starting_together_share_one_photo(self):
        self.photos.set_enabled(True)
        self.controller.photo_mode = True
        log = self.folder / "run.csv"
        self.assertTrue(self.session.start_logging(log))
        self.assertEqual(len(self.camera.calls), 1)
        self.now += 0.4
        self.controller.start_window(True, True)
        self.assertEqual(len(self.camera.calls), 1)
        self.assertIn("Burner photo requested.", self.controller.last_message)

        self.camera.captured.emit("C:/photos/shared.jpg")
        self.assertEqual(self.pending["photo"]["path"], "C:/photos/shared.jpg")
        self.assertTrue(self.logged(f"Burner photo for {log} saved", "shared.jpg"))
        self.assertIsNone(self.photos._pending_log)
        self.assertIsNone(self.photos._pending_window)
        self.session.stop_logging()

    def test_a_window_starting_while_a_log_photo_transfers_is_skipped(self):
        self.photos.set_enabled(True)
        self.controller.photo_mode = True
        self.assertTrue(self.session.start_logging(self.folder / "run.csv"))
        self.now += self.photos.JOIN_S + 1
        self.controller.start_window(True, True)
        self.assertEqual(len(self.camera.calls), 1)
        self.assertIn("Burner photo skipped: the previous photo is still transferring",
                      self.controller.last_message)
        self.assertIsNotNone(self.controller.capture)
        self.session.stop_logging()

    # -- the file ---------------------------------------------------------
    def test_a_file_with_a_malformed_photo_record_is_refused(self):
        self.controller.photo_mode = True
        self.controller.start_window(True, True)
        self.camera.captured.emit("C:/photos/a.jpg")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        for change in (lambda p: p.pop("saved_at"), lambda p: p.update(path=""),
                       lambda p: p.update(extra=1), lambda p: p.update(saved_at="yesterday")):
            broken = json.loads(json.dumps(data))
            change(broken["trials"][0]["photo"])
            other = self.folder / "broken.fcbo.json"
            other.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaises(ValueError):
                Experiment.load(other)

    def test_an_imported_test_keeps_its_photo_record(self):
        self.controller.photo_mode = True
        self.window()
        self.camera.captured.emit("C:/photos/IMG_0007.JPG")
        self.controller.finish_window()
        self.controller.complete(100, 10, basis_confirmed=True)
        photo = self.controller.experiment.trials[0]["photo"]

        other = Experiment.create(self.folder / "other.fcbo.json", self.settings)
        other.import_trials(self.path)
        copied = Experiment.load(self.folder / "other.fcbo.json").trials[0]
        self.assertEqual(copied["photo"], photo)
        self.assertEqual(copied["condition_log"]["photo"], photo)

    # -- the page ---------------------------------------------------------
    def test_the_tick_box_sets_the_option_and_the_page_shows_the_photo(self):
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        pane.refresh()
        self.assertEqual(pane.photo.text(), "Burner photo")
        self.assertTrue(pane.photo.isEnabled())
        self.assertFalse(pane.photo.isChecked())
        self.assertTrue(pane.photo_label.isHidden())

        pane.photo.setChecked(True)
        self.assertTrue(self.controller.photo_mode)
        self.assertFalse(pane.photo_label.isHidden())
        self.assertIn("taken when the window starts", pane.photo_label.text())

        self.controller.start_window(True, True)
        self.assertIn("not received yet", pane.photo_label.text())
        self.camera.captured.emit("C:/photos/IMG_0007.JPG")
        self.assertIn("C:/photos/IMG_0007.JPG", pane.photo_label.text())

        self.publish(2)
        self.publish(5)
        self.controller.finish_window()
        self.controller.complete(100, 10, basis_confirmed=True)
        texts = [item.text() for item in pane.findChildren(QLabel)]
        self.assertTrue(any(text == "Burner photo  ·  IMG_0007.JPG" for text in texts),
                        [text for text in texts if "photo" in text.lower()])

        # The option set elsewhere shows on the page.
        self.controller.photo_mode = False
        self.assertFalse(pane.photo.isChecked())

    def test_the_tick_box_is_greyed_out_with_no_camera(self):
        del self.session.recording_photo
        pane = OptimiserPane(self.controller)
        self.addCleanup(pane.close)
        self.assertFalse(pane.photo.isEnabled())
        self.assertFalse(pane.photo.isChecked())


if __name__ == "__main__":
    unittest.main()
