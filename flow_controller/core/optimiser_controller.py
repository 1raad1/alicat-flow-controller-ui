"""Qt orchestration for Bayesian measurements and their analyser delay."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .analyser_response_controller import AnalyserResponseController
from .campaign_export import (PHASE_DELAY, PHASE_WINDOW, WindowRecorder, initial_test_folders,
                              initial_tests_folder)
from .optimisation import (Experiment, MeasurementWindow, FLOW_ABS_TOL, FLOW_REL_TOL, atomic_save,
                           campaign_departures, checked_flow_tolerance, deviation_lines, flow_band)
from ..domain.bayesian import finite, suggest
from ..domain.convergence import DEFAULT_CONSECUTIVE, DEFAULT_MIN_IMPROVEMENT_PPM
from ..domain.pressure import load_pressure_result, process_pressure_file
from ..domain.tdms_capture import (validate_tdms_source, folder_snapshot, find_tdms_capture,
                                   index_tdms_folder, locate_tdms_capture, match_tdms_capture,
                                   match_tdms_capture_indexed, process_tdms_capture)
from ..domain.roles import ROLE_LABELS, ROLE_MAP
from mexa_bridge.records import LiveWindow, epoch


class MissedReading(ValueError):
    """One controller gave no usable reading on one pass; the pass is skipped."""


def _project_trials_for_suggest(trials):
    """Copy only the fields ``suggest()`` reads instead of deep-copying full trial records."""
    projected = []
    for trial in trials:
        entry = {
            "id": trial.get("id"),
            "status": trial.get("status"),
            "point": list(trial["point"]),
        }
        if trial.get("status") == "completed":
            window = trial.get("window")
            result = trial.get("result")
            if isinstance(window, dict):
                w = {}
                if "observed_point" in window:
                    w["observed_point"] = list(window["observed_point"])
                if "mean_flows" in window:
                    w["mean_flows"] = dict(window["mean_flows"])
                if "power_kw" in window:
                    w["power_kw"] = window["power_kw"]
                if "split_rich" in window:
                    w["split_rich"] = window["split_rich"]
                entry["window"] = w
            else:
                entry["window"] = deepcopy(window)
            if isinstance(result, dict):
                entry["result"] = {
                    "corrected_no": result["corrected_no"],
                    "corrected_sem": result.get("corrected_sem"),
                }
            else:
                entry["result"] = deepcopy(result)
        projected.append(entry)
    return projected


class SuggestionWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, config, trials, limits, parent=None):
        super().__init__(parent)
        self.config, self.trials, self.limits = config, _project_trials_for_suggest(trials), dict(limits)

    def run(self):
        try:
            answer = suggest(self.config, self.trials, self.limits, seed=1729 + len(self.trials))
            if not self.isInterruptionRequested():
                self.succeeded.emit(answer)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(f"Could not generate a suggestion: {exc}")


class PressureWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.source = deepcopy(source)

    def run(self):
        try:
            result = (process_pressure_file(self.source) if isinstance(self.source, dict)
                      else load_pressure_result(self.source))
            if not self.isInterruptionRequested():
                self.succeeded.emit(result)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(f"Pressure import failed: {exc}")


class TdmsWorker(QThread):
    """Check after a test's window that its TDMS recording was saved; no waveform is read."""

    succeeded = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, source, capture, baseline=None, path=None, parent=None):
        super().__init__(parent)
        self.source, self.capture = deepcopy(source), deepcopy(capture)
        self.baseline, self.path = deepcopy(baseline), path

    def run(self):
        try:
            result = (locate_tdms_capture(self.path, self.source, self.capture) if self.path else
                      find_tdms_capture(self.source, self.capture, self.baseline or {},
                                        cancel=self.isInterruptionRequested, progress=self.progress.emit,
                                        process=locate_tdms_capture))
            if not self.isInterruptionRequested():
                self.succeeded.emit(result)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(f"TDMS check: {exc} Choose the matching TDMS file to retry.")


def read_recording(job, *, folder_index=None):
    """Read one saved test's recording: the file its check found, else the match in the folder."""
    path = job["path"]
    if path is None or not Path(path).is_file():
        if folder_index is not None:
            path = match_tdms_capture_indexed(folder_index, job["capture"])
        else:
            path = match_tdms_capture(dict(job["source"], folder=job["folder"]), job["capture"])
    return process_tdms_capture(path, dict(job["source"], folder=str(Path(path).parent)), job["capture"])


class PressureReadWorker(QThread):
    """Read the recordings of saved tests one after another, after the campaign."""

    read = Signal(int, object)
    unread = Signal(int, str)
    progress = Signal(str)

    def __init__(self, jobs, parent=None):
        super().__init__(parent)
        self.jobs = deepcopy(jobs)

    def run(self):
        folder_indices = {}
        for index, job in enumerate(self.jobs, 1):
            if self.isInterruptionRequested():
                return
            self.progress.emit(f"Reading the pressure recording of test {job['number']} "
                               f"({index} of {len(self.jobs)}).")
            try:
                folder_index = None
                path = job["path"]
                if path is None or not Path(path).is_file():
                    source_with_folder = dict(job["source"], folder=job["folder"])
                    cache_key = json.dumps(source_with_folder, sort_keys=True)
                    folder_index = folder_indices.get(cache_key)
                    if folder_index is None:
                        folder_index = index_tdms_folder(source_with_folder)
                        folder_indices[cache_key] = folder_index
                summary = read_recording(job, folder_index=folder_index)
            except Exception as exc:
                self.unread.emit(job["number"], str(exc))
            else:
                self.read.emit(job["number"], summary)


