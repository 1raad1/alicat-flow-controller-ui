"""Paired measurement persistence, GUI orchestration and localhost UDP contracts."""

from copy import deepcopy
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import queue
import socket
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace
import unittest
from unittest.mock import PropertyMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QTimer

from flow_controller.core.campaign_export import case_folder
from flow_controller.core.optimisation import Experiment, MeasurementWindow
from flow_controller.core.optimiser_controller import OptimiserController
from flow_controller.core.session import FlowSession, MODE_STAGED
from flow_controller.core.udp_listener import MAX_PACKET_BYTES, UdpCommandListener
from flow_controller.domain.bayesian import SearchConfig
from mexa_bridge.protocol import simulated_cycle
from mexa_bridge.records import ReceivedSample, make_packet


POINT = [.3, 1.2, .7]


def settings():
    return SearchConfig(10, ((.15, .65), (1.05, 1.6), (.5, .85)), initial_points=4, window_seconds=5)


def pressure_for(experiment):
    trial = experiment.pending or experiment.trials[-1]
    start = datetime.fromisoformat(trial["window"]["start"])
    return {
        "protocol": "flow-pressure-v1", "type": "pressure_summary", "request_id": "summary-request",
        "experiment_id": experiment.data["id"], "trial_id": trial["id"], "capture_id": trial["capture_id"],
        "start": start.isoformat(), "end": (start + timedelta(seconds=4.999)).isoformat(),
        "sample_rate_hz": 1000, "sample_count": 5000, "units": "Pa", "channel": "pressure",
        "calibration_id": "cal-1", "rms_pa": 2,
        "dominant_frequency_hz": 125, "dominant_amplitude_pa": 2,
        "quality": {"clipped": False, "nonfinite": False},
        "analysis": {"id": "labview-v1", "band_hz": [50, 300], "window": "flattop",
                     "segment_samples": 1000, "overlap_samples": 500,
                     "detrend": "constant", "amplitude_convention": "rms_spectrum"},
    }


def dual_pressure_for(experiment):
    base = pressure_for(experiment)
    metrics = {key: base[key] for key in (
        "rms_pa", "dominant_frequency_hz", "dominant_amplitude_pa")}
    metrics["rms_window_sd_pa"] = 0
    result = {key: base[key] for key in (
        "protocol", "type", "experiment_id", "trial_id", "capture_id", "start", "end",
        "sample_rate_hz", "sample_count", "units")}
    result.update(raw_file=str(experiment.path.parent / "capture.tdms"), raw_sha256="a" * 64)
    result["association"] = {
        "mode": "tdms-retrospective", "trigger_start": base["start"], "trigger_end": base["end"],
        "timing_source": "tdms_waveform", "sample_offset": 0,
        "source_sample_count": base["sample_count"], "source_start": base["start"]}
    result["transducers"] = [
        {"id": f"pressure_{number}", "label": label, "channel": f"raw/p{number}",
         "calibration_id": f"cal-{number}", "analysis": deepcopy(base["analysis"]),
         "quality": deepcopy(base["quality"]),
         "metrics": {key: value * number if key != "dominant_frequency_hz" else value
                     for key, value in metrics.items()}}
        for number, label in ((1, "Combustor"), (2, "Plenum"))]
    return result


def record_flow_window(experiment, offset=0):
    config = experiment.config
    targets = config.targets(POINT)
    window = MeasurementWindow(config, targets, {})
    start = datetime(2026, 9, 3, 12) + timedelta(seconds=offset)
    for seconds in (0, 2, 5):
        window.add(start + timedelta(seconds=seconds), targets)
    experiment.record_window(window.finish())


class PressureExperimentIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.experiment = Experiment.create(self.root / "campaign.json", settings())
        self.experiment.add_trial({"point": POINT, "method": "test"})
        record_flow_window(self.experiment)

    def test_pressure_freezes_persists_and_exports_with_the_completed_test(self):
        exp = self.experiment
        payload = pressure_for(exp)
        self.assertTrue(exp.attach_pressure(payload))
        exp.complete(100, 10)
        trial = exp.trials[0]
        self.assertEqual(trial["condition_log"]["pressure"], trial["pressure"])
        self.assertIsNot(trial["condition_log"]["pressure"], trial["pressure"])
        payload["rms_pa"] = 999
        reloaded = Experiment.load(exp.path)
        self.assertEqual(reloaded.trials[0], trial)
        self.assertEqual(reloaded.trials[0]["condition_log"]["pressure"]["rms_pa"], 2)
        destination = self.root / "campaign.csv"
        reloaded.export_csv(destination)
        with destination.open(encoding="utf-8-sig", newline="") as handle:
            row = next(csv.DictReader(handle))
        self.assertEqual(float(row["pressure_rms_pa"]), 2)
        self.assertEqual(row["capture_id"], trial["capture_id"])
        self.assertEqual(json.loads(row["pressure_summary_json"]), trial["pressure"])
        self.assertEqual(json.loads(row["condition_log_json"]), trial["condition_log"])

    def test_completed_without_pressure_and_reloaded(self):
        exp = self.experiment
        self.assertNotIn("pressure", exp.pending)
        exp.complete(100, 10)
        self.assertEqual(exp.trials[0]["status"], "completed")
        self.assertNotIn("pressure", exp.trials[0])
        reloaded = Experiment.load(exp.path)
        self.assertEqual(reloaded.trials[0], exp.trials[0])
        self.assertIsNone(reloaded.pending)

    def test_legacy_mapping_file_with_completed_test_and_no_pressure_loads(self):
        exp = self.experiment
        exp.complete(100, 10)
        data = json.loads(exp.path.read_text(encoding="utf-8"))
        data["schema"] = 5
        data["config"].update(objective_mode="map_no_pressure", pressure_metric="rms_pa",
                              mapping_no_weight=.5, pressure_acquisition="ivr")
        self.assertNotIn("pressure", data["trials"][0])
        exp.path.write_text(json.dumps(data), encoding="utf-8")
        loaded = Experiment.load(exp.path)
        self.assertEqual(loaded.trials[0]["status"], "completed")
        self.assertEqual(loaded.config, exp.config)

    def test_dual_pressure_persists_and_exports_both_peak_spectral_amplitudes(self):
        payload = dual_pressure_for(self.experiment)
        self.assertTrue(self.experiment.attach_pressure(payload))
        self.experiment.complete(100, 10)
        reloaded = Experiment.load(self.experiment.path)
        self.assertEqual([item["id"] for item in reloaded.trials[0]["pressure"]["transducers"]],
                         ["pressure_1", "pressure_2"])
        destination = self.root / "dual.csv"
        reloaded.export_csv(destination)
        with destination.open(encoding="utf-8-sig", newline="") as handle:
            row = next(csv.DictReader(handle))
        self.assertEqual(row["pressure_1_label"], "Combustor")
        self.assertEqual(row["pressure_2_label"], "Plenum")
        self.assertEqual(float(row["pressure_1_dominant_amplitude_pa"]), 2)
        self.assertEqual(float(row["pressure_2_dominant_amplitude_pa"]), 4)
        self.assertEqual(json.loads(row["pressure_summary_json"]), reloaded.trials[0]["pressure"])

    def test_wrong_identity_stale_nonoverlap_and_clipped_rejected(self):
        for key in ("experiment_id", "trial_id", "capture_id"):
            payload = pressure_for(self.experiment)
            payload[key] = "wrong"
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.experiment.attach_pressure(payload)
        for shift in (-10, 10):
            payload = pressure_for(self.experiment)
            for key in ("start", "end"):
                payload[key] = (datetime.fromisoformat(payload[key]) + timedelta(seconds=shift)).isoformat()
            with self.subTest(shift=shift), self.assertRaisesRegex(ValueError, "interval|window"):
                self.experiment.attach_pressure(payload)
        payload = pressure_for(self.experiment)
        payload["quality"]["clipped"] = True
        with self.assertRaisesRegex(ValueError, "clipped"):
            self.experiment.attach_pressure(payload)
        self.assertNotIn("pressure", self.experiment.pending)

    def test_duplicate_is_idempotent_after_completion_but_different_payload_rejected(self):
        payload = pressure_for(self.experiment)
        self.assertTrue(self.experiment.attach_pressure(payload))
        original_bytes = self.experiment.path.read_bytes()
        payload["request_id"] = "transport-retry"
        self.assertFalse(self.experiment.attach_pressure(payload))
        self.assertEqual(self.experiment.path.read_bytes(), original_bytes)
        self.experiment.complete(100, 10)
        completed_bytes = self.experiment.path.read_bytes()
        self.assertFalse(self.experiment.attach_pressure(payload))
        self.assertEqual(self.experiment.path.read_bytes(), completed_bytes)
        payload["rms_pa"] = 1.5
        with self.assertRaisesRegex(ValueError, "different pressure"):
            self.experiment.attach_pressure(payload)

    def test_file_saved_with_a_peak_excursion_loads_and_no_longer_exports_it(self):
        exp = self.experiment
        payload = pressure_for(exp)
        exp.attach_pressure(payload)
        data = json.loads(exp.path.read_text(encoding="utf-8"))
        data["trials"][0]["pressure"]["peak_abs_pa"] = 3
        exp.path.write_text(json.dumps(data), encoding="utf-8")
        older = Experiment.load(exp.path)
        # The sender of the stored summary may repeat it, with or without the old value.
        self.assertFalse(older.attach_pressure(payload))
        self.assertFalse(older.attach_pressure(dict(payload, peak_abs_pa=3)))
        older.complete(100, 10)
        reloaded = Experiment.load(older.path)
        self.assertEqual(reloaded.trials[0]["condition_log"]["pressure"], reloaded.trials[0]["pressure"])
        destination = self.root / "older.csv"
        reloaded.export_csv(destination)
        with destination.open(encoding="utf-8-sig", newline="") as handle:
            row = next(csv.DictReader(handle))
        self.assertNotIn("pressure_peak_abs_pa", row)
        self.assertEqual(float(row["pressure_rms_pa"]), 2)

    def test_pressure_read_after_the_test_was_saved_joins_its_condition_log(self):
        exp = self.experiment
        payload = pressure_for(exp)
        exp.complete(100, 10)
        saved = deepcopy(exp.trials[0])
        self.assertNotIn("pressure", saved["condition_log"])
        self.assertTrue(exp.attach_pressure(payload))
        trial = exp.trials[0]
        self.assertEqual(trial["condition_log"]["pressure"], trial["pressure"])
        del trial["condition_log"]["pressure"]
        self.assertEqual({key: value for key, value in trial.items() if key != "pressure"}, saved)
        reloaded = Experiment.load(exp.path)
        self.assertEqual(reloaded.trials[0]["pressure"]["rms_pa"], 2)
        self.assertFalse(reloaded.attach_pressure(payload))
        with self.assertRaisesRegex(ValueError, "different pressure"):
            reloaded.attach_pressure(dict(payload, rms_pa=1.5))
        reloaded.add_trial({"point": POINT, "method": "repeat"})
        reloaded.invalidate("flame lost")
        with self.assertRaisesRegex(ValueError, "invalid test"):
            reloaded.attach_pressure(dict(payload, trial_id=reloaded.trials[1]["id"]))

    def test_recording_record_is_kept_for_the_pending_window_only(self):
        exp = self.experiment
        found = {"capture_id": exp.pending["capture_id"], "path": str(self.root / "capture.tdms"),
                 "timing_source": "tdms_waveform", "start": exp.pending["window"]["start"],
                 "duration_s": 5.0}
        self.assertFalse(exp.attach_recording(dict(found, capture_id="another")))
        with self.assertRaisesRegex(ValueError, "pressure-recording"):
            exp.attach_recording(dict(found, duration_s=0))
        self.assertTrue(exp.attach_recording(found))
        self.assertTrue(exp.attach_recording(dict(found, path=str(self.root / "chosen.tdms"))))
        record = exp.pending["pressure_recording"]
        self.assertEqual(record["path"], str(self.root / "chosen.tdms"))
        exp.complete(100, 10)
        self.assertFalse(exp.attach_recording(found))
        trial = exp.trials[0]
        self.assertEqual(trial["pressure_recording"], record)
        self.assertNotIn("pressure_recording", trial["condition_log"]["suggestion"])
        self.assertEqual(Experiment.load(exp.path).trials[0], trial)
        destination = self.root / "recording.csv"
        exp.export_csv(destination)
        with destination.open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(next(csv.DictReader(handle))["pressure_recording_file"], record["path"])
        data = json.loads(exp.path.read_text(encoding="utf-8"))
        data["trials"][0]["pressure_recording"]["timing_source"] = "newest file"
        exp.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "pressure-recording"):
            Experiment.load(exp.path)

    def test_campaign_signature_rejects_changed_analysis_on_second_trial(self):
        exp = self.experiment
        exp.attach_pressure(pressure_for(exp))
        exp.complete(100, 10)
        exp.add_trial({"point": POINT, "method": "repeat"})
        record_flow_window(exp, offset=30)
        payload = pressure_for(exp)
        payload["analysis"]["segment_samples"] = 2000
        with self.assertRaisesRegex(ValueError, "settings differ"):
            exp.attach_pressure(payload)
        self.assertIsNone(exp.pending.get("pressure"))

    def test_reset_capture_changes_identity_and_forbids_saved_window_reset(self):
        exp = self.experiment
        with self.assertRaisesRegex(ValueError, "saved window"):
            exp.reset_capture()
        exp.invalidate("retry")
        exp.add_trial({"point": POINT, "method": "retry"})
        previous = exp.pending["capture_id"]
        exp.reset_capture()
        self.assertNotEqual(previous, exp.pending["capture_id"])
        self.assertEqual(Experiment.load(exp.path).pending["capture_id"], exp.pending["capture_id"])

    def test_schema_three_to_five_files_still_load(self):
        for schema in (3, 4, 5):
            with self.subTest(schema=schema):
                path = self.root / f"older-{schema}.json"
                Experiment.create(path, settings())
                payload = json.loads(path.read_text(encoding="utf-8"))
                payload["schema"] = schema
                path.write_text(json.dumps(payload), encoding="utf-8")
                self.assertEqual(Experiment.load(path).data["schema"], schema)

    def test_legacy_schema_one_and_two_no_only_are_loaded_without_rewrite(self):
        for schema in (1, 2):
            with self.subTest(schema=schema):
                path = self.root / f"legacy-{schema}.json"
                exp = Experiment.create(path, settings())
                exp.add_trial({"point": POINT, "method": "test"})
                record_flow_window(exp)
                exp.complete(100, 10)
                legacy = deepcopy(exp.data)
                legacy["schema"] = schema
                legacy["trials"][0].pop("capture_id")
                legacy["trials"][0].pop("condition_log")
                path.write_text(json.dumps(legacy), encoding="utf-8")
                before = path.read_bytes()
                loaded = Experiment.load(path)
                self.assertEqual(loaded.config, exp.config)
                self.assertEqual(loaded.data, json.loads(before))
                self.assertEqual(path.read_bytes(), before)


class PressureControllerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        preferences = patch.dict(os.environ, {
            "FLOW_CONTROLLER_UNIT_PREFS": str(self.root / "units.json"),
            "FLOW_CONTROLLER_COMBUSTION_PREFS": str(self.root / "combustion.json"),
        })
        preferences.start()
        self.addCleanup(preferences.stop)
        self.session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.session.selection = {"A": ("NH3", "Zone 1"), "B": ("H2", "Zone 1"),
                                  "C": ("Air", "Zone 1"), "D": ("Air", "Zone 2"),
                                  "P": ("CH4", "Pilot")}
        self.session.unit_prefs = {}
        self.session._rebuild_assignments()
        self.session.set_operating_mode(MODE_STAGED)
        self.session.is_monitoring = self.session.controllers_connected = True
        self.session.poll_interval_s = 1
        self.session.log_dir = str(self.root)
        self.session.log_destination = str(self.root / "flows.csv")
        self.controller = OptimiserController(self.session)
        self.controller.create(self.root / "mapping.json", settings())
        self.controller.experiment.add_trial({"point": POINT, "method": "test"})
        self.targets = settings().targets(POINT)
        self.clock = datetime(2026, 9, 3, 12)
        self.controller._clock = lambda: self.clock.timestamp()
        mock_datetime = patch("flow_controller.core.optimiser_controller.datetime")
        self.mock_datetime = mock_datetime.start()
        self.mock_datetime.now.side_effect = lambda: self.clock
        self.addCleanup(mock_datetime.stop)
        self.addCleanup(self.cleanup_session)
        self.publish(0)

    def cleanup_session(self):
        worker = self.controller.pressure_worker
        if worker:
            worker.wait(5000)
            self.app.processEvents()
        self.controller.shutdown()
        self.session.is_monitoring = self.session.controllers_connected = False
        self.session.shutdown()

    def publish(self, seconds):
        self.clock = datetime(2026, 9, 3, 12) + timedelta(seconds=seconds)
        samples = {unit: {"flow": self.targets.get(role, 0), "sp": self.targets.get(role, 0)}
                   for role, unit in self.session.assignments.items() if unit}
        self.session._publish_pass(self.clock, samples, list(samples))

    def packet(self, kind, request=None):
        return dict(request or self.controller.labview_request(), type=kind, request_id=f"request-{kind}")

    def capture_window(self):
        request = self.controller.arm_labview(True)
        self.assertTrue(self.controller.handle_labview_packet(self.packet("start", request))["ok"])
        self.publish(2)
        self.publish(5)
        self.assertTrue(self.controller.handle_labview_packet(self.packet("stop", request))["ok"])
        return request

    def await_import(self):
        loop = QEventLoop()
        poll = QTimer()
        poll.setInterval(5)
        poll.timeout.connect(lambda: loop.quit() if self.controller.pressure_worker is None else None)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        poll.start()
        timeout.start(5000)
        loop.exec()
        poll.stop()
        timeout.stop()
        self.assertIsNone(self.controller.pressure_worker, "Pressure worker did not finish")

    def begin_plain_live(self, delay=3):
        self.live_source_id = str(uuid.uuid4())
        self.live_bad_sample = False
        valid = patch.object(ReceivedSample, "problem", side_effect=lambda **_: "invalid MEXA sample" if self.live_bad_sample else "")
        valid.start()
        self.addCleanup(valid.stop)

        def checked():
            if self.live_bad_sample:
                raise ValueError("invalid MEXA sample")
            return self.session.mexa.latest

        check = patch.object(self.session.mexa, "checked_sample", side_effect=checked)
        check.start()
        self.addCleanup(check.stop)
        delay_patch = patch.object(Experiment, "response_delay_seconds", new_callable=PropertyMock, return_value=delay)
        delay_patch.start()
        self.addCleanup(delay_patch.stop)
        self.live_sample(0)
        request = self.controller.arm_labview(True, live=True)
        self.session._on_udp_command("log")
        self.assertIsNotNone(self.controller.capture)
        return request

    def live_sample(self, seconds):
        self.publish(seconds)
        packet = make_packet(simulated_cycle(seconds + 1), self.live_source_id, seconds + 1,
                             simulated=False, validated=True, dry=True, cycle_s=1)
        packet.update(acquired_at=self.clock.astimezone(timezone.utc).isoformat(),
                      no_ppm=100 if seconds >= 3 else 900, o2_percent=10)
        sample = ReceivedSample(packet, packet["acquired_at"], time.monotonic(), str(self.root / "mexa.jsonl"))
        self.session.mexa.latest = sample
        self.session.mexa.sample_received.emit(sample)

    def complete_plain_live_window(self):
        self.live_sample(1)
        self.live_sample(2)
        self.session._on_udp_command("stop")
        for second in range(3, 9):
            self.live_sample(second)
        self.assertIsNotNone(self.controller.experiment.pending["window"], self.controller.last_message)

    def tdms_profile(self):
        return {"folder": str(self.root), "group": "converted", "channel": "pressure",
                "calibration_id": "tdms-test-cal", "scale_pa_per_unit": 3,
                "segment_samples": 1000, "overlap_samples": 500, "min_recording_s": 1}

    def write_direct_tdms(self, name="capture.tdms", shift=0):
        import numpy as np
        try:
            from nptdms import ChannelObject, TdmsWriter
        except ImportError:
            self.skipTest("Optional npTDMS dependency is not installed")
        path = self.root / name
        start = (datetime(2026, 9, 3, 12) + timedelta(seconds=shift)).astimezone(timezone.utc).replace(tzinfo=None)
        values = 7 + 2 * np.sin(2 * np.pi * 125 * np.arange(2000) / 1000)
        with TdmsWriter(path) as writer:
            writer.write_segment([ChannelObject("converted", "pressure", values,
                                  properties={"wf_start_time": np.datetime64(start, "us"), "wf_increment": .001})])
        return path

    def test_plain_stop_defers_csv_for_delayed_no_and_retries_preserve_deadline(self):
        self.assertIsNone(self.controller.capture_timeline)
        request = self.begin_plain_live()
        run, capture, log = self.controller._trigger_run, self.controller.capture, self.session.log_path
        running = self.controller.capture_timeline
        self.assertTrue(running["labview"])
        self.assertIsNone(running["stop_s"])
        self.assertEqual(running["end_s"],
                         running["delay_s"] + self.controller.experiment.config.window_seconds)
        self.live_sample(1)
        self.session._on_udp_command("log")
        self.assertIs(self.controller._trigger_run, run)
        self.assertIs(self.controller.capture, capture)
        self.assertEqual(self.session.log_path, log)
        self.live_sample(2)
        self.session._on_udp_command("stop")
        stop, deadline = run["stop"], run["deadline"]
        self.assertTrue(self.session.labview_stop_deferred)
        self.assertTrue(self.session.logging_active)
        self.assertEqual(self.controller.labview_tail_remaining_s, 6)
        stopped = self.controller.capture_timeline
        self.assertEqual(stopped["stop_s"], stopped["now_s"])
        self.assertEqual(stopped["end_s"] - stopped["now_s"], 6)
        with self.assertRaisesRegex(ValueError, "complete delayed NO"):
            self.controller.finish_window()
        self.live_sample(3)
        self.session._on_udp_command("stop")
        self.session._on_udp_command("log")
        self.assertEqual((run["stop"], run["deadline"]), (stop, deadline))
        self.assertIs(self.controller.capture, capture)
        for seconds in range(4, 8):
            self.live_sample(seconds)
        self.assertIsNotNone(self.controller.capture)
        self.live_sample(8)
        trial = self.controller.experiment.pending
        self.assertIsNotNone(trial["window"], self.controller.last_message)
        window = trial["window"]
        metadata = window["labview_capture"]
        self.assertEqual(metadata["delay_s"], 3)
        self.assertEqual((datetime.fromisoformat(metadata["stop"]) - datetime.fromisoformat(metadata["start"])).total_seconds(), 2)
        self.assertEqual(window["duration_s"], 8)
        self.assertEqual(window["mexa"]["duration_s"], 5)
        self.assertEqual(window["mexa"]["samples"], 6)
        self.assertEqual(window["mexa"]["no_ppm"], 100)
        self.assertEqual(window["mexa"]["start"], metadata["no_start"])
        self.assertEqual(trial["capture_id"], request["capture_id"])
        self.assertNotIn("pressure", trial)
        self.assertIsNone(self.controller.pressure_worker)
        self.assertFalse(self.session.labview_stop_deferred)
        self.assertFalse(self.session.logging_active)
        self.assertEqual(Experiment.load(self.controller.experiment.path).pending["window"], window)
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_plain_live_delay_over_five_seconds_accepts_verified_full_flow_interval(self):
        self.begin_plain_live(delay=6)
        self.live_sample(1)
        self.live_sample(2)
        self.session._on_udp_command("stop")
        for second in range(3, 12):
            self.live_sample(second)
        trial = self.controller.experiment.pending
        self.assertIsNotNone(trial["window"], self.controller.last_message)
        self.assertEqual(trial["window"]["duration_s"], 11)
        self.assertEqual(trial["window"]["mexa"]["duration_s"], 5)
        self.assertEqual(Experiment.load(self.controller.experiment.path).pending["window"], trial["window"])
        # The LabVIEW-started test has its own folder, from the log datagram to the end of the NO tail.
        folder = case_folder(self.controller.experiment.path, trial["number"])
        with (folder / "flow_log.csv").open(encoding="utf-8-sig", newline="") as handle:
            flows = list(csv.DictReader(handle))
        self.assertEqual(len(flows), 12)
        self.assertEqual({row["phase"] for row in flows}, {"window"})
        with (folder / "raw.csv").open(encoding="utf-8-sig", newline="") as handle:
            raw = list(csv.DictReader(handle))
        self.assertEqual([int(row["seq"]) for row in raw], list(range(2, 13)))
        # Records before the delayed NO window opens are the analyser's transport delay.
        self.assertEqual([row["phase"] for row in raw], ["response delay"] * 5 + ["window"] * 6)

    def test_plain_tail_invalid_mexa_cancels_and_rotates_identity(self):
        request = self.begin_plain_live()
        self.live_sample(1)
        self.live_sample(2)
        self.session._on_udp_command("stop")
        self.live_bad_sample = True
        self.controller._check_live_freshness()
        self.assertIsNone(self.controller.capture)
        self.assertFalse(self.session.labview_stop_deferred)
        self.assertFalse(self.session.logging_active)
        self.assertIsNone(self.controller.experiment.pending["window"])
        self.assertNotEqual(self.controller.experiment.pending["capture_id"], request["capture_id"])

    def test_plain_tail_changed_flow_is_recorded_and_the_window_carries_on(self):
        request = self.begin_plain_live()
        self.live_sample(1)
        self.live_sample(2)
        self.session._on_udp_command("stop")
        self.targets["h2_rich"] += 10
        self.publish(3)
        self.assertEqual(self.controller.capture.deviations["h2_rich"]["passes"], 1)
        self.assertAlmostEqual(self.controller.capture.deviations["h2_rich"]["worst_slpm"], 10)
        self.assertTrue(self.session.labview_stop_deferred)
        self.assertTrue(self.session.logging_active)
        self.assertEqual(self.controller.experiment.pending["capture_id"], request["capture_id"])

    def find_quickly(self):
        from flow_controller.domain.tdms_capture import find_tdms_capture

        def find(source, capture, baseline, **kwargs):
            return find_tdms_capture(source, capture, baseline, timeout_s=2, stable_s=0, **kwargs)

        return patch("flow_controller.core.optimiser_controller.find_tdms_capture", side_effect=find)

    def test_plain_triggers_check_the_new_tdms_after_the_no_tail_and_it_is_read_after_the_test(self):
        self.controller.configure_tdms_source(self.tdms_profile())
        request = self.begin_plain_live()
        path = self.write_direct_tdms()
        with self.find_quickly(), \
                patch("flow_controller.domain.tdms_capture.pressure_metrics") as metrics:
            self.complete_plain_live_window()
            self.await_import()
        metrics.assert_not_called()
        trial = self.controller.experiment.pending
        self.assertIsNone(trial.get("pressure"))
        recording = trial.get("pressure_recording")
        self.assertIsNotNone(recording, self.controller.last_message)
        self.assertEqual(recording["path"], str(path))
        self.assertEqual(recording["capture_id"], request["capture_id"])
        self.assertEqual(recording["duration_s"], 2)
        self.assertIn("Pressure recording found: capture.tdms", self.controller.last_message)
        self.assertEqual(self.controller.pressure_backlog(), [])
        self.assertEqual(trial["window"]["mexa"]["duration_s"], 5)
        self.controller.complete_from_mexa()
        saved = self.controller.experiment.trials[0]
        self.assertNotIn("pressure", saved["condition_log"])
        self.assertEqual([t["id"] for t in self.controller.pressure_backlog()], [saved["id"]])
        self.controller.read_pressure_recordings()
        self.assertEqual(self.controller.pressure_activity, "reading")
        self.await_import()
        self.assertEqual(self.controller.last_message, "Pressure read for 1 of 1 tests.")
        trial = self.controller.experiment.trials[0]
        self.assertEqual(trial["pressure"]["sample_count"], 2000)
        self.assertEqual(trial["pressure"]["raw_file"], str(path))
        self.assertEqual(trial["pressure"]["capture_id"], request["capture_id"])
        self.assertEqual({key: value for key, value in trial.items() if key not in ("pressure", "condition_log")},
                         {key: value for key, value in saved.items() if key != "condition_log"})
        reloaded = Experiment.load(self.controller.experiment.path)
        self.assertEqual(reloaded.trials[0]["status"], "completed")
        self.assertEqual(reloaded.trials[0]["condition_log"]["pressure"], trial["pressure"])
        self.assertEqual(reloaded.trials[0]["pressure_recording"], recording)
        self.assertEqual(self.controller.pressure_backlog(), [])
        with self.assertRaisesRegex(ValueError, "No saved test"):
            self.controller.read_pressure_recordings()

    def test_saved_window_starts_the_tdms_check_only_when_a_source_is_configured(self):
        self.controller.configure_tdms_source(self.tdms_profile())
        self.begin_plain_live()
        with patch.object(self.controller, "_start_tdms_check") as start:
            self.complete_plain_live_window()
        start.assert_called_once()
        self.assertIsNotNone(start.call_args.kwargs.get("baseline"))

    def test_saved_window_without_a_tdms_source_does_not_start_a_check_or_report_an_error(self):
        self.begin_plain_live()
        with patch.object(self.controller, "_start_tdms_check") as start:
            self.complete_plain_live_window()
        start.assert_not_called()
        self.assertIsNone(self.controller.pressure_worker)
        self.assertFalse(self.controller._pressure_error)
        self.assertNotIn("TDMS", self.controller.last_message)
        self.assertNotIn("pressure", self.controller.experiment.pending)
        self.controller.complete_from_mexa()
        self.assertEqual(self.controller.pressure_backlog(), [])

    def test_configure_source_repairs_saved_pending_window_then_direct_file_retry(self):
        self.begin_plain_live()
        self.complete_plain_live_window()
        self.assertIsNone(self.controller.experiment.pending["window"]["labview_capture"]["tdms_source"])
        self.controller.configure_tdms_source(self.tdms_profile())
        acquisition = self.controller.experiment.pending["window"]["labview_capture"]
        self.assertEqual(acquisition["tdms_source"]["group"], "converted")
        self.assertEqual(Experiment.load(self.controller.experiment.path).pending["window"]["labview_capture"], acquisition)
        wrong = self.write_direct_tdms("wrong.tdms", shift=3600)
        self.controller.choose_tdms_file(wrong)
        self.assertEqual(self.controller.pressure_activity, "checking")
        self.await_import()
        self.assertIsNone(self.controller.experiment.pending.get("pressure_recording"))
        self.assertIn("cover", self.controller._pressure_error)
        corrected = dict(self.tdms_profile(), scale_pa_per_unit=4, calibration_id="corrected-cal")
        self.controller.configure_tdms_source(corrected)
        path = self.write_direct_tdms()
        self.controller.choose_tdms_file(path)
        self.await_import()
        trial = self.controller.experiment.pending
        self.assertEqual(trial["pressure_recording"]["path"], str(path), self.controller.last_message)
        self.controller.complete_from_mexa()
        self.controller.read_pressure_recordings()
        self.await_import()
        trial = self.controller.experiment.trials[0]
        self.assertIsNotNone(trial.get("pressure"), self.controller.last_message)
        self.assertEqual(trial["pressure"]["analysis"]["scale_pa_per_unit"], 4)
        self.assertEqual(trial["pressure"]["calibration_id"], "corrected-cal")

    def test_automatic_tdms_failure_retains_no_window_for_explicit_retry(self):
        self.controller.configure_tdms_source(self.tdms_profile())
        self.begin_plain_live()
        path = self.write_direct_tdms()
        with patch("flow_controller.core.optimiser_controller.find_tdms_capture",
                   side_effect=ValueError("Multiple TDMS recordings match this trigger")):
            self.complete_plain_live_window()
            self.await_import()
        pending = self.controller.experiment.pending
        saved_window = deepcopy(pending["window"])
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending.get("pressure_recording"))
        self.assertIn("Multiple TDMS", self.controller._pressure_error)
        self.assertIn("TDMS check:", self.controller._pressure_error)
        self.controller.choose_tdms_file(path)
        self.await_import()
        self.assertEqual(self.controller.experiment.pending["pressure_recording"]["path"], str(path),
                         self.controller.last_message)
        self.assertEqual(self.controller.experiment.pending["window"], saved_window)
        self.assertIsNone(self.controller._pressure_error)

    def test_reading_after_the_test_matches_by_waveform_time_and_reports_what_it_cannot_read(self):
        self.controller.configure_tdms_source(self.tdms_profile())
        self.begin_plain_live()
        with patch("flow_controller.core.optimiser_controller.find_tdms_capture",
                   side_effect=ValueError("No new or changed TDMS recording matches this trigger.")):
            self.complete_plain_live_window()
            self.await_import()
        # Saved with no recording found: it stays on the list of tests to read.
        self.controller.complete_from_mexa()
        self.assertEqual(len(self.controller.pressure_backlog()), 1)
        self.controller.read_pressure_recordings()
        self.await_import()
        self.assertIn("Pressure read for 0 of 1 tests. Not read: Test 1: No TDMS recording",
                      self.controller.last_message)
        self.assertIsNone(self.controller.experiment.trials[0].get("pressure"))
        self.assertEqual(len(self.controller.pressure_backlog()), 1)
        # The recording turns up, in a folder the campaign is then pointed at.
        elsewhere = self.root / "moved"
        elsewhere.mkdir()
        path = self.write_direct_tdms("moved/capture.tdms")
        self.write_direct_tdms("moved/another-test.tdms", shift=3600)
        self.controller.configure_tdms_source(dict(self.tdms_profile(), folder=str(elsewhere)))
        self.controller.read_pressure_recordings()
        self.await_import()
        self.assertEqual(self.controller.last_message, "Pressure read for 1 of 1 tests.")
        trial = self.controller.experiment.trials[0]
        self.assertEqual(trial["pressure"]["raw_file"], str(path))
        self.assertEqual(Experiment.load(self.controller.experiment.path).trials[0], trial)

    def test_no_tail_waits_for_actual_samples_after_fractional_delay(self):
        self.begin_plain_live(delay=3.2)
        self.live_sample(1)
        self.live_sample(2)
        self.session._on_udp_command("stop")
        for second in range(3, 9):
            self.live_sample(second)
        self.assertIsNotNone(self.controller.capture)
        self.live_sample(9)
        window = self.controller.experiment.pending["window"]
        self.assertIsNotNone(window, self.controller.last_message)
        self.assertEqual(window["mexa"]["duration_s"], 5)
        self.assertEqual(window["duration_s"], 9)
        self.assertGreater(datetime.fromisoformat(window["mexa"]["start"]),
                           datetime.fromisoformat(window["labview_capture"]["no_start"]))

    def test_two_second_pressure_rejected_without_recorded_labview_interval(self):
        self.capture_window()
        summary = pressure_for(self.controller.experiment)
        summary["sample_count"] = 2000
        summary["end"] = (datetime.fromisoformat(summary["start"]) + timedelta(seconds=1.999)).isoformat()
        with self.assertRaisesRegex(ValueError, "shorter"):
            self.controller.experiment.attach_pressure(summary)

    def test_arm_requires_local_confirmations_and_fresh_telemetry(self):
        with self.assertRaisesRegex(ValueError, "Confirm"):
            self.controller.arm_labview(False)
        self.clock += timedelta(seconds=20)
        with self.assertRaisesRegex(ValueError, "Fresh"):
            self.controller.arm_labview(True)
        self.assertFalse(self.controller.labview_armed)
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_unarmed_unknown_protocol_and_bad_correlations_cannot_start(self):
        packet = self.packet("start")
        self.assertFalse(self.controller.handle_labview_packet(packet)["ok"])
        self.controller.arm_labview(True)
        for key in ("protocol", "experiment_id", "trial_id", "capture_id"):
            invalid = dict(packet, **{key: "wrong"})
            with self.subTest(key=key):
                self.assertFalse(self.controller.handle_labview_packet(invalid)["ok"])
        self.assertFalse(self.session.logging_active)
        self.assertIsNone(self.controller.capture)
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_correlated_start_status_stop_duplicates_preserve_one_window_and_log(self):
        request = self.controller.arm_labview(True)
        packet = self.packet("start", request)
        ack = self.controller.handle_labview_packet(packet)
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["state"], "capturing")
        self.assertEqual(ack["capture_id"], request["capture_id"])
        capture, log = self.controller.capture, self.session.log_path
        self.assertIsNotNone(ack["window_start"])
        self.assertTrue(self.controller.handle_labview_packet(packet)["ok"])
        self.assertIs(capture, self.controller.capture)
        self.assertEqual(log, self.session.log_path)
        self.assertEqual(self.controller.handle_labview_packet(self.packet("status", request))["state"], "capturing")
        self.publish(2)
        self.publish(5)
        stop = self.packet("stop", request)
        self.assertEqual(self.controller.handle_labview_packet(stop)["state"], "window_saved")
        saved = self.controller.experiment.path.read_bytes()
        self.assertTrue(self.controller.handle_labview_packet(stop)["ok"])
        self.assertEqual(saved, self.controller.experiment.path.read_bytes())
        self.assertFalse(self.session.logging_active)
        self.assertTrue(Path(log).is_file())
        self.assertTrue(self.session.setpoint_queue.empty())

    def test_summary_attachment_and_stale_completed_stop_leave_new_log_open(self):
        request = self.capture_window()
        summary = pressure_for(self.controller.experiment)
        self.assertEqual(self.controller.handle_labview_packet(summary)["state"], "pressure_saved")
        self.controller.complete(100, 10, basis_confirmed=True)
        self.assertEqual(self.controller.handle_labview_packet(summary)["state"], "completed")
        self.controller.experiment.add_trial({"point": POINT, "method": "repeat"})
        self.publish(10)
        second = self.controller.arm_labview(True)
        self.assertTrue(self.controller.handle_labview_packet(second)["ok"])
        active_log = self.session.log_path
        ack = self.controller.handle_labview_packet(self.packet("stop", request))
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["state"], "completed")
        self.assertTrue(self.session.logging_active)
        self.assertEqual(self.session.log_path, active_log)
        self.assertIsNotNone(self.controller.capture)

    def test_configuration_disarms_and_discard_changes_capture_identity(self):
        request = self.controller.arm_labview(True)
        self.session.max_flow_changed.emit("A", 100)
        self.assertFalse(self.controller.labview_armed)
        self.assertFalse(self.controller.handle_labview_packet(request)["ok"])
        request = self.controller.arm_labview(True)
        self.assertTrue(self.controller.handle_labview_packet(request)["ok"])
        self.controller.cancel_window()
        self.assertNotEqual(request["capture_id"], self.controller.experiment.pending["capture_id"])
        self.assertFalse(self.controller.handle_labview_packet(request)["ok"])
        self.assertFalse(self.session.logging_active)

    def file_ready(self, raw_file):
        summary = pressure_for(self.controller.experiment)
        for key in ("end", "sample_count", "units", "rms_pa",
                    "dominant_frequency_hz", "dominant_amplitude_pa"):
            summary.pop(key)
        summary.update(type="file_ready", raw_file=str(raw_file), format="csv", column="pressure_pa")
        return summary

    def test_async_file_failure_retains_pending_and_reports_error_status(self):
        request = self.capture_window()
        ack = self.controller.handle_labview_packet(self.file_ready(self.root / "missing.csv"))
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["state"], "processing")
        self.await_import()
        status = self.controller.handle_labview_packet(self.packet("status", request))
        self.assertEqual(status["state"], "pressure_error")
        self.assertIn("Pressure import failed", status["pressure_error"])
        self.assertEqual(self.controller.experiment.pending["status"], "pending")
        self.assertNotIn("pressure", self.controller.experiment.pending)

    def test_real_csv_file_ready_end_to_end_then_no_save(self):
        import numpy as np
        self.capture_window()
        path = self.root / "capture.csv"
        values = 3 + 2 * np.sin(2 * np.pi * 125 * np.arange(5000) / 1000)
        with path.open("w", encoding="utf-8") as handle:
            handle.write("pressure_pa\n")
            handle.writelines(f"{value}\n" for value in values)
        packet = self.file_ready(path)
        self.assertTrue(self.controller.handle_labview_packet(packet)["ok"])
        worker = self.controller.pressure_worker
        self.assertTrue(self.controller.handle_labview_packet(packet)["ok"])
        self.assertIs(worker, self.controller.pressure_worker)
        self.await_import()
        trial = self.controller.experiment.pending
        self.assertAlmostEqual(trial["pressure"]["rms_pa"], np.sqrt(2), places=9)
        self.assertEqual(trial["pressure"]["dominant_frequency_hz"], 125)
        self.controller.complete(100, 10, basis_confirmed=True)
        reloaded = Experiment.load(self.controller.experiment.path)
        self.assertEqual(reloaded.trials[0]["status"], "completed")
        self.assertEqual(reloaded.trials[0]["condition_log"]["pressure"]["capture_id"], packet["capture_id"])

    def test_legacy_log_stop_retains_csv_behavior_and_requires_arming_for_window(self):
        self.session._on_udp_command("log")
        self.assertTrue(self.session.logging_active)
        self.assertIsNone(self.controller.capture)
        self.session._on_udp_command("stop")
        self.assertFalse(self.session.logging_active)
        self.controller.arm_labview(True)
        self.session._on_udp_command("log")
        self.assertIsNotNone(self.controller.capture)
        self.publish(2)
        self.publish(5)
        self.session._on_udp_command("stop")
        self.assertIsNotNone(self.controller.experiment.pending["window"])
        self.assertFalse(self.session.logging_active)

    def test_delayed_live_start_reports_actual_averaging_boundary(self):
        baseline = SimpleNamespace(problem=lambda **_: "", log_path=str(self.root / "mexa.jsonl"),
                                   packet={"source_id": "daq-source", "seq": 1,
                                           "acquired_at": self.clock.astimezone(timezone.utc).isoformat()})
        clock = [100.0]
        self.controller._clock = lambda: clock[0]
        with patch.object(Experiment, "response_delay_seconds", new_callable=PropertyMock, return_value=3), \
                patch.object(self.session.mexa, "checked_sample", return_value=baseline):
            request = self.controller.arm_labview(True, live=True)
            start = self.controller.handle_labview_packet(request)
            self.assertEqual(start["state"], "waiting_for_analyser")
            self.assertIsNone(start["window_start"])
            self.assertFalse(self.controller.handle_labview_packet(self.packet("stop", request))["ok"])
            self.assertTrue(self.session.logging_active)
            self.publish(3)
            clock[0] += 3
            self.controller._check_live_freshness()
            status = self.controller.handle_labview_packet(self.packet("status", request))
            self.assertEqual(status["state"], "capturing")
            self.assertEqual(status["window_start"], self.clock.astimezone(timezone.utc).isoformat())
            self.assertEqual(status["minimum_recording_s"], 5)
            self.controller.cancel_window()

    def test_real_tdms_selected_channel_end_to_end(self):
        import numpy as np
        try:
            from nptdms import ChannelObject, TdmsWriter
        except ImportError:
            self.skipTest("Optional npTDMS dependency is not installed")
        self.capture_window()
        path = self.root / "capture.tdms"
        values = 10 + 4 * np.sin(2 * np.pi * 125 * np.arange(5000) / 1000)
        with TdmsWriter(path) as writer:
            writer.write_segment([ChannelObject("DAQ", "pressure", values),
                                  ChannelObject("DAQ", "unused", np.zeros(16))])
        packet = self.file_ready(path)
        packet.update(format="tdms", group="DAQ", scale_pa_per_unit=2)
        self.assertTrue(self.controller.handle_labview_packet(packet)["ok"])
        self.await_import()
        trial = self.controller.experiment.pending
        self.assertAlmostEqual(trial["pressure"]["rms_pa"], 8 / np.sqrt(2), places=9)
        self.assertAlmostEqual(trial["pressure"]["dominant_amplitude_pa"], 8 / np.sqrt(2), places=9)
        self.assertEqual(trial["pressure"]["dominant_frequency_hz"], 125)
        self.controller.complete(100, 10, basis_confirmed=True)
        self.assertEqual(Experiment.load(self.controller.experiment.path).trials[0]["status"], "completed")