class OptimiserController(QObject):
    changed = Signal()
    message = Signal(str)
    progress = Signal(str)
    targets_ready = Signal(object)

    def __init__(self, session, parent=None, *, clock=time.monotonic, preferences=None):
        super().__init__(parent)
        self.session = session
        # ``preferences`` is a QSettings to keep the operator's choices in; with
        # none, they last only as long as this controller.
        self._preferences = preferences
        self.flow_tolerances = self._remembered_tolerances()
        self._was_off = False
        self._faults = 0   # controller communication faults in the open window
        self._missed = 0   # passes skipped in it because a reading was missing
        self.experiment = None
        self.worker = None
        self.pressure_worker = None
        self.labview_armed = False
        self._labview_options = {}
        self._labview_started = False
        self._labview_log_owned = None
        self._trigger_run = None
        self._tdms_baseline = {}
        self._armed_tdms_source = None
        self._pressure_error = None
        self._pressure_job_identity = None
        self._pressure_read = None
        self._file_request = None
        self.capture = None
        self.mexa_capture = None
        self.settle_wait = None
        self._recorder = None
        self._capture_delay = 0.0
        self._capture_started = None    # on ``clock``, when a hand-started window began
        self._response_run_id = None
        self._last_tail_label = None
        self._clock = clock
        self.live_mode = False
        # Whether the page's start button arms the LabVIEW trigger (the usual
        # test, with a pressure recording) or starts a window by hand.
        self.labview_mode = True
        self.draft = {}
        self.last_message = "Bayesian suggestions never send commands; the response test requires confirmation."
        self.response = AnalyserResponseController(session, self, self, preferences=preferences)
        session.samples_updated.connect(self._sample)
        session.mexa.sample_received.connect(self._mexa_sample)
        session.mexa.interrupted.connect(self._mexa_interrupted)
        session.labview_command.connect(self._labview_trigger)
        session.labview_packet.connect(self._labview_packet)
        session.logging_changed.connect(self._logging_changed)
        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(500)
        self._freshness_timer.timeout.connect(self._check_live_freshness)
        self._freshness_timer.start()
        for signal in (session.assignments_changed, session.mode_changed,
                       session.connection_changed, session.monitoring_changed,
                       session.sequence_state_changed,
                       session.max_flow_changed, session.unit_ramp_changed,
                       session.zero_started):
            signal.connect(self._configuration_changed)
        session.communication_fault.connect(self._communication_fault)

    # -- how far each flow meter may sit from its target ----------------
    def _remembered_tolerances(self):
        """The tolerances the operator set earlier, by role; a bad entry is dropped."""
        found = {}
        if self._preferences is None:
            return found
        for role in ROLE_LABELS:
            relative = self._preferences.value(f"flow_tolerance/{role}/relative")
            absolute = self._preferences.value(f"flow_tolerance/{role}/absolute_slpm")
            if relative is None or absolute is None:
                continue
            try:
                found[role] = checked_flow_tolerance(float(relative), float(absolute))
            except (ValueError, TypeError):
                pass
        return found

    def tolerance_for(self, role):
        """``(relative, absolute)`` for one role: the operator's, else the default."""
        return self.flow_tolerances.get(role, (FLOW_REL_TOL, FLOW_ABS_TOL))

    def set_flow_tolerance(self, role, relative, absolute):
        """Set one flow meter's tolerance: a fraction of its target, and SLPM.

        A flow is within tolerance when it is within the larger of the two.
        One window is measured with one set, so none changes while one is open.
        """
        if role not in ROLE_LABELS:
            raise ValueError("Unknown flow-meter role.")
        tolerance = checked_flow_tolerance(relative, absolute)
        if tolerance == self.tolerance_for(role):
            return
        response = getattr(self, "response", None)
        if self.capture or self.settle_wait or (response and response.active):
            raise ValueError("Finish or discard the measurement before changing a flow tolerance.")
        self.flow_tolerances[role] = tolerance
        if self._preferences is not None:
            self._preferences.setValue(f"flow_tolerance/{role}/relative", tolerance[0])
            self._preferences.setValue(f"flow_tolerance/{role}/absolute_slpm", tolerance[1])
        self._say(f"{ROLE_LABELS[role]} tolerance set to ±{tolerance[0] * 100:g}% of its target "
                  f"or ±{tolerance[1]:g} SLPM, whichever is larger.")
        self.changed.emit()

    def set_all_flow_tolerances(self, relative, absolute):
        """Put every flow meter on one tolerance: a fraction of its target, and SLPM."""
        tolerance = checked_flow_tolerance(relative, absolute)
        response = getattr(self, "response", None)
        if self.capture or self.settle_wait or (response and response.active):
            raise ValueError("Finish or discard the measurement before changing a flow tolerance.")
        self.flow_tolerances = {role: tolerance for role in ROLE_LABELS}
        if self._preferences is not None:
            for role in ROLE_LABELS:
                self._preferences.setValue(f"flow_tolerance/{role}/relative", tolerance[0])
                self._preferences.setValue(f"flow_tolerance/{role}/absolute_slpm", tolerance[1])
        self._say(f"Every flow tolerance set to ±{tolerance[0] * 100:g}% of its target or "
                  f"±{tolerance[1]:g} SLPM, whichever is larger.")
        self.changed.emit()

    def reset_flow_tolerances(self):
        """Put every flow meter back on the default tolerance."""
        response = getattr(self, "response", None)
        if self.capture or self.settle_wait or (response and response.active):
            raise ValueError("Finish or discard the measurement before changing a flow tolerance.")
        self.flow_tolerances = {}
        if self._preferences is not None:
            self._preferences.remove("flow_tolerance")
        self._say(f"Every flow tolerance reset to ±{FLOW_REL_TOL * 100:g}% of its target or "
                  f"±{FLOW_ABS_TOL:g} SLPM, whichever is larger.")
        self.changed.emit()

    def flow_band(self, role, target):
        """How far the meter in ``role`` may sit from ``target`` now, in SLPM."""
        return flow_band(target, self.tolerance_for(role))

    def _off_target(self, targets, flows, setpoints):
        """In words, each meter that is outside its tolerance on these readings."""
        found = []
        for role, target in targets.items():
            band = self.flow_band(role, target)
            flow_error, setpoint_error = flows[role] - target, setpoints[role] - target
            if abs(flow_error) > band:
                found.append(f"{ROLE_LABELS.get(role, role)} reads {flows[role]:g} SLPM, "
                             f"{flow_error:+.3g} from its target of {target:g} ± {band:.3g}")
            elif abs(setpoint_error) > (1e-6 if target == 0 else band):
                found.append(f"{ROLE_LABELS.get(role, role)} setpoint is {setpoints[role]:g} SLPM, "
                             f"{setpoint_error:+.3g} from its target of {target:g}")
        return found

    def _off_target_note(self, targets, flows, setpoints):
        found = self._off_target(targets, flows, setpoints)
        return (" Outside tolerance, recorded anyway: " + "; ".join(found) + ".") if found else ""

    @property
    def window_deviations(self):
        """What the open window has recorded outside tolerance so far, in lines."""
        if self.capture is None:
            return []
        return deviation_lines(self.capture.deviations, self.capture.targets,
                               len(self.capture.rows)) + self._fault_lines(
                                   self._faults, self._missed)

    @staticmethod
    def _fault_lines(faults, missed):
        lines = []
        if faults:
            lines.append(f"{faults} controller communication fault{'s' if faults != 1 else ''} "
                         "during the window")
        if missed:
            lines.append(f"{missed} pass{'es' if missed != 1 else ''} skipped for a missing reading")
        return lines

    @staticmethod
    def saved_window_deviations(window):
        """What a saved window recorded outside tolerance, in lines."""
        if not window:
            return []
        return deviation_lines(window.get("flow_deviations"), window.get("target_flows") or {},
                               window.get("samples")) + OptimiserController._fault_lines(
                                   window.get("communication_faults", 0),
                                   window.get("missed_passes", 0))

    def window_departures(self, window):
        """Where a saved window's measured condition leaves this campaign, in sentences."""
        if not window or self.experiment is None:
            return []
        return campaign_departures(window, self.experiment.config)

    def _communication_fault(self, message):
        """A controller read or write went wrong.  The window carries on.

        The pass a reading is missing from is skipped, and a meter that stays
        silent ends the window through the telemetry-gap rule.
        """
        if self.capture is not None or self.settle_wait is not None:
            self._faults += 1
            self.session._log(f"Measurement window continues after a controller fault: {message}.")
            self.changed.emit()

    # -- a burner photo with each window --------------------------------
    @property
    def photo_available(self):
        """Whether this session has a camera to ask."""
        return getattr(self.session, "recording_photo", None) is not None

    @property
    def photo_mode(self):
        """Take a burner photo as each measurement window starts."""
        photos = getattr(self.session, "recording_photo", None)
        return bool(photos is not None and photos.window_enabled)

    @photo_mode.setter
    def photo_mode(self, enabled):
        photos = getattr(self.session, "recording_photo", None)
        if photos is not None:
            photos.set_window_enabled(enabled)
            self.changed.emit()

    def _request_photo(self):
        """Ask for the photo of the window that is starting.

        Returns a sentence for the operator.  The photo is an extra: whether
        it is taken, skipped or fails, the window carries on.
        """
        if not self.photo_mode:
            return ""
        number = self.experiment.pending["number"]
        capture_id = self.experiment.ensure_capture_id()
        requested = datetime.now().astimezone(timezone.utc).isoformat()
        reason = self.session.recording_photo.request_window(
            f"test {number}",
            lambda path: self._photo_saved(capture_id, number, requested, path),
            lambda message: self._photo_failed(number, message))
        if reason:
            self.session._log(f"Burner photo skipped for test {number}: {reason}. "
                              "The measurement window continues.")
            return f" Burner photo skipped: {reason}."
        self.session._log(f"Burner photo requested for test {number}.")
        return " Burner photo requested."

    def _photo_saved(self, capture_id, number, requested, path):
        experiment = self.experiment
        try:
            attached = bool(experiment is not None
                            and experiment.attach_photo(capture_id, path, requested))
        except (ValueError, OSError) as exc:
            self.session._log(f"Burner photo for test {number} was taken but could not be "
                              f"recorded with the test: {exc} File: {path}")
            return
        if attached:
            self.session._log(f"Burner photo for test {number} saved: {path}")
            self.changed.emit()
        else:
            self.session._log(
                f"Burner photo {path} was not recorded with test {number}: its window was "
                "discarded or the test was already saved. The file is kept.")

    def _photo_failed(self, number, message):
        self.session._log(f"Burner photo failed for test {number}: {message}")
        if self.capture is not None or self.settle_wait is not None:
            # Only while its window is open: afterwards the status line holds
            # what became of the window, which matters more than the photo.
            self._say(f"Burner photo for test {number} failed: {message} "
                      "The measurement window continues.")
        else:
            self.changed.emit()

    @property
    def busy(self):
        # Retain the lock until the queued finished signal is handled, not just
        # until run() returns: a success event may still be waiting on the GUI.
        return self.worker is not None or self.pressure_worker is not None

    def _say(self, text):
        problem = getattr(self.experiment, "export_problem", None)
        self.last_message = str(text) + (f" {problem}" if problem else "")
        self.message.emit(self.last_message)

    def create(self, path, config, *, planned_tests=None, min_tests=None,
               min_improvement_ppm=DEFAULT_MIN_IMPROVEMENT_PPM,
               consecutive=DEFAULT_CONSECUTIVE):
        self._require_idle()
        self.disarm_labview()
        self.experiment = Experiment.create(path, config, planned_tests=planned_tests,
                                            min_tests=min_tests,
                                            min_improvement_ppm=min_improvement_ppm,
                                            consecutive=consecutive)
        self.draft.clear()
        self._say("Experiment saved. Bounds and reporting basis are fixed for this campaign.")
        self.changed.emit()

    def extend_plan(self, additional):
        experiment = self._require_experiment()
        if self.busy:
            raise ValueError("Wait for the background calculation to finish before changing the plan.")
        total = experiment.extend_plan(additional)
        self._say(f"Plan extended to {total} completed tests. No flows changed.")
        self.changed.emit()
        return total

    def set_power_tolerance(self, tolerance):
        """Set how far a measured thermal input may sit from the campaign's
        fixed one and still count as it, as a fraction of the fixed input."""
        experiment = self._require_experiment()
        if tolerance == experiment.config.power_tolerance:
            return
        # A suggestion being fitted, or a window being judged, keeps one value.
        self._require_idle()
        kept = experiment.set_power_tolerance(tolerance)
        self._say(f"Thermal input tolerance set to ±{kept * 100:g}% of the fixed "
                  f"{experiment.config.power_kw:g} kW, from the next suggestion on. "
                  "No flows changed.")
        self.changed.emit()

    def load(self, path):
        self._require_idle()
        self.disarm_labview()
        self.experiment = Experiment.load(path)
        if self.experiment.pending:
            self.experiment.ensure_capture_id()
        else:
            self.experiment.refresh_exports()
        self.draft.clear()
        self._say("Experiment opened. A pending test remains pending; no flows were loaded or sent.")
        self.changed.emit()

    def import_trials(self, paths):
        """Add the completed tests of earlier campaign files as training data."""
        self._require_idle()
        experiment = self._require_experiment()
        if experiment.pending:
            raise ValueError("Complete or mark the pending test invalid before importing earlier tests.")
        added, reasons, failures = 0, Counter(), []
        for path in paths:
            try:
                imported, skipped = experiment.import_trials(path)
            except (ValueError, OSError) as exc:
                failures.append(f"{Path(path).name}: {exc}")
                continue
            added += len(imported)
            reasons.update(reason for _number, reason in skipped)
        return self._report_import(added, reasons, failures)

    def import_initial_tests(self):
        """Import every test folder pasted into the campaign's ``initial tests`` folder."""
        self._require_idle()
        experiment = self._require_experiment()
        if experiment.pending:
            raise ValueError("Complete or mark the pending test invalid before importing earlier tests.")
        root = initial_tests_folder(experiment.path)
        folders = initial_test_folders(experiment.path)
        if not folders:
            self._say(f"No test folders in {root}. Copy test folders from earlier campaigns "
                      "there, then import again.")
            self.changed.emit()
            return 0
        imported, skipped, failures = experiment.import_test_folders(folders)
        return self._report_import(len(imported), Counter(reason for _n, reason in skipped),
                                   [f"{name}: {reason}" for name, reason in failures])

    def _report_import(self, added, reasons, failures):
        text = f"Imported {added} earlier test{'' if added == 1 else 's'}. No flows changed."
        if reasons:
            text += f" Skipped {sum(reasons.values())}: " + " ".join(
                f"{count} × {reason}" for reason, count in reasons.most_common())
        if failures:
            text += " Not read: " + " ".join(failures)
        self._say(text)
        self.changed.emit()
        return added

    def _require_idle(self):
        response = getattr(self, "response", None)
        if self.busy or self.capture or self.settle_wait or (response and response.active):
            raise ValueError("Finish the calculation or measurement window first.")

    def _require_experiment(self):
        if self.experiment is None:
            raise ValueError("Create or open an experiment first.")
        return self.experiment

    def limits(self):
        return {role: ceiling for role, unit in self.session.assignments.items() if unit
                and (ceiling := self.session.max_flow_for(unit)) is not None}

    def ask(self):
        self._require_idle()
        experiment = self._require_experiment()
        if experiment.pending:
            raise ValueError("Complete or mark the current test invalid first.")
        if experiment.plan_reached:
            headline = experiment.convergence()["headline"]
            raise ValueError(f"The planned {experiment.planned_tests} tests are complete "
                             f"({headline.lower()}). Extend the plan to continue.")
        self.worker = SuggestionWorker(experiment.config, experiment.trials, self.limits(), self)
        self.worker.succeeded.connect(self._suggestion)
        self.worker.failed.connect(self._say)
        self.worker.finished.connect(self._worker_finished)
        self._say("Calculating a suggestion in the background. Flow control is unchanged.")
        self.changed.emit()
        self.worker.start()

    def _suggestion(self, answer):
        if self.worker is not None and self.worker.isInterruptionRequested():
            return
        try:
            # Recheck limits in case they changed while the worker was fitting.
            targets = self.experiment.config.targets(answer["point"])
            self._check_limits(targets)
            self.experiment.add_trial(answer)
            self.draft.clear()
            self._say("Suggestion saved. Review the point before loading its target fields.")
        except (ValueError, OSError) as exc:
            self._say(str(exc))
        self.changed.emit()

    def _worker_finished(self):
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.deleteLater()
        self.changed.emit()

    def repeat(self, trial_id):
        self._require_idle()
        experiment = self._require_experiment()
        trial = next((t for t in experiment.trials if t["id"] == trial_id), None)
        if trial is None or trial["status"] != "completed":
            raise ValueError("Select a completed test to repeat.")
        self._check_limits(experiment.config.targets(trial["point"]))
        experiment.add_trial({"point": list(trial["point"]), "method": "Operator-requested repeat",
                              "repeat_of": trial_id})
        self.draft.clear()
        self._say("Repeat saved as a new test. No flows changed.")
        self.changed.emit()

    def _pending_targets(self):
        experiment = self._require_experiment()
        if not experiment.pending:
            raise ValueError("Suggest a test first.")
        return experiment.config.targets(experiment.pending["point"])

    def _check_limits(self, targets):
        for role, ceiling in self.limits().items():
            if targets.get(role, 0) > ceiling:
                raise ValueError(f"{role} exceeds its current MAX FLOW ({ceiling:g} SLPM).")

    def _check_assignment(self, targets):
        if not self.session.is_staged:
            raise ValueError("Switch to Staged (RQL) mode first.")
        counts = Counter(ROLE_MAP.get(tuple(pair)) for pair in self.session.selection.values())
        required = {"nh3_rich", "h2_rich", "rich_air", "lean_air"}
        required.update(role for role, target in targets.items() if target > 0)
        for role in required:
            if not self.session.assignments.get(role) or counts[role] != 1:
                raise ValueError(f"Exactly one controller must be assigned to {role}.")
        self._check_limits(targets)

    def prepare_targets(self):
        """Only fill target/setpoint fields. The operator uses existing controls."""
        self._require_idle()
        targets = self._pending_targets()
        self._check_assignment(targets)
        if self.session.sequence_state != "idle":
            raise ValueError("Stop the active sequence before loading experiment targets.")
        if self.experiment.pending.get("window"):
            raise ValueError("This test already has a captured window. Record its result or mark it invalid.")
        self.session.set_autocalc_request(self.experiment.config.request(self.experiment.pending["point"]))
        self.session.set_targets(targets)
        self.targets_ready.emit(dict(targets))
        self._say("Target fields loaded, including pilot/unused lines at zero; no commands sent. "
                  "Review all fields and transitions before applying.")
        return targets

    def _checked_readings(self, targets):
        self._check_assignment(targets)
        if not self.session.is_monitoring or not self.session.controllers_connected:
            raise ValueError("Connect and monitor the controllers before capturing a measurement.")
        if self.session.sequence_state != "idle" or self.session._ramps.active:
            raise ValueError("Finish sequences and ramps before measuring.")
        stamp = getattr(self.session, "_latest_timestamp", None)
        freshness = max(5.0, 3 * self.session.poll_interval_s)
        if stamp is None or not -1 <= (datetime.now() - stamp).total_seconds() <= freshness:
            raise ValueError("Fresh flow telemetry is required. Start a new window after readings recover.")
        samples = self.session.latest_samples()  # never fall back to cached good data
        flows = {role: 0.0 for role in targets}
        setpoints = {role: 0.0 for role in targets}
        for unit in self.session.assigned_units():
            pair = self.session.selection[unit]
            role = ROLE_MAP.get(tuple(pair))
            target = targets.get(role, 0.0)
            sample = samples.get(unit, {})
            try:
                value = finite(sample.get("flow"), f"Fresh flow for unit {unit}")
                setpoint = finite(sample.get("sp"), f"Fresh setpoint for unit {unit}")
            except ValueError as exc:
                raise MissedReading(f"Unit {unit} gave no reading on this pass: {exc}") from None
            # A meter that is part of the test may be off its target: that is
            # recorded with the window, not refused. A line outside the test
            # must be off, because a lit pilot is a different condition.
            if role not in targets:
                tolerance = self.flow_band(role, 0.0)
                if abs(value) > tolerance or abs(setpoint) > 1e-6:
                    raise ValueError(f"Unit {unit}: pilot and all additional gas lines must be off for this measurement.")
            if role in targets:
                flows[role] = value
                setpoints[role] = setpoint
        return stamp, flows, setpoints

    def _measurement_context(self):
        """Return compact, read-only rig metadata for a condition boundary."""
        snapshot = self.session.read_snapshot()
        assigned_units = {unit for unit in snapshot["assignments"].values() if unit}
        return {
            "captured_at": snapshot.get("captured_at"),
            "operating_mode": snapshot.get("combustion", {}).get("operating_mode"),
            "poll_interval_s": snapshot.get("connection", {}).get("poll_interval_s"),
            "units": {unit: snapshot.get("units", {}).get(unit)
                      for unit in sorted(assigned_units)},
            "declared_limits_slpm": snapshot.get("declared_limits", {}),
            "prepared_targets_slpm": snapshot.get("combustion", {}).get(
                "prepared_targets", {}),
            "live_phi": snapshot.get("combustion", {}).get("live_phi", {}),
        }

    def labview_request(self):
        """Read the stable acquisition identity for the current pending condition."""
        experiment = self._require_experiment()
        trial = experiment.pending
        if trial is None:
            raise ValueError("Suggest a test first.")
        return {"protocol": "flow-pressure-v1", "type": "start",
                "request_id": trial["capture_id"] + ":start",
                "experiment_id": experiment.data["id"], "trial_id": trial["id"],
                "capture_id": trial["capture_id"]}

    def export_labview_request(self, path):
        self._require_idle()
        experiment = self._require_experiment()
        if Path(path).resolve() == experiment.path.resolve():
            raise ValueError("LabVIEW request cannot overwrite the experiment file.")
        experiment.ensure_capture_id()
        atomic_save(path, self.labview_request())
        self._say(f"LabVIEW start request saved to {path}. Arm this trial before sending it.")
        return Path(path)

    def arm_labview(self, settled=False, *, live=False):
        self._require_idle()
        targets = self._pending_targets()
        if not settled:
            raise ValueError("Confirm that the burner and all flows are settled before arming LabVIEW.")
        if self.experiment.pending.get("window"):
            raise ValueError("This trial already has a saved window.")
        _stamp, flows, setpoints = self._checked_readings(targets)
        if live:
            self.session.mexa.checked_sample()
        source = self.tdms_source
        baseline = folder_snapshot(source["folder"]) if source else {}
        self.experiment.ensure_capture_id()
        self._armed_tdms_source = source
        self._tdms_baseline = baseline
        self._labview_options = {"settled": True, "live": bool(live)}
        self.labview_armed = True
        self._labview_started = False
        self._pressure_error = None
        self._say("LabVIEW trigger armed for this trial. Start the LabVIEW recording when ready."
                  + self._off_target_note(targets, flows, setpoints))
        self.changed.emit()
        return self.labview_request()

    def disarm_labview(self):
        self.labview_armed = False
        self._labview_options = {}
        self.changed.emit()

    @property
    def tdms_source(self):
        return deepcopy(self.experiment.data.get("tdms_source")) if self.experiment else None

    @property
    def trigger_capture_active(self):
        return self._trigger_run is not None

    @property
    def trigger_collecting_after_stop(self):
        return bool(self._trigger_run and self._trigger_run.get("stop") is not None)

    @property
    def tdms_auto_pending(self):
        return isinstance(self.pressure_worker, TdmsWorker) and self.pressure_worker.path is None

    @property
    def labview_tail_remaining_s(self):
        run = self._trigger_run
        if not run or run.get("stop") is None:
            return 0.0
        return max(0.0, run["deadline"] - self._clock())

    @property
    def capture_timeline(self):
        """Where the running measurement is, in seconds from its start.

        ``stop_s`` is when LabVIEW stopped, None until it has. ``end_s`` is when
        the NO recording may end: the minimum window, and after a LabVIEW stop
        the later of that and the stop plus the analyser's response delay.
        None when no measurement is running.
        """
        if self.capture is None and self.settle_wait is None:
            return None
        run = self._trigger_run
        started = run["started"] if run else self._capture_started
        if started is None or not self.experiment:
            return None
        delay = float(run["delay_s"] if run else
                      self.settle_wait["delay_s"] if self.settle_wait else self._capture_delay)
        stopped = run is not None and run.get("stop") is not None
        return {"now_s": max(0.0, self._clock() - started), "labview": run is not None,
                "delay_s": delay,
                "stop_s": run["stopped"] - started if stopped else None,
                "end_s": (run["deadline"] - started if stopped else
                          delay + self.experiment.config.window_seconds)}

    def configure_tdms_source(self, source):
        self._require_idle()
        experiment = self._require_experiment()
        normalized = validate_tdms_source(source)
        self.disarm_labview()
        experiment.set_tdms_source(normalized)
        channel_text = "two pressure channels" if "transducers" in normalized else "pressure channel"
        self._say(f"TDMS source saved with {channel_text}. Existing LabVIEW log/stop triggers can be used unchanged.")
        self.changed.emit()

    def _labview_trigger(self, command):
        """Record now; after stop retain the same condition for the delayed NO tail."""
        try:
            if command == "log" and self.labview_armed and not self._labview_started:
                self._require_idle()
                if not self.session.logging_active:
                    raise ValueError("Could not open the flow CSV log. Check its destination before recording again.")
                targets = self._pending_targets()
                try:
                    stamp, flows, setpoints = self._checked_readings(targets)
                except MissedReading:
                    # LabVIEW is recording now whatever one controller said on
                    # this pass: open the window and let the next pass fill it.
                    stamp = flows = setpoints = None
                live = self._labview_options.get("live", False)
                baseline = self.session.mexa.checked_sample() if live else None
                delay = self.experiment.response_delay_seconds if live else 0.0
                start = datetime.now().astimezone(timezone.utc)
                run = self.experiment.selected_response_run or {}
                self._trigger_run = {"start": start, "stop": None, "started": self._clock(),
                                    "delay_s": delay, "no_start": start + timedelta(seconds=delay),
                                    "response_run_id": run.get("id") if delay else None,
                                    "source": deepcopy(self._armed_tdms_source),
                                    "baseline": deepcopy(self._tdms_baseline)}
                self._faults = self._missed = 0
                self._begin_window(stamp, flows, setpoints=setpoints, targets=targets, baseline=baseline)
                self._labview_started = True
                self.session.labview_stop_deferred = True
                self._labview_log_owned = self.session.log_path if self.session.logging_active else None
                self.changed.emit()
            elif command == "stop" and self._trigger_run:
                run = self._trigger_run
                if run["stop"] is None:
                    run["stop"] = datetime.now().astimezone(timezone.utc)
                    run["stopped"] = self._clock()
                    run["deadline"] = max(self._clock() + run["delay_s"],
                                          run["started"] + run["delay_s"] + self.experiment.config.window_seconds)
                    self._say("LabVIEW recording stopped. Keep the condition steady while delayed NO recording finishes.")
                    self.changed.emit()
                self._maybe_finish_trigger()
        except (ValueError, OSError) as exc:
            if self._trigger_run:
                self.cancel_window(f"LabVIEW window discarded: {exc}")
            else:
                self._say(f"LabVIEW trigger: {exc}")

    def _trigger_ready(self):
        run = self._trigger_run
        if not run or run["stop"] is None or self.labview_tail_remaining_s > 0 or not self.capture:
            return False
        if not self.capture.stamps:
            return False
        first, last = self.capture.stamps[0], self.capture.stamps[-1]
        minimum = self.experiment.config.window_seconds
        if (len(self.capture.stamps) < 3 or (last - first).total_seconds() < minimum
                or last.timestamp() < max(run["stop"].timestamp() + run["delay_s"],
                                         run["no_start"].timestamp() + minimum)):
            return False
        if self.mexa_capture:
            samples = self.mexa_capture.samples
            if len(samples) < 3:
                return False
            no_start_ts = run["no_start"].timestamp()
            last_ts = last.timestamp()
            def _ts(s):
                fn = getattr(s, "acquired_epoch", None)
                return fn() if fn is not None else epoch(s.packet["acquired_at"])
            start_idx = bisect_left(samples, no_start_ts, key=_ts)
            end_idx = len(samples)
            while end_idx > start_idx and _ts(samples[end_idx - 1]) > last_ts:
                end_idx -= 1
            if (end_idx - start_idx < 3
                    or _ts(samples[end_idx - 1]) - _ts(samples[start_idx]) < minimum):
                return False
        return True

    def _maybe_finish_trigger(self):
        if self._trigger_ready():
            try:
                self.finish_window()
            except OSError as exc:
                self._say(f"Could not save the NO window: {exc}. Recording continues; check the save location.")
        elif self.trigger_collecting_after_stop:
            remaining = self.labview_tail_remaining_s
            tail_label = f"{remaining:.1f}"
            if tail_label != self._last_tail_label:
                self._last_tail_label = tail_label
                self.progress.emit(f"Keep condition steady: {remaining:.0f} s NO tail remaining; "
                                   "waiting for full fresh NO/flow coverage.")
                self.changed.emit()

    def _packet_trial(self, packet):
        if not isinstance(packet, dict) or packet.get("protocol") != "flow-pressure-v1":
            raise ValueError("Expected flow-pressure-v1 JSON object.")
        for key in ("request_id", "experiment_id", "trial_id", "capture_id"):
            if not isinstance(packet.get(key), str) or not 1 <= len(packet[key]) <= 128:
                raise ValueError(f"A bounded {key} string is required.")
        experiment = self._require_experiment()
        if packet["experiment_id"] != experiment.data["id"]:
            raise ValueError("Message belongs to another experiment.")
        trial = next((t for t in experiment.trials if t["id"] == packet["trial_id"]), None)
        if trial is None or trial.get("capture_id") != packet["capture_id"]:
            raise ValueError("Message belongs to an unknown or discarded acquisition.")
        if trial["status"] == "invalid":
            raise ValueError("This trial was marked invalid.")
        return trial

    def _labview_state(self, trial):
        current = bool(self.experiment.pending and trial["id"] == self.experiment.pending["id"])
        if trial["status"] == "completed":
            state = "completed"
        elif trial.get("pressure"):
            state = "pressure_saved"
        elif current and self.pressure_worker:
            state = "processing"
        elif current and self._pressure_error:
            state = "pressure_error"
        elif trial.get("window"):
            state = "window_saved"
        elif current and self.settle_wait:
            state = "waiting_for_analyser"
        elif current and self.capture:
            state = "capturing"
        else:
            state = "armed" if current and self.labview_armed else "unarmed"
        window = trial.get("window") or {}
        window_start = window.get("start")
        if current and self.capture and self.capture.stamps:
            window_start = self.capture.stamps[0].astimezone(timezone.utc).isoformat()
        result = {"state": state, "window_start": window_start,
                  "window_end": window.get("end"),
                  "minimum_recording_s": self.experiment.config.window_seconds}
        if current and self._pressure_error and not trial.get("pressure"):
            result["pressure_error"] = self._pressure_error
        return result

    def handle_labview_packet(self, packet):
        """Handle one correlated message on the GUI thread and return its acknowledgement."""
        response = {"protocol": "flow-pressure-v1", "type": "ack", "ok": False}
        if isinstance(packet, dict):
            response.update({key: packet[key] for key in
                             ("request_id", "experiment_id", "trial_id", "capture_id")
                             if isinstance(packet.get(key), str) and len(packet[key]) <= 128})
        try:
            trial = self._packet_trial(packet)
            kind = packet.get("type")
            if kind == "status":
                pass
            elif kind == "start":
                if not trial.get("window") and not self.capture and not self.settle_wait:
                    if not self.labview_armed or trial is not self.experiment.pending:
                        raise ValueError("Arm the current trial in the flow software before starting it.")
                    was_logging = self.session.logging_active
                    if not was_logging:
                        self.session._udp_start_logging()
                    try:
                        if not self.session.logging_active:
                            raise ValueError("Could not open the flow CSV log.")
                        self.start_window(**self._labview_options)
                    except Exception:
                        if not was_logging and self.session.logging_active:
                            self.session._udp_stop_logging()
                        raise
                    if not was_logging:
                        self._labview_log_owned = self.session.log_path
                    self._labview_started = True
            elif kind == "stop":
                if trial["status"] == "completed":
                    response.update(ok=True, **self._labview_state(trial))
                    return response
                if not trial.get("window"):
                    if not self._labview_started:
                        raise ValueError("This acquisition was not started by LabVIEW.")
                    if self.settle_wait:
                        raise ValueError("Analyser delay is still running; wait for capturing before recording pressure.")
                    self.finish_window()
                if self._labview_log_owned is not None and self.session.log_path == self._labview_log_owned:
                    self.session._udp_stop_logging()
                self._labview_log_owned = None
                self.labview_armed = False
                self.changed.emit()
            elif kind == "pressure_summary":
                if self.busy:
                    raise ValueError("Wait for the current background operation to finish.")
                self.experiment.attach_pressure(packet)
                if trial["status"] == "pending":
                    self._pressure_error = None
                    self._say("Pressure summary saved for this trial. Review and save the NO result.")
                    self.changed.emit()
            elif kind == "file_ready":
                if trial["status"] != "pending" and not trial.get("pressure"):
                    raise ValueError("A completed test cannot receive a new pressure recording.")
                fingerprint = json.dumps({k: v for k, v in packet.items() if k != "request_id"},
                                         sort_keys=True, allow_nan=False)
                if self._file_request != fingerprint or (not self.pressure_worker and not trial.get("pressure")):
                    if trial.get("pressure"):
                        raise ValueError("Pressure is already saved; use status to check completion.")
                    self._start_pressure_import(packet)
                    self._file_request = fingerprint
            else:
                raise ValueError("Unknown message type; use start, stop, status, pressure_summary or file_ready.")
            # Persistence replaces trial objects, so read the committed version.
            trial = self._packet_trial(packet)
            response.update(ok=True, **self._labview_state(trial))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            response["error"] = str(exc)
            self._say(f"LabVIEW: {exc}")
        return response

    def _labview_packet(self, packet, sender):
        self.session._udp.reply(sender, self.handle_labview_packet(packet))

    def import_pressure(self, path):
        self._start_pressure_import(str(path))

    def choose_tdms_file(self, path):
        """Check a named file as the pending test's recording, when the search did not find it."""
        self._start_tdms_check(path=str(path))

    def _start_tdms_check(self, *, path=None, baseline=None):
        self._require_idle()
        experiment = self._require_experiment()
        trial = experiment.pending
        acquisition = ((trial or {}).get("window") or {}).get("labview_capture")
        if not acquisition:
            raise ValueError("Record a window using the armed LabVIEW log/stop triggers first.")
        if trial.get("pressure"):
            raise ValueError("Pressure is already saved for this trial.")
        source = acquisition.get("tdms_source")
        if not source:
            raise ValueError("Choose the TDMS source folder, pressure channels and calibrations first.")
        capture = {key: value for key, value in self.labview_request().items()
                   if key in ("experiment_id", "trial_id", "capture_id")}
        capture.update(start=acquisition["start"], end=acquisition["stop"])
        self._pressure_job_identity = tuple(capture[key] for key in ("experiment_id", "trial_id", "capture_id"))
        self._pressure_error = None
        self.pressure_worker = TdmsWorker(source, capture, baseline=baseline, path=path, parent=self)
        self.pressure_worker.succeeded.connect(self._recording_found)
        self.pressure_worker.failed.connect(self._pressure_failed)
        self.pressure_worker.progress.connect(self.progress)
        self.pressure_worker.finished.connect(self._pressure_finished)
        self._say("NO window saved. Checking in the background that the TDMS recording was saved.")
        self.changed.emit()
        self.pressure_worker.start()

    def _recording_found(self, found):
        if self.pressure_worker is not None and self.pressure_worker.isInterruptionRequested():
            return
        try:
            if (found["capture_id"] != self._pressure_job_identity[2]
                    or not self.experiment.attach_recording(found)):
                raise ValueError("The TDMS recording found belongs to another acquisition.")
            self._pressure_error = None
            self._say(f"Pressure recording found: {Path(found['path']).name}, "
                      f"{found['duration_s']:.4g} s. It is read with Read pressure recordings, "
                      "at any time after this test is saved.")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self._pressure_failed(str(exc))
        self.changed.emit()

    @property
    def pressure_activity(self):
        """What the pressure worker is doing, for the status text: None when idle."""
        worker = self.pressure_worker
        if worker is None:
            return None
        return ("reading" if isinstance(worker, PressureReadWorker) else
                "checking" if isinstance(worker, TdmsWorker) else "processing")

    def pressure_backlog(self):
        """Saved tests of this campaign with a recorded TDMS interval and no pressure result yet."""
        if self.experiment is None:
            return []
        return [trial for trial in self.experiment.trials
                if trial["status"] == "completed" and not trial.get("pressure")
                and trial.get("capture_id") and trial.get("imported_from") is None
                and ((trial.get("window") or {}).get("labview_capture") or {}).get("tdms_source")]

    def read_pressure_recordings(self):
        """Read every waiting recording in the background and attach each result to its test."""
        self._require_idle()
        experiment = self._require_experiment()
        backlog = self.pressure_backlog()
        if not backlog:
            raise ValueError("No saved test has a pressure recording waiting to be read.")
        folder = (experiment.data.get("tdms_source") or {}).get("folder")
        jobs = []
        for trial in backlog:
            acquisition = trial["window"]["labview_capture"]
            source = acquisition["tdms_source"]
            jobs.append({"number": trial["number"], "source": source,
                         "folder": folder or source["folder"],
                         "path": (trial.get("pressure_recording") or {}).get("path"),
                         "capture": {"experiment_id": experiment.data["id"], "trial_id": trial["id"],
                                     "capture_id": trial["capture_id"],
                                     "start": acquisition["start"], "end": acquisition["stop"]}})
        self._pressure_read = {"total": len(jobs), "read": [], "unread": []}
        self._pressure_error = None
        self.pressure_worker = PressureReadWorker(jobs, self)
        self.pressure_worker.read.connect(self._recording_read)
        self.pressure_worker.unread.connect(self._recording_unread)
        self.pressure_worker.progress.connect(self.progress)
        self.pressure_worker.finished.connect(self._pressure_read_finished)
        self._say(f"Reading the pressure recordings of {len(jobs)} saved tests in the background.")
        self.changed.emit()
        self.pressure_worker.start()

    def _recording_read(self, number, summary):
        try:
            self.experiment.attach_pressure(summary, defer_exports=True)
            self._pressure_read["read"].append(number)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self._pressure_read["unread"].append((number, str(exc)))
        self.changed.emit()

    def _recording_unread(self, number, reason):
        self._pressure_read["unread"].append((number, reason))

    def _pressure_read_finished(self):
        report = self._pressure_read
        if report and report["read"] and self.experiment is not None:
            self.experiment.refresh_exports()
        text = f"Pressure read for {len(report['read'])} of {report['total']} tests."
        if report["unread"]:
            text += " Not read: " + " ".join(
                f"Test {number}: {reason}" for number, reason in report["unread"])
        self._say(text)
        self._pressure_finished()

    def _start_pressure_import(self, source):
        self._require_idle()
        experiment = self._require_experiment()
        trial = experiment.pending
        if not trial or not trial.get("window"):
            raise ValueError("Finish the measurement window before importing pressure.")
        if trial.get("pressure"):
            raise ValueError("Pressure is already saved for this trial.")
        self._pressure_job_identity = (experiment.data["id"], trial["id"], trial["capture_id"])
        self._pressure_error = None
        self.pressure_worker = PressureWorker(source, self)
        self.pressure_worker.succeeded.connect(self._pressure_result)
        self.pressure_worker.failed.connect(self._pressure_failed)
        self.pressure_worker.finished.connect(self._pressure_finished)
        self._say("Reading the completed recording and calculating pressure metrics in the background.")
        self.changed.emit()
        self.pressure_worker.start()

    def _pressure_result(self, summary):
        if self.pressure_worker is not None and self.pressure_worker.isInterruptionRequested():
            return
        try:
            identity = tuple(summary[key] for key in ("experiment_id", "trial_id", "capture_id"))
            if identity != self._pressure_job_identity:
                raise ValueError("Imported pressure belongs to another acquisition.")
            self.experiment.attach_pressure(summary)
            self._pressure_error = None
            if "transducers" in summary:
                readings = ", ".join(
                    f"{item['label']} peak spectrum {item['metrics']['dominant_amplitude_pa']:.4g} Pa RMS "
                    f"at {item['metrics']['dominant_frequency_hz']:.4g} Hz"
                    for item in summary["transducers"])
                self._say(f"Pressure saved: {readings}.")
            else:
                self._say(f"Pressure saved: RMS {summary['rms_pa']:.4g} Pa, "
                          f"dominant frequency {summary['dominant_frequency_hz']:.4g} Hz.")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self._pressure_failed(str(exc))
        self.changed.emit()

    def _pressure_failed(self, error):
        self._pressure_error = str(error)
        self._say(self._pressure_error)
        self.changed.emit()

    def _pressure_finished(self):
        worker, self.pressure_worker = self.pressure_worker, None
        if worker is not None:
            worker.deleteLater()
        self.changed.emit()

    def start_window(self, settled=False, *, live=False):
        self._require_idle()
        targets = self._pending_targets()
        if not settled:
            raise ValueError(
                "Confirm that the burner and all flows are settled. The analyser must already be "
                "settled unless this campaign has a selected response-delay calibration.")
        if self.experiment.pending.get("window"):
            raise ValueError("This test already has a completed window. Save its result or mark it invalid.")
        stamp, flows, setpoints = self._checked_readings(targets)
        baseline = self.session.mexa.checked_sample() if live else None
        self._labview_started = False
        self._pressure_error = None
        self._faults = self._missed = 0
        delay = self.experiment.response_delay_seconds if live else 0.0
        self._capture_started = self._clock()
        self._recorder = WindowRecorder(self.session)
        self._recorder.add_pass(PHASE_DELAY if delay > 0 else PHASE_WINDOW)
        if delay > 0:
            run = self.experiment.selected_response_run or {}
            self.settle_wait = {
                "started": self._clock(), "delay_s": delay,
                "targets": dict(targets), "response_run_id": run.get("id"),
            }
            self._say(
                f"MEXA receiver logging continues. Waiting {delay:g} s calibrated "
                "response delay before the averaging window.")
            self.changed.emit()
            return
        self._begin_window(stamp, flows, setpoints=setpoints, targets=targets,
                           baseline=baseline)

    def _begin_window(self, stamp, flows, *, setpoints, targets, baseline=None, delay=0.0,
                      response_run_id=None):
        """Start averaging after any response delay has elapsed."""
        live = baseline is not None
        mexa_capture = LiveWindow(baseline) if live else None
        flow_log = self.session.log_path if self.session.logging_active else None
        self.capture = MeasurementWindow(
            self.experiment.config, targets, self.session.assignments,
            rig_context=self._measurement_context(), flow_audit_log=flow_log,
            tolerances={role: self.tolerance_for(role) for role in targets})
        if flows is None:  # the opening pass had a reading missing
            self._missed += 1
        else:
            self.capture.add(stamp, flows, setpoints)
        if self._recorder is None:  # a LabVIEW start comes straight here
            self._recorder = WindowRecorder(self.session)
        self._recorder.add_pass(PHASE_WINDOW)
        self.mexa_capture = mexa_capture
        self._capture_delay = float(delay)
        self._response_run_id = response_run_id
        photo = self._request_photo()
        self._say(("Capturing flows and new MEXA samples. Keep the pilot off and condition steady."
                   if live else "Capturing flows. Average raw dry NO and O2 over the same window.")
                  + photo
                  + (self._off_target_note(targets, flows, setpoints) if flows is not None else ""))
        self.changed.emit()

    def _sample(self, _generation):
        if self._recorder is not None and (self.capture is not None or self.settle_wait is not None):
            self._recorder.add_pass(PHASE_DELAY if self.settle_wait else PHASE_WINDOW)
        if self.capture is None:
            return
        try:
            try:
                stamp, flows, setpoints = self._checked_readings(self.capture.targets)
            except MissedReading as exc:
                # One pass without a reading is left out of the averages. The
                # gap rule below ends the window if the readings stay away.
                self._missed += 1
                self.progress.emit(f"Capturing: pass skipped. {exc}")
                return
            if (self.capture.stamps and
                    (stamp - self.capture.stamps[-1]).total_seconds() > max(5, 3 * self.session.poll_interval_s)):
                raise ValueError("A gap in flow telemetry interrupted the measurement.")
            if (self.capture.stamps and
                    (stamp - self.capture.stamps[0]).total_seconds() > 3600):
                raise ValueError("The measurement exceeded the one-hour capture limit.")
            self.capture.add(stamp, flows, setpoints)
            if self.mexa_capture:
                self.session.mexa.checked_sample()
            elapsed = (self.capture.stamps[-1] - self.capture.stamps[0]).total_seconds()
            now_off = deviation_lines(self.capture.latest, self.capture.targets)
            self.progress.emit(f"Capturing: {elapsed:.0f} / {self.experiment.config.window_seconds:g} s minimum; "
                               f"{len(self.capture.rows)} fresh passes"
                               + (f"; {len(self.mexa_capture.samples)} MEXA samples" if self.mexa_capture else "")
                               + (". Outside tolerance now: " + "; ".join(now_off) if now_off else ""))
            if bool(self.capture.latest) != self._was_off:
                self._was_off = bool(self.capture.latest)
                self.changed.emit()
            self._maybe_finish_trigger()
        except ValueError as exc:
            self.cancel_window(f"Window discarded: {exc}")

    def finish_window(self):
        if self.capture is None:
            raise ValueError("Start a measurement window first.")
        trigger = self._trigger_run
        if trigger and not self._trigger_ready():
            raise ValueError("Wait for LabVIEW stop and the complete delayed NO window; keep the condition steady.")
        try:
            self._checked_readings(self.capture.targets)
        except MissedReading:
            pass  # the last pass is missing one reading; the passes kept are whole
        window = self.capture.finish(end_context=self._measurement_context())
        if self._faults:
            window["communication_faults"] = self._faults
        if self._missed:
            window["missed_passes"] = self._missed
        if self.mexa_capture:
            self.session.mexa.checked_sample()
            no_window = dict(window, start=trigger["no_start"].isoformat()) if trigger else window
            window["mexa"] = self.mexa_capture.finish(no_window, self.experiment.config.window_seconds)
        if trigger:
            source = trigger["source"]
            window["labview_capture"] = {
                "start": trigger["start"].isoformat(), "stop": trigger["stop"].isoformat(),
                "no_start": trigger["no_start"].isoformat(), "no_end": window["end"],
                "delay_s": trigger["delay_s"], "pressure_min_seconds": source["min_recording_s"] if source else 1.0,
                "tdms_source": deepcopy(source),
            }
            if trigger["response_run_id"]:
                window["response_run_id"] = trigger["response_run_id"]
            window["total_observation_s"] = window["duration_s"]
        if self._capture_delay:
            window["pre_window_delay_s"] = self._capture_delay
            window["response_run_id"] = self._response_run_id
            window["total_observation_s"] = self._capture_delay + window["duration_s"]
        samples_note = ""
        if self._recorder is not None:
            # Before the window is saved, so the save that follows lists them.
            try:
                self._recorder.write(self.experiment.path, self.experiment.pending)
            except OSError as exc:
                samples_note = (f" The window's individual samples could not be written to "
                                f"the campaign folder {self.experiment.folder}: {exc}.")
        self.experiment.record_window(window)
        self._recorder = None
        self.capture = None
        self.mexa_capture = None
        self._capture_delay = 0.0
        self._response_run_id = None
        self._trigger_run = None
        self._last_tail_label = None
        self.session.labview_stop_deferred = False
        self.labview_armed = False
        if self._labview_log_owned is not None and self.session.log_path == self._labview_log_owned:
            self.session._udp_stop_logging()
        self._labview_log_owned = None
        self._faults = self._missed = 0
        self._was_off = False
        off = self.saved_window_deviations(window)
        departures = self.window_departures(window)
        self._say(("Window saved with MEXA means. Review the result and save it."
                   if window.get("mexa") else "Window saved. Enter its matching uncorrected dry NO and O2 averages.")
                  + (" It was not within tolerance throughout: " + "; ".join(off)
                     + ". Save the result to keep it, or press Redo window to measure again."
                     if off else "")
                  + (" " + " ".join(departures) + " The test is kept at its measured condition, "
                     "which is where the model is fitted." if departures else "")
                  + samples_note)
        self.changed.emit()
        if trigger and trigger["source"]:
            # A configured TDMS source means this test's pressure is wanted: check
            # now that it was recorded. The result can still be saved without it.
            try:
                self._start_tdms_check(baseline=trigger["baseline"])
            except (ValueError, OSError) as exc:
                self._pressure_failed(f"NO window saved; TDMS check needs attention: {exc}")
        return window

    def redo_window(self):
        """Drop the saved window of the test in hand and make it ready to measure again."""
        self._require_idle()
        experiment = self._require_experiment()
        number = (experiment.pending or {}).get("number")
        experiment.discard_window()
        self.disarm_labview()
        self._pressure_error = None
        self._labview_started = False
        self.session._log(f"Saved window of test {number} dropped at the operator's request.")
        self._say(f"Saved window of test {number} dropped. Re-settle, then measure the test again.")
        self.changed.emit()

    def cancel_window(self, reason="Window discarded. Re-settle before starting another window."):
        abandoned = self.capture is not None or self.settle_wait is not None
        if abandoned:
            self.session._log(str(reason))  # the status line keeps only the latest message
        self._faults = self._missed = 0
        self._was_off = False
        self.capture = None
        self.mexa_capture = None
        self.settle_wait = None
        self._recorder = None
        self._capture_delay = 0.0
        self._response_run_id = None
        self._trigger_run = None
        self._last_tail_label = None
        self.session.labview_stop_deferred = False
        self.labview_armed = False
        self._labview_started = False
        self._labview_options = {}
        if abandoned and self.experiment and self.experiment.pending:
            self.experiment.reset_capture()
        if self._labview_log_owned is not None and self.session.log_path == self._labview_log_owned:
            self.session._udp_stop_logging()
        self._labview_log_owned = None
        self._say(reason)
        self.changed.emit()

    def _logging_changed(self, active, path):
        """Drop the audit-log reference once that log no longer covers the window."""
        capture = self.capture
        if capture is None or capture.flow_audit_log is None:
            return
        if active and str(path) == capture.flow_audit_log:
            return
        stopped = capture.flow_audit_log
        capture.flow_audit_log = None
        self._say(f"Flow logging stopped during the measurement window, so the saved window "
                  f"will not reference the partial log {stopped}. The window continues.")
        self.changed.emit()

    def _configuration_changed(self, *_args):
        if self.capture or self.settle_wait:
            self.cancel_window("Window discarded because the rig configuration or run state changed.")
        elif self.labview_armed:
            self.disarm_labview()
            self._say("LabVIEW disarmed because the rig configuration or run state changed.")

    def _mexa_sample(self, sample):
        if self._recorder is not None:
            run = self._trigger_run
            ts_fn = getattr(sample, "acquired_epoch", None)
            sample_ts = ts_fn() if ts_fn is not None else epoch(sample.packet["acquired_at"])
            early = bool(self.settle_wait) or bool(
                run and sample_ts < run["no_start"].timestamp())
            self._recorder.add_analyser(sample, PHASE_DELAY if early else PHASE_WINDOW)
        if self.mexa_capture:
            try:
                self.mexa_capture.add(sample)
                self._maybe_finish_trigger()
            except ValueError as exc:
                self.cancel_window(f"Window discarded: {exc}")

    def _mexa_interrupted(self, reason):
        if self.mexa_capture or self.settle_wait:
            self.cancel_window(f"Window discarded: {reason}")

    def _check_live_freshness(self):
        if self.settle_wait:
            try:
                baseline = self.session.mexa.checked_sample()
                try:
                    stamp, flows, setpoints = self._checked_readings(self.settle_wait["targets"])
                except MissedReading:
                    return  # try again on the next tick
                elapsed = self._clock() - self.settle_wait["started"]
                remaining = max(0.0, self.settle_wait["delay_s"] - elapsed)
                if remaining > 0:
                    self.progress.emit(
                        f"Response delay: {remaining:.0f} s remaining before averaging; "
                        "transient MEXA data remain in the receiver log.")
                    return
                wait = self.settle_wait
                self.settle_wait = None
                self._begin_window(
                    stamp, flows, setpoints=setpoints, targets=wait["targets"], baseline=baseline,
                    delay=wait["delay_s"],
                    response_run_id=wait.get("response_run_id"))
            except ValueError as exc:
                self.cancel_window(f"Window discarded during response delay: {exc}")
            return
        if self.mexa_capture:
            try:
                self.session.mexa.checked_sample()
                self._recheck_readings()
            except ValueError as exc:
                self.cancel_window(f"Window discarded: {exc}")
        if self._trigger_run:
            try:
                self._recheck_readings()
                self._maybe_finish_trigger()
            except ValueError as exc:
                self.cancel_window(f"Window discarded: {exc}")

    def _recheck_readings(self):
        """Between passes: is the rig still in a state the window may go on in?"""
        try:
            self._checked_readings(self.capture.targets)
        except MissedReading:
            pass  # counted when the pass itself arrives

    def complete(self, no_ppm, o2_percent, no_sem=None, notes="", basis_confirmed=False):
        self._require_idle()
        if not basis_confirmed:
            raise ValueError("Confirm these are uncorrected dry averages from the saved window.")
        value = self._require_experiment().complete(no_ppm, o2_percent, no_sem, notes)
        self.disarm_labview()
        self.draft.clear()
        self._say(f"Saved result and condition log: {value:.3f} ppm NO at "
                  f"{self.experiment.config.reference_o2:g}% O2. "
                  "This is not a total-NOx or combustion-efficiency measurement.")
        self.changed.emit()

    def complete_from_mexa(self, notes=""):
        """Save the pending test from its live MEXA window. No basis confirmation
        is asked for: the capture only accepts validated, uncorrected dry readings."""
        self._require_idle()
        experiment = self._require_experiment()
        measurement = ((experiment.pending or {}).get("window") or {}).get("mexa")
        if not measurement:
            raise ValueError("No saved live MEXA measurement for this test")
        value = experiment.complete(measurement["no_ppm"], measurement["o2_percent"],
                                    notes=notes, from_mexa=True)
        self.disarm_labview()
        self.draft.clear()
        self._say(f"Saved MEXA result and condition log: {value:.3f} ppm NO at "
                  f"{experiment.config.reference_o2:g}% O2. "
                  "No burner commands sent.")
        self.changed.emit()

    def invalidate(self, reason):
        self._require_idle()
        self._require_experiment().invalidate(reason)
        self.disarm_labview()
        self.draft.clear()
        self._say("Test marked invalid, condition log saved, and point excluded from the model. "
                  "Flows are unchanged.")
        self.changed.emit()

    def shutdown(self):
        if self.pressure_worker:
            self.pressure_worker.requestInterruption()
            if not self.pressure_worker.wait(200):
                return False
        if self.worker:
            self.worker.requestInterruption()
            if not self.worker.wait(200):
                return False
        self.capture = None
        self.mexa_capture = None
        self.settle_wait = None
        self._trigger_run = None
        self._last_tail_label = None
        self.session.labview_stop_deferred = False
        self.response.shutdown()
        self._freshness_timer.stop()
        return True