class PressureUdpIntegrationTests(unittest.TestCase):
    def test_same_socket_json_ack_sender_legacy_and_bad_datagrams(self):
        ready = threading.Event()
        packets, commands = queue.Queue(), queue.Queue()
        listener = UdpCommandListener(port=0, on_ready=lambda *_: ready.set(), on_command=commands.put)

        def acknowledge(packet, sender):
            packets.put((packet, sender))
            listener.reply(sender, {"protocol": "flow-pressure-v1", "type": "ack", "ok": True,
                                    "request_id": packet["request_id"]})

        listener._on_packet = acknowledge
        listener.start()
        self.addCleanup(listener.stop)
        self.assertTrue(ready.wait(2))
        address = listener._socket.getsockname()
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(client.close)
        client.bind(("127.0.0.1", 0))
        client.settimeout(2)
        packet = {"protocol": "flow-pressure-v1", "type": "status", "request_id": "udp-1"}
        client.sendto(json.dumps(packet).encode(), address)
        data, sender = client.recvfrom(65536)
        self.assertEqual(sender, address)
        self.assertEqual(json.loads(data)["request_id"], "udp-1")
        received, original_sender = packets.get(timeout=2)
        self.assertEqual(received, packet)
        self.assertEqual(original_sender, client.getsockname())
        for command in (b" LOG \n", b"stop"):
            client.sendto(command, address)
        self.assertEqual([commands.get(timeout=2), commands.get(timeout=2)], ["log", "stop"])
        for invalid in (b'{"broken":', b"{" + b"x" * MAX_PACKET_BYTES):
            client.sendto(invalid, address)
            reply, _ = client.recvfrom(65536)
            self.assertFalse(json.loads(reply)["ok"])
        self.assertTrue(packets.empty())
        listener.stop()
        listener._thread.join(timeout=2)
        self.assertFalse(listener._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
