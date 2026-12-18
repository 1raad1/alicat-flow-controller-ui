"""Durable experiment records and measurement validation, without hardware I/O."""

from __future__ import annotations

from copy import deepcopy
import csv
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

import numpy as np

from ..domain.bayesian import VARIABLE_LABELS, SearchConfig, corrected_no, finite
from ..domain.convergence import (DEFAULT_CONSECUTIVE, DEFAULT_MIN_IMPROVEMENT_PPM,
                                  assess_convergence, default_min_tests,
                                  validate_convergence_settings)
from ..domain.rql import stage1_bulk_velocity
from ..domain.pressure import validate_pressure_summary, pressure_signature
from ..domain.tdms_capture import validate_tdms_source
from ..domain.combustion import CombustionCalculator
from ..domain.gas_properties import O2_CORRECTION_AIR_PERCENT
from ..domain.roles import ROLE_LABELS, ROLES
from mexa_bridge.records import CHANNEL_FIELDS, PROTOCOL, epoch, number

from . import campaign_export


SCHEMA = 6  # 6: one objective (minimise NO); the mapping settings left the config and the plan
SUPPORTED_SCHEMAS = (1, 2, 3, 4, 5, SCHEMA)
# Settings of the removed Map NO + pressure mode. Older files still carry them;
# they are read past, and a campaign that used that mode continues as Minimise NO.
LEGACY_CONFIG_KEYS = frozenset({"objective_mode", "pressure_metric", "mapping_no_weight",
                                "pressure_acquisition"})
LEGACY_PLAN_KEYS = frozenset({"gain_fraction"})
MAX_TRIALS = 500
MAX_EXPERIMENT_BYTES = 50_000_000
FLOW_REL_TOL = .03
FLOW_ABS_TOL = .05  # SLPM measurement acceptance, NOT a safety threshold
# The two above are the defaults. The operator may set others for each flow
# meter, and each saved window records the pairs it was measured with; these
# are the limits of both. A reading outside its tolerance is recorded with the
# window as a deviation: it never discards the window.
FLOW_REL_TOL_RANGE = (0.0, .5)
FLOW_ABS_TOL_RANGE = (.001, 50.0)


def checked_flow_tolerance(relative, absolute):
    """Return ``(relative, absolute)`` as floats, or raise if out of range."""
    relative = finite(relative, "Relative flow tolerance")
    absolute = finite(absolute, "Absolute flow tolerance")
    if not FLOW_REL_TOL_RANGE[0] <= relative <= FLOW_REL_TOL_RANGE[1]:
        raise ValueError(
            f"Relative flow tolerance must be {FLOW_REL_TOL_RANGE[0] * 100:g} to "
            f"{FLOW_REL_TOL_RANGE[1] * 100:g}% of the target.")
    if not FLOW_ABS_TOL_RANGE[0] <= absolute <= FLOW_ABS_TOL_RANGE[1]:
        raise ValueError(
            f"Absolute flow tolerance must be {FLOW_ABS_TOL_RANGE[0]:g} to "
            f"{FLOW_ABS_TOL_RANGE[1]:g} SLPM.")
    return float(relative), float(absolute)


def flow_band(target, tolerance=None):
    """How far a flow may sit from ``target``: the larger of the two limits."""
    relative, absolute = tolerance or (FLOW_REL_TOL, FLOW_ABS_TOL)
    return max(absolute, relative * abs(target))


DEVIATION_KEYS = frozenset({"band_slpm", "passes", "worst_slpm", "setpoint_passes",
                            "worst_setpoint_slpm"})


def deviation_lines(deviations, targets, samples=None):
    """One line of words for each flow meter that left its tolerance."""
    lines = []
    for role, item in (deviations or {}).items():
        name, target = ROLE_LABELS.get(role, role), targets.get(role, 0.0)
        parts = []
        if item["passes"]:
            share = f" ({item['worst_slpm'] / target * 100:+.1f}%)" if target else ""
            parts.append(
                f"flow off by up to {item['worst_slpm']:+.3g} SLPM{share} against a tolerance of "
                f"±{item['band_slpm']:.3g}, in {item['passes']}"
                + (f" of {samples}" if samples else "") + " readings")
        if item["setpoint_passes"]:
            parts.append(f"setpoint off by up to {item['worst_setpoint_slpm']:+.3g} SLPM in "
                         f"{item['setpoint_passes']} readings")
        lines.append(f"{name}: " + "; ".join(parts))
    return lines
MAX_RESPONSE_RUNS = 20
MAX_RESPONSE_SAMPLES = 4000
MAX_STORED_FLOW = 1_000_000.0
RESPONSE_ROLES = frozenset(key for key, _label in ROLES)
CONDITION_LOG_SCHEMA = 1
MAX_PLAN_EXTENSIONS = 100
MAX_EXTENSION_DETAIL = 2000
PLAN_KEYS = frozenset({"planned_tests", "min_tests", "min_improvement_ppm", "consecutive",
                       "extensions"})
EXTENSION_KEYS = frozenset({"at", "from", "to", "completed", "state", "detail"})
# Completed tests copied from another campaign file as training data.
IMPORT_METHOD = "Imported from an earlier campaign"
IMPORT_KEYS = frozenset({"experiment_id", "trial_id", "trial_number", "file", "file_sha256",
                         "imported_at", "source_point", "source_variable_names",
                         "source_reference_o2", "source_method"})


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def default_plan(config):
    return {"planned_tests": None, "min_tests": default_min_tests(config),
            "min_improvement_ppm": DEFAULT_MIN_IMPROVEMENT_PPM,
            "consecutive": DEFAULT_CONSECUTIVE, "extensions": []}


def validate_plan(plan, config):
    """Check a campaign plan object; ``planned_tests`` None means open-ended."""
    if not isinstance(plan, dict):
        raise ValueError("Invalid campaign plan.")
    unknown = set(plan) - PLAN_KEYS
    if unknown:
        raise ValueError(f"Unknown campaign plan field: {sorted(unknown)[0]}.")
    if set(plan) != PLAN_KEYS:
        raise ValueError("Incomplete campaign plan.")
    planned = plan["planned_tests"]
    if planned is not None and (type(planned) is not int
                                or not config.initial_points <= planned <= MAX_TRIALS):
        raise ValueError(
            f"Planned completed tests must be a whole number from {config.initial_points} "
            f"(the initial space-filling points) to {MAX_TRIALS}, or blank for no plan.")
    if plan["min_tests"] is None:
        raise ValueError("Incomplete campaign plan.")
    settings = validate_convergence_settings(
        config, min_improvement_ppm=plan["min_improvement_ppm"],
        consecutive=plan["consecutive"], min_tests=plan["min_tests"])
    if planned is not None and planned < settings["min_tests"]:
        raise ValueError(
            f"Planned completed tests ({planned}) cannot be fewer than the minimum completed "
            f"tests before convergence ({settings['min_tests']}).")
    extensions = plan["extensions"]
    if not isinstance(extensions, list) or len(extensions) > MAX_PLAN_EXTENSIONS:
        raise ValueError("Invalid campaign plan extension list.")
    for item in extensions:
        if not isinstance(item, dict) or set(item) != EXTENSION_KEYS:
            raise ValueError("Invalid campaign plan extension record.")
        if type(item["to"]) is not int or not 1 <= item["to"] <= MAX_TRIALS:
            raise ValueError("Invalid campaign plan extension target.")
        if item["from"] is not None and type(item["from"]) is not int:
            raise ValueError("Invalid campaign plan extension start.")
        if type(item["completed"]) is not int or item["completed"] < 0:
            raise ValueError("Invalid campaign plan extension completed count.")
        if not all(isinstance(item[key], str) for key in ("at", "state", "detail")):
            raise ValueError("Invalid campaign plan extension text.")
        if len(item["detail"]) > MAX_EXTENSION_DETAIL:
            raise ValueError("Campaign plan extension detail is too long.")


def atomic_save(path, data):
    """Commit a complete JSON snapshot or retain the previous file."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=destination.name + ".", suffix=".tmp",
                                             dir=destination.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Experiment:
    def __init__(self, path, data):
        self.path = Path(path)
        self.data = data
        self.revision = 0
        self.export_problem = None
        self._export_cache = {}
        self.config = SearchConfig(**{key: value for key, value in data["config"].items()
                                      if key not in LEGACY_CONFIG_KEYS})

    @classmethod
    def create(cls, path, config, *, planned_tests=None, min_tests=None,
               min_improvement_ppm=DEFAULT_MIN_IMPROVEMENT_PPM,
               consecutive=DEFAULT_CONSECUTIVE):
        path = Path(path)
        if path.exists():
            raise ValueError("That experiment file already exists. Open it or choose a new name.")
        settings = validate_convergence_settings(
            config, min_improvement_ppm=min_improvement_ppm, consecutive=consecutive,
            min_tests=min_tests)
        plan = {"planned_tests": planned_tests, **settings, "extensions": []}
        validate_plan(plan, config)
        data = {"schema": SCHEMA, "id": str(uuid.uuid4()), "created_at": now_iso(),
                "config": config.to_dict(), "trials": [],
                "analyser_response": {"conditions": {"A": None, "B": None},
                                      "runs": [], "selected_run_id": None},
                "objective": "dry NO ppm corrected to fixed O2; not total NOx",
                "pilot": "off during measurements",
                "plan": plan}
        atomic_save(path, data)
        experiment = cls(path, data)
        experiment.refresh_exports()
        return experiment

    def _validate_loaded_trial(self, trial, index, data, identifiers, origins):
        if (not isinstance(trial.get("id"), str) or not trial["id"]
                or type(trial.get("number")) is not int or trial["number"] != index
                or not isinstance(trial.get("method"), str)):
            raise ValueError("Invalid trial identity, number or method.")
        if trial["id"] in identifiers:
            raise ValueError("Duplicate trial ID.")
        identifiers.add(trial["id"])
        self.config.request(trial["point"])
        if trial["status"] not in ("pending", "completed", "invalid"):
            raise ValueError("Invalid trial status.")
        if "capture_id" in trial and (not isinstance(trial["capture_id"], str)
                                       or not 1 <= len(trial["capture_id"]) <= 128):
            raise ValueError("Invalid pressure capture ID.")
        origin = trial.get("imported_from")
        if origin is not None:
            validate_import_record(origin)
            key = (origin["experiment_id"], origin["trial_id"])
            if trial["status"] != "completed" or key in origins:
                raise ValueError("Invalid or duplicate imported test.")
            origins.add(key)
            if not np.allclose(trial["point"], self._imported_point(trial["window"]),
                               atol=1e-9, rtol=1e-9):
                raise ValueError("Imported test point does not match its measured flows.")
        # An imported window keeps its own campaign's targets and
        # response calibration, so neither is checked against this one.
        requested = None if origin is not None else trial["point"]
        window_validated = False
        if trial.get("window") is not None:
            validate_window(trial["window"], self.config, requested)
            window_validated = True
            run_id = trial["window"].get("response_run_id")
            response = data.get("analyser_response") or {}
            if origin is None and run_id is not None and not any(
                    run.get("id") == run_id for run in response.get("runs", [])):
                raise ValueError("Measurement window refers to an unknown analyser-response run.")
        if trial["status"] == "completed":
            if not window_validated:
                validate_window(trial["window"], self.config, requested)
            result = trial["result"]
            if not isinstance(result.get("notes", ""), str):
                raise ValueError("Invalid result notes.")
            value, sem = corrected_no(result["no_ppm"], result["o2_percent"],
                                      self.config.reference_o2, result.get("no_sem"))
            if abs(finite(result["corrected_no"], "Corrected NO") - value) > 1e-7:
                raise ValueError("Stored NO correction does not match raw readings.")
            if result.get("corrected_sem") != sem:
                raise ValueError("Stored NO uncertainty does not match raw readings.")
            validate_mexa_result(trial["window"], result)
        if trial.get("pressure") is not None:
            self._validate_pressure(trial["pressure"], trial)
        if trial.get("pressure_recording") is not None:
            validate_recording(trial["pressure_recording"])
        if trial.get("photo") is not None:
            validate_photo(trial["photo"])
        if trial.get("condition_log") is not None:
            validate_condition_log(trial, data, self.config)

    @classmethod
    def load(cls, path):
        path = Path(path)
        if path.stat().st_size > MAX_EXPERIMENT_BYTES:
            raise ValueError("Experiment file exceeds 50 MB.")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["schema"] not in SUPPORTED_SCHEMAS:
                raise ValueError("Unsupported experiment file version.")
            experiment = cls(path, data)
            if data.get("tdms_source") is not None:
                validate_tdms_source(data["tdms_source"], require_folder=False)
            validate_analyser_response(data.get("analyser_response"))
            if data.get("plan") is not None:
                validate_plan(experiment.plan, experiment.config)
            trials = data["trials"]
            if not isinstance(trials, list) or len(trials) > MAX_TRIALS:
                raise ValueError("Invalid trial list.")
            identifiers, origins, pending = set(), set(), 0
            for index, trial in enumerate(trials, 1):
                experiment._validate_loaded_trial(trial, index, data, identifiers, origins)
                pending += trial["status"] == "pending"
            if pending > 1:
                raise ValueError("Only one pending experiment is supported.")
            return experiment
        except (KeyError, TypeError, IndexError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid experiment file: {exc}") from exc

    @property
    def trials(self):
        return self.data["trials"]

    @property
    def pending(self):
        return next((t for t in self.trials if t["status"] == "pending"), None)

    def _plan_view(self):
        """Read-only campaign plan without deepcopy overhead."""
        plan = self.data.get("plan")
        if plan is None:
            return default_plan(self.config)
        if not isinstance(plan, dict):
            raise ValueError("Invalid campaign plan.")
        return plan

    @property
    def plan(self):
        """The campaign plan; files without one are open-ended with default settings."""
        plan = self.data.get("plan")
        if plan is None:
            return default_plan(self.config)
        if not isinstance(plan, dict):
            raise ValueError("Invalid campaign plan.")
        return deepcopy({key: value for key, value in plan.items() if key not in LEGACY_PLAN_KEYS})

    @property
    def planned_tests(self):
        return self._plan_view()["planned_tests"]

    @property
    def completed_count(self):
        """Completed tests run in this campaign; imported tests do not count towards the plan."""
        return sum(trial["status"] == "completed" and not trial.get("imported_from")
                   for trial in self.trials)

    @property
    def imported_count(self):
        return sum(bool(trial.get("imported_from")) for trial in self.trials)

    @property
    def plan_reached(self):
        planned = self.planned_tests
        return planned is not None and self.completed_count >= planned

    def convergence(self):
        plan = self._plan_view()
        return assess_convergence(
            self.config, self.trials, min_improvement_ppm=plan["min_improvement_ppm"],
            consecutive=plan["consecutive"], min_tests=plan["min_tests"])

    def extend_plan(self, additional):
        """Raise the planned completed-test count and record why; returns the new total."""
        if type(additional) is not int or additional < 1:
            raise ValueError("Tests to add must be a whole number of at least 1.")
        plan = self.plan
        completed = self.completed_count
        base = max(plan["planned_tests"] or 0, completed)
        new = base + additional
        if new > MAX_TRIALS:
            raise ValueError(f"The plan cannot exceed the {MAX_TRIALS}-test limit of one campaign "
                             f"({completed} tests completed). Start a new campaign.")
        assessment = self.convergence()
        plan["extensions"].append({"at": now_iso(), "from": plan["planned_tests"], "to": new,
                                   "completed": completed, "state": assessment["state"],
                                   "detail": assessment["detail"][:MAX_EXTENSION_DETAIL]})
        plan["planned_tests"] = new
        validate_plan(plan, self.config)
        data = dict(self.data)
        data["plan"] = plan
        self._commit(data)
        return new

    def set_power_tolerance(self, tolerance):
        """Set how far a measured thermal input may sit from the fixed one and
        still count as it, as a fraction; returns the value kept.

        It decides which tests are flagged and whether the model takes on a
        thermal-input axis, so it applies to every test from the next
        suggestion on. Tests already saved are untouched.
        """
        if self.config.throughput != "power" or self.config.optimise_power:
            raise ValueError("This campaign has no fixed thermal input to hold a tolerance on.")
        config = replace(self.config, power_tolerance=tolerance)
        if config.power_tolerance != self.config.power_tolerance:
            data = dict(self.data)
            data["config"] = dict(data["config"], power_tolerance=config.power_tolerance)
            self._commit(data)
            self.config = config
        return config.power_tolerance

    def _commit(self, data, *, defer_exports=False):
        data["schema"] = SCHEMA
        data["config"] = {key: value for key, value in data["config"].items()
                          if key not in LEGACY_CONFIG_KEYS}
        if isinstance(data.get("plan"), dict):
            data["plan"] = {key: value for key, value in data["plan"].items()
                            if key not in LEGACY_PLAN_KEYS}
        atomic_save(self.path, data)
        self.data = data
        self.revision += 1
        if not defer_exports:
            self.refresh_exports()

    def refresh_exports(self):
        """Rebuild the CSV files of the data folder; a failure never undoes a save."""
        self.export_problem = campaign_export.refresh(self, self._export_cache)
        return self.export_problem

    @property
    def folder(self):
        """The campaign folder holding one folder per test."""
        return campaign_export.campaign_folder(self.path)

    def _response_copy(self):
        data = deepcopy(self.data)
        response = data.setdefault(
            "analyser_response",
            {"conditions": {"A": None, "B": None}, "runs": [], "selected_run_id": None})
        return data, response

    def set_response_condition(self, label, snapshot):
        """Store condition A or B and invalidate calibration for the old transition."""
        label = response_condition_label(label)
        validate_response_condition(snapshot)
        data, response = self._response_copy()
        response["conditions"][label] = deepcopy(snapshot)
        response["selected_run_id"] = None
        validate_analyser_response(response)
        self._commit(data)

    def response_condition(self, label):
        label = response_condition_label(label)
        response = self.data.get("analyser_response") or {}
        return deepcopy((response.get("conditions") or {}).get(label))

    def record_response_run(self, result):
        """Append a completed detector run and select it when it was successful."""
        data, response = self._response_copy()
        if any(response["conditions"].get(label) is None for label in ("A", "B")):
            raise ValueError("Store analyser-response conditions A and B before recording a run.")
        run = deepcopy(result)
        run.setdefault("id", str(uuid.uuid4()))
        run.setdefault("recorded_at", now_iso())
        run.setdefault("successful", True)
        run.setdefault("conditions", deepcopy(response["conditions"]))
        validate_response_run(run)
        if any(existing["id"] == run["id"] for existing in response["runs"]):
            raise ValueError("Duplicate analyser-response run ID.")
        response["runs"].append(run)
        referenced = {
            trial.get("window", {}).get("response_run_id")
            for trial in data.get("trials", []) if trial.get("window")
        } - {None}
        if len(referenced) >= MAX_RESPONSE_RUNS and run["id"] not in referenced:
            raise ValueError(
                "This campaign already references the maximum number of response calibrations.")
        retained = [item for item in response["runs"] if item["id"] in referenced]
        retained_ids = {item["id"] for item in retained}
        for item in reversed(response["runs"]):
            if item["id"] not in retained_ids and len(retained) < MAX_RESPONSE_RUNS:
                retained.append(item)
                retained_ids.add(item["id"])
        response["runs"] = sorted(
            retained, key=lambda item: response["runs"].index(item))
        if run["successful"]:
            response["selected_run_id"] = run["id"]
        elif response.get("selected_run_id") not in {item["id"] for item in response["runs"]}:
            response["selected_run_id"] = None
        validate_analyser_response(response)
        self._commit(data)
        return deepcopy(run)

    def _selected_response_run(self):
        response = self.data.get("analyser_response") or {}
        selected = response.get("selected_run_id")
        return next((run for run in response.get("runs", [])
                     if run.get("id") == selected), None)

    @property
    def selected_response_run(self):
        return deepcopy(self._selected_response_run())

    @property
    def response_delay_seconds(self):
        run = self._selected_response_run()
        return 0.0 if run is None else float(run["recommended_delay_s"])

    @property
    def total_live_logging_seconds(self):
        return self.response_delay_seconds + self.config.window_seconds

    def _clone_for_trial(self, trial_id):
        """Structural copy of ``self.data``, deep-copying only the modified trial."""
        data = dict(self.data)
        trials = list(self.data["trials"])
        data["trials"] = trials
        for index, trial in enumerate(trials):
            if trial["id"] == trial_id:
                copied = deepcopy(trial)
                trials[index] = copied
                return data, copied
        raise KeyError(trial_id)

    def add_trial(self, suggestion):
        if self.pending:
            raise ValueError("Complete or mark the pending test invalid before another suggestion.")
        if len(self.trials) >= MAX_TRIALS:
            raise ValueError("This experiment has reached its 500-test limit. Start a new campaign.")
        self.config.request(suggestion["point"])
        data = dict(self.data)
        data["trials"] = list(self.data["trials"])
        trial = dict(suggestion, id=str(uuid.uuid4()), number=len(self.trials) + 1,
                     status="pending", created_at=now_iso(), window=None, result=None,
                     capture_id=str(uuid.uuid4()))
        data["trials"].append(trial)
        self._commit(data)
        return trial

    def _pending_copy(self):
        pending = self.pending
        if not pending:
            raise ValueError("Suggest a test first.")
        return self._clone_for_trial(pending["id"])

    def record_window(self, window):
        validate_window(window, self.config, self.pending["point"])
        run_id = window.get("response_run_id")
        response = self.data.get("analyser_response") or {}
        if run_id is not None and not any(
                run.get("id") == run_id for run in response.get("runs", [])):
            raise ValueError("Measurement window refers to an unknown analyser-response run.")
        data, trial = self._pending_copy()
        trial["window"] = deepcopy(window)
        self._commit(data)

    def set_tdms_source(self, source):
        profile = validate_tdms_source(source)
        data = dict(self.data)
        trials = list(self.data["trials"])
        data["trials"] = trials
        data["tdms_source"] = profile
        for index, trial in enumerate(trials):
            if trial["status"] == "pending" and not trial.get("pressure"):
                acquisition = (trial.get("window") or {}).get("labview_capture")
                if acquisition is not None:
                    copied = deepcopy(trial)
                    copied["window"]["labview_capture"]["tdms_source"] = deepcopy(profile)
                    copied["window"]["labview_capture"]["pressure_min_seconds"] = profile["min_recording_s"]
                    trials[index] = copied
        self._commit(data)

    def ensure_capture_id(self):
        """Give legacy pending tests a durable identity before external acquisition."""
        data, trial = self._pending_copy()
        if not trial.get("capture_id"):
            trial["capture_id"] = str(uuid.uuid4())
            self._commit(data)
        return trial["capture_id"]

    def discard_window(self):
        """Drop the pending test's saved window so it can be measured again.

        The test keeps its condition and its number. What was attached to the
        dropped window goes with it; files already written stay on disk.
        """
        data, trial = self._pending_copy()
        if not trial.get("window"):
            raise ValueError("This test has no saved window to redo.")
        for key in ("window", "pressure", "pressure_recording", "photo"):
            trial.pop(key, None)
        trial["capture_id"] = str(uuid.uuid4())
        self._commit(data)

    def reset_capture(self):
        """Invalidate messages from an abandoned acquisition, retaining the condition."""
        data, trial = self._pending_copy()
        if trial.get("window"):
            raise ValueError("A saved window cannot be discarded; mark this test invalid instead.")
        trial["capture_id"] = str(uuid.uuid4())
        trial.pop("pressure", None)
        # The photo of an abandoned window is not the photo of the next one.
        # The file itself is left where the camera saved it.
        trial.pop("photo", None)
        self._commit(data)

    def attach_photo(self, capture_id, path, requested_at):
        """Keep the burner photo taken as the pending test's window began.

        Returns False, and changes nothing, when the photo is not this
        test's to keep: its window was abandoned since, the test has been
        saved, or it already has a photo.
        """
        trial = self.pending
        if (trial is None or trial.get("capture_id") != capture_id
                or trial.get("photo") is not None):
            return False
        photo = validate_photo({"capture_id": capture_id, "path": str(path),
                                "requested_at": requested_at, "saved_at": now_iso()})
        data, updated = self._pending_copy()
        updated["photo"] = photo
        self._commit(data)
        return True

    def attach_recording(self, found):
        """Keep where the pending test's pressure recording was found, to read it later.

        ``found`` is what the check of the TDMS file returned. A later choice
        replaces an earlier one. Returns False, and changes nothing, when the
        recording is not this test's to keep: its window was abandoned since,
        or the test has been saved.
        """
        trial = self.pending
        if (trial is None or not trial.get("window")
                or trial.get("capture_id") != found.get("capture_id")):
            return False
        record = validate_recording(dict(found, found_at=now_iso()))
        data, updated = self._pending_copy()
        updated["pressure_recording"] = record
        self._commit(data)
        return True

    def _validate_pressure(self, payload, trial, data=None):
        data = self.data if data is None else data
        summary = validate_pressure_summary(payload)
        # An imported test keeps the pressure summary of the acquisition that made it.
        origin = trial.get("imported_from") or {}
        for key, expected in (("experiment_id", origin.get("experiment_id", data["id"])),
                              ("trial_id", origin.get("trial_id", trial["id"])),
                              ("capture_id", trial.get("capture_id"))):
            if summary[key] != expected:
                raise ValueError(f"Pressure {key} does not match this acquisition.")
        window = trial.get("window")
        if not window:
            raise ValueError("Finish and save the flow/NO window before attaching pressure.")
        start = datetime.fromisoformat(summary["start"]).timestamp()
        end = datetime.fromisoformat(summary["end"]).timestamp()
        flow_start = datetime.fromisoformat(window["start"]).timestamp()
        flow_end = datetime.fromisoformat(window["end"]).timestamp()
        acquisition = window.get("labview_capture")
        minimum = self.config.window_seconds
        if acquisition:
            flow_start = datetime.fromisoformat(acquisition["start"]).timestamp()
            flow_end = datetime.fromisoformat(acquisition["stop"]).timestamp()
            minimum = acquisition["pressure_min_seconds"]
            association = summary.get("association")
            if association and (epoch(association["trigger_start"]) != flow_start
                                or epoch(association["trigger_end"]) != flow_end):
                raise ValueError("Pressure association does not match the recorded LabVIEW interval.")
        # Association tolerance allows the final flow poll to precede recording stop.
        # This does not provide hardware clock synchronization.
        if start < flow_start - 2 or end > flow_end + 2 or end <= flow_start or start >= flow_end:
            raise ValueError("Pressure recording must lie within the recorded LabVIEW interval "
                             "(2 s boundary tolerance). Check clocks and analyser delay.")
        if summary["sample_count"] / summary["sample_rate_hz"] < minimum - 1e-6:
            raise ValueError("Pressure recording is shorter than the campaign measurement window.")
        signature = data.get("pressure_signature")
        if signature is not None and signature != pressure_signature(summary):
            raise ValueError("Pressure channel, calibration or analysis settings differ from this campaign. "
                             "Use the established settings or create a new campaign.")
        return summary

    def attach_pressure(self, payload, *, defer_exports=False):
        """Attach once, or acknowledge an identical retry, without finalising NO.

        A completed test that has no pressure result can still receive one, since
        the recordings are read after the campaign. Nothing else of it changes.
        """
        if not isinstance(payload, dict):
            raise ValueError("Pressure result must be a JSON object.")
        trial = next((t for t in self.trials if t["id"] == payload.get("trial_id")), None)
        if trial is None or trial["status"] == "invalid":
            raise ValueError("Pressure result refers to an unknown or invalid test.")
        summary = self._validate_pressure(payload, trial)
        previous = trial.get("pressure")
        if previous is not None:
            if validate_pressure_summary(previous) != summary:
                raise ValueError("This capture already has a different pressure result; it cannot be overwritten.")
            return False
        data, updated = self._clone_for_trial(trial["id"])
        updated["pressure"] = summary
        data.setdefault("pressure_signature", pressure_signature(summary))
        if updated.get("condition_log") is not None:
            # The condition log of a test saved earlier gains the result read since.
            updated["condition_log"]["pressure"] = deepcopy(summary)
            validate_condition_log(updated, data, self.config)
        self._commit(data, defer_exports=defer_exports)
        return True

    def complete(self, no_ppm, o2_percent, no_sem=None, notes="", *, from_mexa=False):
        data, trial = self._pending_copy()
        validate_window(trial["window"], self.config, trial["point"])
        if bool(trial["window"].get("mexa")) != from_mexa:
            raise ValueError("Use the saved MEXA means for a live window, or manual inputs for a manual window")
        value, sem = corrected_no(no_ppm, o2_percent, self.config.reference_o2, no_sem)
        trial["result"] = {"no_ppm": finite(no_ppm, "NO"),
                           "o2_percent": finite(o2_percent, "O2"),
                           "no_sem": None if no_sem is None else finite(no_sem, "NO SEM"),
                           "corrected_no": value, "corrected_sem": sem,
                           "notes": str(notes)[:4000], "recorded_at": now_iso(),
                           "basis": "uncorrected dry inputs; NO SEM only, no O2 uncertainty"}
        trial["result"]["source"] = "mexa_stream" if from_mexa else "manual"
        validate_mexa_result(trial["window"], trial["result"])
        trial["status"] = "completed"
        trial["condition_log"] = build_condition_log(trial, data, self.config)
        self._commit(data)
        return value

    def _imported_point(self, window):
        """Measured coordinates of a window, as this campaign's operating point."""
        observed = self.config.observed_vector(window)
        return [min(max(value, lower), upper)
                for value, (lower, upper) in zip(observed, self.config.bounds)]

    def import_trials(self, path):
        """Copy the completed tests of another campaign file in as training data.

        Each test keeps its saved flow window and raw NO/O2. Its operating point
        becomes the measured one in this campaign's variables and its NO is
        corrected again to this campaign's reference O2. A test that this campaign
        could not have recorded itself is skipped: outside the limits, a different
        fixed power or fuel split, or a window shorter than this campaign's. Its
        pressure summary is kept when it fits this campaign and dropped otherwise.

        Returns ``(imported, skipped)``: the new trials, and one
        ``(source test number, reason)`` pair per skipped test.
        """
        if self.pending:
            raise ValueError("Complete or mark the pending test invalid before importing earlier tests.")
        path = Path(path)
        if path.resolve() == self.path.resolve():
            raise ValueError("A campaign cannot import its own tests.")
        source = Experiment.load(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return self._import_entries([
            {"experiment_id": source.data["id"], "config": source.config, "file": path.name,
             "sha256": digest, "original": original,
             "folder": campaign_export.case_folder(path, original["number"])}
            for original in source.trials])

    def import_test_folders(self, folders):
        """Import tests from test folders copied out of earlier campaigns.

        Each folder's ``test.json`` carries the test and its campaign's
        identity and settings, so the folder needs nothing else. The checks
        and the result are those of :meth:`import_trials`. Returns
        ``(imported, skipped, failures)``; a failure is a folder that could
        not be read, as a ``(folder name, reason)`` pair.
        """
        if self.pending:
            raise ValueError("Complete or mark the pending test invalid before importing earlier tests.")
        entries, failures = [], []
        for folder in folders:
            folder = Path(folder)
            try:
                record, digest = campaign_export.read_test_record(folder)
                campaign = record["campaign"]
                config = SearchConfig(**{key: value for key, value in campaign["config"].items()
                                         if key not in LEGACY_CONFIG_KEYS})
                original = record["trial"]
                if type(original.get("number")) is not int or not isinstance(original.get("id"), str):
                    raise ValueError("The test record has no test number or ID.")
            except (ValueError, TypeError, KeyError, OSError) as exc:
                failures.append((folder.name, str(exc)))
                continue
            entries.append({"experiment_id": campaign["id"], "config": config,
                            "file": campaign["file"], "sha256": digest, "original": original,
                            "folder": folder})
        imported, skipped = self._import_entries(entries) if entries else ([], [])
        return imported, skipped, failures

    def _import_entries(self, entries):
        data = deepcopy(self.data)
        known = {(data["id"], trial["id"]) for trial in data["trials"]}
        known.update((trial["imported_from"]["experiment_id"], trial["imported_from"]["trial_id"])
                     for trial in data["trials"] if trial.get("imported_from"))
        stamp = now_iso()
        imported, skipped, new_ids = [], [], {}
        for entry in entries:
            original = entry["original"]
            if original.get("status") != "completed":
                continue
            origin = original.get("imported_from") or {}
            identity = (origin.get("experiment_id", entry["experiment_id"]),
                        origin.get("trial_id", original["id"]))
            try:
                if identity in known:
                    raise ValueError("This test is already in this campaign.")
                if len(data["trials"]) >= MAX_TRIALS:
                    raise ValueError("This campaign has reached its 500-test limit.")
                window = deepcopy(original["window"])
                validate_window(window, self.config)
                departures = campaign_departures(window, self.config)
                if departures:
                    raise ValueError(departures[0])
                point = self._imported_point(window)
                self.config.request(point)
                previous = original["result"]
                value, sem = corrected_no(previous["no_ppm"], previous["o2_percent"],
                                          self.config.reference_o2, previous.get("no_sem"))
                result = dict(deepcopy(previous), corrected_no=value, corrected_sem=sem)
                validate_mexa_result(window, result)
                trial = {
                    "id": str(uuid.uuid4()), "number": len(data["trials"]) + 1,
                    "method": IMPORT_METHOD, "point": point, "status": "completed",
                    "created_at": original.get("created_at", stamp),
                    "window": window, "result": result,
                    "capture_id": original.get("capture_id") or str(uuid.uuid4()),
                    "imported_from": {
                        "experiment_id": identity[0], "trial_id": identity[1],
                        "trial_number": original["number"], "file": entry["file"],
                        "file_sha256": entry["sha256"], "imported_at": stamp,
                        "source_point": list(original["point"]),
                        "source_variable_names": list(entry["config"].variable_names),
                        "source_reference_o2": entry["config"].reference_o2,
                        "source_method": original["method"]},
                }
                validate_import_record(trial["imported_from"])
                if original.get("repeat_of") in new_ids:
                    trial["repeat_of"] = new_ids[original["repeat_of"]]
                signature = data.get("pressure_signature")
                pressure = original.get("pressure")
                if pressure:
                    # The search does not use pressure: keep it only when it fits this campaign.
                    try:
                        trial["pressure"] = self._validate_pressure(pressure, trial, data)
                    except ValueError:
                        pass
                if original.get("photo"):
                    # The record of where the burner photo was saved goes with the test.
                    trial["photo"] = deepcopy(original["photo"])
                if trial.get("pressure"):
                    signature = signature or pressure_signature(trial["pressure"])
                trial["condition_log"] = build_condition_log(trial, data, self.config)
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                skipped.append((original.get("number"), str(exc)))
                continue
            if signature is not None:
                data["pressure_signature"] = signature
            data["trials"].append(trial)
            known.add(identity)
            new_ids[original["id"]] = trial["id"]
            imported.append(trial)
            # Before the save below, which writes the rest of the test's folder.
            campaign_export.copy_samples(entry["folder"], self.path, trial)
        if imported:
            self._commit(data)
        return imported, skipped

    def invalidate(self, reason):
        if not str(reason).strip():
            raise ValueError("Enter a reason for marking this test invalid.")
        data, trial = self._pending_copy()
        trial.update(status="invalid", reason=str(reason)[:4000], invalidated_at=now_iso())
        trial["condition_log"] = build_condition_log(trial, data, self.config)
        self._commit(data)

    def _csv_row(self, t, velocity_mode):
        t = t or {}
        result, window = t.get("result") or {}, t.get("window") or {}
        mexa, condition = window.get("mexa") or {}, t.get("condition_log") or {}
        origin, pressure, photo = t.get("imported_from") or {}, t.get("pressure") or {}, t.get("photo") or {}
        channels = {item.get("id"): item for item in pressure.get("transducers", []) if isinstance(item, dict)}
        p1, p2 = channels.get("pressure_1", {}), channels.get("pressure_2", {})
        p1m, p2m = p1.get("metrics", {}), p2.get("metrics", {})
        observed = window.get("observed_point", [None] * 3)
        request = self.config.request(t["point"]) if "point" in t else None
        return {
            "test": t.get("number"), "status": t.get("status"),
            "h2_fraction": getattr(request, "h2_fraction", None),
            "phi_stage1": getattr(request, "phi_stage1", None),
            "phi_overall": getattr(request, "phi_global", None),
            "power_kw": getattr(request, "power_kw", None),
            "split_rich": getattr(request, "split_rich", None),
            "reference_o2": self.config.reference_o2,
            "no_ppm_dry": result.get("no_ppm"), "o2_percent_dry": result.get("o2_percent"),
            "corrected_no_ppm": result.get("corrected_no"), "corrected_no_sem": result.get("corrected_sem"),
            "observed_h2_fraction": observed[0], "observed_phi_stage1": observed[1],
            "observed_phi_overall": observed[2], "observed_power_kw": window.get("power_kw"),
            "observed_split_rich": window.get("split_rich"),
            "window_start": window.get("start"), "window_end": window.get("end"),
            "notes": csv_text(result.get("notes", t.get("reason", ""))),
            "pre_window_delay_s": window.get("pre_window_delay_s", 0),
            "response_run_id": window.get("response_run_id"),
            "total_observation_s": window.get("total_observation_s", window.get("duration_s")),
            "measurement_source": result.get("source", "manual"),
            **{col: mexa.get(k) for col, k in (
                ("mexa_source_id", "source_id"), ("mexa_first_seq", "first_seq"),
                ("mexa_last_seq", "last_seq"), ("mexa_sample_count", "samples"),
                ("mexa_no_sd", "no_sd"), ("mexa_o2_sd", "o2_sd"), ("mexa_audit_log", "log_path"))},
            "trial_id": t.get("id"), "trial_created_at": t.get("created_at"),
            "method": t.get("method"), "repeat_of": t.get("repeat_of"),
            "result_recorded_at": result.get("recorded_at"),
            "invalidated_at": t.get("invalidated_at"),
            "condition_logged_at": condition.get("logged_at"),
            "suggested_predicted_no_ppm": t.get("predicted_no"),
            "suggested_latent_sd_ppm": t.get("latent_sd"),
            "suggested_expected_improvement_ppm": t.get("expected_improvement"),
            "suggestion_seed": t.get("seed"), "suggestion_algorithm_version": t.get("algorithm_version"),
            "flow_ceilings_slpm_json": compact_json(t.get("flow_ceilings_slpm")),
            **{k: t.get(k) for k in (
                "candidate_pool_requested", "sobol_candidate_count", "candidate_pool_generated",
                "candidate_count_feasible", "training_trial_count", "training_data_sha256",
                "fitted_kernel", "signal_variance")},
            "matern_length_scales_json": compact_json(t.get("matern_length_scales")),
            **{k: t.get(k) for k in (
                "white_noise_level", "response_centre_ppm", "response_scale_ppm", "monte_carlo_draws")},
            "flow_window_duration_s": window.get("duration_s"), "flow_window_samples": window.get("samples"),
            **{f"{k}_json": compact_json(window.get(k)) for k in (
                "target_flows", "mean_setpoints", "setpoint_statistics", "mean_flows",
                "flow_statistics", "assignments")},
            "flow_audit_log": window.get("flow_audit_log"),
            "rig_start_json": compact_json(window.get("rig_start")),
            "rig_end_json": compact_json(window.get("rig_end")),
            "mexa_channel_statistics_json": compact_json(mexa.get("channel_statistics")),
            "mexa_cycle_statistics_json": compact_json(mexa.get("cycle_statistics_s")),
            "mexa_received_start": mexa.get("received_start"), "mexa_received_end": mexa.get("received_end"),
            **{f"mexa_{k}_json": compact_json(mexa.get(k)) for k in ("states_seen", "alarms_seen", "warnings_seen")},
            "response_calibration_json": compact_json(condition.get("response_calibration")),
            "condition_log_json": compact_json(condition),
            "capture_id": t.get("capture_id"),
            **{f"pressure_{k}": pressure.get(k) for k in (
                "rms_pa", "dominant_amplitude_pa", "dominant_frequency_hz",
                "rms_window_sd_pa", "start", "end")},
            "pressure_1_label": p1.get("label"),
            "pressure_1_dominant_amplitude_pa": p1m.get("dominant_amplitude_pa"),
            "pressure_1_dominant_frequency_hz": p1m.get("dominant_frequency_hz"),
            "pressure_2_label": p2.get("label"),
            "pressure_2_dominant_amplitude_pa": p2m.get("dominant_amplitude_pa"),
            "pressure_2_dominant_frequency_hz": p2m.get("dominant_frequency_hz"),
            "pressure_raw_file": csv_text(pressure.get("raw_file", "")),
            "pressure_recording_file": csv_text((t.get("pressure_recording") or {}).get("path", "")),
            "pressure_summary_json": compact_json(pressure or None),
            "throughput": self.config.throughput, "inlet_area_mm2": self.config.inlet_area_mm2,
            "bulk_velocity_m_s": (self.config.values(t["point"])["bulk_velocity"] if velocity_mode else None),
            "observed_bulk_velocity_m_s": (
                stage1_bulk_velocity(window["mean_flows"], self.config.inlet_area_mm2)
                if velocity_mode and window.get("mean_flows") else None),
            "pressure_1_rms_pa": p1m.get("rms_pa"), "pressure_2_rms_pa": p2m.get("rms_pa"),
            "imported_from_file": origin.get("file"), "imported_from_test": origin.get("trial_number"),
            "imported_from_experiment_id": origin.get("experiment_id"),
            "imported_from_trial_id": origin.get("trial_id"),
            "photo_file": photo.get("path"), "photo_requested_at": photo.get("requested_at"),
            "photo_saved_at": photo.get("saved_at"),
        }

    def export_csv(self, path, trials=None):
        """One row per test, or per test of ``trials``."""
        if Path(path).resolve() == self.path.resolve():
            raise ValueError("CSV export cannot overwrite the experiment file.")
        trials = self.trials if trials is None else trials
        velocity_mode = self.config.throughput == "bulk_velocity"
        rows = [self._csv_row(t, velocity_mode) for t in trials]
        fields = list(rows[0]) if rows else list(self._csv_row(None, False))
        with Path(path).open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def csv_text(value):
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def compact_json(value):
    """Return stable JSON for a CSV cell, or an empty cell for missing metadata."""
    return "" if value is None else json.dumps(
        value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def response_condition_label(label):
    if not isinstance(label, str) or label.upper() not in ("A", "B"):
        raise ValueError("Analyser-response condition must be A or B.")
    return label.upper()


def _bounded_json(value, name, *, max_depth=5, max_items=40_000, max_bytes=2_000_000):
    """Reject unbounded, non-JSON or non-finite metadata before it reaches a campaign."""
    remaining = [max_items]

    def visit(item, depth):
        remaining[0] -= 1
        if remaining[0] < 0 or depth > max_depth:
            raise ValueError(f"{name} is too large or deeply nested.")
        if item is None or isinstance(item, bool):
            return
        if isinstance(item, (int, float)):
            finite(item, name)
            return
        if isinstance(item, str):
            if len(item) > 4000:
                raise ValueError(f"{name} contains an oversized string.")
            return
        if isinstance(item, list):
            for child in item:
                visit(child, depth + 1)
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str) or not key or len(key) > 128:
                    raise ValueError(f"{name} contains an invalid key.")
                visit(child, depth + 1)
            return
        raise ValueError(f"{name} contains a value that cannot be stored as JSON.")

    visit(value, 0)
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} is not valid finite JSON.") from exc
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError(f"{name} is too large.")


def _stored_number(value, name):
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite JSON number.")
    return finite(value, name)


def _iso_timestamp(value, name):
    if not isinstance(value, str) or not value or len(value) > 80:
        raise ValueError(f"{name} must be an ISO timestamp.")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO timestamp.") from exc


def _response_calibration_summary(data, run_id):
    """Freeze the response calibration used without copying thousands of raw samples."""
    if run_id is None:
        return None
    response = data.get("analyser_response") or {}
    run = next((item for item in response.get("runs", []) if item.get("id") == run_id), None)
    if run is None:
        raise ValueError("Condition log refers to an unknown analyser-response run.")
    raw = run.get("raw_samples") or []
    summary = {key: deepcopy(value) for key, value in run.items() if key != "raw_samples"}
    summary["raw_sample_count"] = len(raw)
    summary["raw_samples_sha256"] = hashlib.sha256(json.dumps(
        raw, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    summary["conditions"] = deepcopy(run.get("conditions") or response.get("conditions")
                                     or {"A": None, "B": None})
    return summary


PHOTO_KEYS = {"capture_id", "path", "requested_at", "saved_at"}
# Where the check after a test found its pressure recording, kept for reading it later.
RECORDING_KEYS = {"capture_id", "path", "timing_source", "start", "duration_s", "found_at"}


def validate_photo(photo):
    """Check the record of a test's burner photo, and return it.

    The record is where the camera saved the file and when; the picture
    itself is not read, and may since have been moved.
    """
    if not isinstance(photo, dict) or set(photo) != PHOTO_KEYS:
        raise ValueError("Invalid burner-photo record.")
    for key in ("capture_id", "path"):
        if not isinstance(photo[key], str) or not 0 < len(photo[key]) <= 1000:
            raise ValueError("Invalid burner-photo record.")
    _iso_timestamp(photo["requested_at"], "Photo requested-at")
    _iso_timestamp(photo["saved_at"], "Photo saved-at")
    return dict(photo)


def validate_recording(record):
    """Check the record of where a test's pressure recording was found, and return it.

    The record is the file and the part of it the test's log to stop interval
    selects. The file is not opened here, and may since have been moved.
    """
    if not isinstance(record, dict) or set(record) != RECORDING_KEYS:
        raise ValueError("Invalid pressure-recording record.")
    if (not isinstance(record["capture_id"], str) or not 0 < len(record["capture_id"]) <= 128
            or not isinstance(record["path"], str) or not 0 < len(record["path"]) <= 4096
            or record["timing_source"] not in ("tdms_waveform", "trigger")):
        raise ValueError("Invalid pressure-recording record.")
    _iso_timestamp(record["start"], "Pressure recording start")
    _iso_timestamp(record["found_at"], "Pressure recording found-at")
    if not 0 < _stored_number(record["duration_s"], "Pressure recording duration") <= 86_400:
        raise ValueError("Invalid pressure-recording record.")
    return dict(record)


def build_condition_log(trial, data, config, *, _skip_response_summary=False):
    """Build one self-contained, bounded scientific record for a finalised condition."""
    if trial.get("status") not in ("completed", "invalid"):
        raise ValueError("Only completed or invalid conditions can be finalised in the condition log.")
    result = trial.get("result")
    window = trial.get("window")
    logged_at = (result or {}).get("recorded_at") or trial.get("invalidated_at")
    # An imported window names a response calibration held by its own campaign file.
    response_run_id = (None if trial.get("imported_from") is not None
                       else (window or {}).get("response_run_id"))
    suggestion_exclusions = {
        "id", "number", "status", "created_at", "window", "result",
        "condition_log", "reason", "invalidated_at", "pressure", "capture_id",
        "photo", "pressure_recording",
    }
    suggestion = {key: deepcopy(value) for key, value in trial.items()
                  if key not in suggestion_exclusions}
    record = {
        "schema": CONDITION_LOG_SCHEMA,
        "logged_at": logged_at,
        "outcome": trial["status"],
        "trial": {
            "id": trial["id"], "number": trial["number"],
            "created_at": trial["created_at"], "method": trial["method"],
            "repeat_of": trial.get("repeat_of"),
        },
        "suggestion": suggestion,
        "requested_condition": {
            "variables": config.values(trial["point"]),
            "variable_names": list(config.variable_names),
            "target_flows_slpm": config.targets(trial["point"]),
            "reference_o2_percent": config.reference_o2,
            "objective": data.get("objective"),
            "pilot_requirement": data.get("pilot"),
        },
        "measurement_window": deepcopy(window),
        "result": deepcopy(result),
        "invalid_reason": trial.get("reason") if trial["status"] == "invalid" else None,
        "response_calibration": (None if _skip_response_summary
                                 else _response_calibration_summary(data, response_run_id)),
    }
    if trial.get("pressure") is not None:
        record["pressure"] = deepcopy(trial["pressure"])
    if trial.get("photo") is not None:
        record["photo"] = deepcopy(trial["photo"])
    if not _skip_response_summary:
        _bounded_json(record, "Condition log", max_depth=12, max_items=5000,
                      max_bytes=100_000)
    return record


def validate_import_record(record):
    """Check the provenance stored with a test imported from another campaign."""
    if not isinstance(record, dict) or set(record) != IMPORT_KEYS:
        raise ValueError("Invalid imported-test record.")
    _bounded_json(record, "Imported-test record", max_depth=3, max_items=100, max_bytes=10_000)
    names, point = record["source_variable_names"], record["source_point"]
    if (any(not isinstance(record[key], str) or not record[key]
            for key in ("experiment_id", "trial_id", "file", "file_sha256"))
            or not isinstance(record["source_method"], str)
            or type(record["trial_number"]) is not int or record["trial_number"] < 1
            or not isinstance(names, list) or not isinstance(point, list)
            or len(names) != len(point) or not 3 <= len(point) <= 6
            or any(not isinstance(name, str) for name in names)):
        raise ValueError("Invalid imported-test record.")
    _iso_timestamp(record["imported_at"], "Imported-at")
    _stored_number(record["source_reference_o2"], "Source reference O2")
    for value in point:
        _stored_number(value, "Source coordinate")


def validate_condition_log(trial, data, config):
    """Reject inconsistent or unbounded per-condition records while allowing legacy absence."""
    record = trial.get("condition_log")
    expected_fields = {
            "schema", "logged_at", "outcome", "trial", "suggestion",
            "requested_condition", "measurement_window", "result", "invalid_reason",
            "response_calibration"}
    if trial.get("pressure") is not None:
        expected_fields.add("pressure")
    if trial.get("photo") is not None:
        expected_fields.add("photo")
    if not isinstance(record, dict) or set(record) != expected_fields:
        raise ValueError("Invalid condition-log fields.")
    _bounded_json(record, "Condition log", max_depth=12, max_items=5000,
                  max_bytes=100_000)
    if record["schema"] != CONDITION_LOG_SCHEMA or trial["status"] not in ("completed", "invalid"):
        raise ValueError("Unsupported condition-log version or outcome.")
    _iso_timestamp(record["logged_at"], "Condition logged-at")
    frozen = record.get("response_calibration")
    if frozen is not None:
        response_run_id = (None if trial.get("imported_from") is not None
                           else (trial.get("window") or {}).get("response_run_id"))
        runs = (data.get("analyser_response") or {}).get("runs") or []
        has_run = (response_run_id is not None
                   and any(run.get("id") == response_run_id for run in runs))
        if not has_run or not isinstance(frozen, dict) or frozen.get("id") != response_run_id:
            raise ValueError("Condition log has the wrong response calibration.")
        expected = build_condition_log(trial, data, config, _skip_response_summary=True)
        expected["response_calibration"] = frozen
    else:
        expected = build_condition_log(trial, data, config)
    if record != expected:
        raise ValueError("Condition log does not match the saved trial, window or result.")


def validate_response_condition(snapshot):
    if not isinstance(snapshot, dict):
        raise ValueError("Analyser-response condition must be a snapshot object.")
    allowed = {"target_flows", "measured_flows", "assignments", "captured_at", "request"}
    if not set(snapshot) <= allowed:
        raise ValueError("Analyser-response condition contains unknown fields.")
    targets = snapshot.get("target_flows")
    measured = snapshot.get("measured_flows")
    assignments = snapshot.get("assignments")
    if not all(isinstance(item, dict) for item in (targets, measured, assignments)):
        raise ValueError("Response-condition flows and assignments must be objects.")
    roles = set(targets)
    if not roles or roles != set(measured) or roles != set(assignments):
        raise ValueError("Response-condition target, measured and assignment roles must match.")
    if not roles <= RESPONSE_ROLES or any(not isinstance(role, str) or not role for role in roles):
        raise ValueError("Response condition contains an unknown controller role.")
    for role in roles:
        for collection, description in ((targets, "target"), (measured, "measured")):
            value = _stored_number(collection[role], f"Response-condition {description} flow")
            if not 0 <= value <= MAX_STORED_FLOW:
                raise ValueError("Response-condition flow is outside the storage range.")
        unit = assignments[role]
        if not isinstance(unit, str) or not unit.strip() or len(unit) > 128:
            raise ValueError("Response-condition assignment must name a controller unit.")
    if len(set(assignments.values())) != len(assignments):
        raise ValueError("A controller unit cannot be assigned to two response-condition roles.")
    _iso_timestamp(snapshot.get("captured_at"), "Response-condition capture time")
    if "request" in snapshot:
        if not isinstance(snapshot["request"], dict):
            raise ValueError("Response-condition request metadata must be an object.")
        _bounded_json(snapshot["request"], "Response-condition request metadata",
                      max_depth=3, max_items=100, max_bytes=16_000)


def _validate_response_raw_samples(samples):
    if not isinstance(samples, list) or not 3 <= len(samples) <= MAX_RESPONSE_SAMPLES:
        raise ValueError("Analyser-response run must contain 3 to 4000 raw samples.")
    previous = None
    saw_baseline = saw_response = False
    allowed_sample = {"timestamp", "elapsed_s", "no_ppm", "seq", "phase", "flow_stable"}
    required_sample = {"timestamp", "elapsed_s", "no_ppm", "seq", "phase"}
    for sample in samples:
        if not isinstance(sample, dict) or set(sample) - allowed_sample:
            raise ValueError("Invalid analyser-response raw sample shape.")
        if not required_sample <= set(sample):
            raise ValueError("Analyser-response raw sample is incomplete.")
        stamp = _stored_number(sample["timestamp"], "Sample timestamp")
        elapsed = _stored_number(sample["elapsed_s"], "Sample elapsed time")
        no_ppm = _stored_number(sample["no_ppm"], "Sample NO")
        seq = sample["seq"]
        if (not 0 <= stamp <= 100_000_000_000 or not -3600 <= elapsed <= 3600
                or not 0 <= no_ppm <= 5000 or type(seq) is not int or seq < 1):
            raise ValueError("Analyser-response raw sample is outside its valid range.")
        phase = sample["phase"]
        if phase == "baseline":
            if saw_response or elapsed > 0:
                raise ValueError("Baseline response samples must precede the command.")
            saw_baseline = True
        elif phase == "response":
            if elapsed < 0:
                raise ValueError("Response samples cannot precede the command.")
            saw_response = True
        else:
            raise ValueError("Analyser-response sample phase must be baseline or response.")
        if "flow_stable" in sample and type(sample["flow_stable"]) is not bool:
            raise ValueError("Analyser-response flow_stable must be Boolean.")
        current = (stamp, elapsed, seq)
        if previous is not None and any(a <= b for a, b in zip(current, previous)):
            raise ValueError("Analyser-response sample timestamps and sequence must advance.")
        previous = current
    if not saw_baseline or not saw_response:
        raise ValueError("Analyser-response samples must cover baseline and response phases.")


def validate_response_run(run):
    if not isinstance(run, dict):
        raise ValueError("Analyser-response run must be an object.")
    _bounded_json(run, "Analyser-response run")
    for key in ("id", "source_id"):
        if not isinstance(run.get(key), str) or not run[key].strip() or len(run[key]) > 128:
            raise ValueError(f"Analyser-response {key} is invalid.")
    for key in ("source", "provenance", "algorithm_version"):
        if key in run and (not isinstance(run[key], str) or not run[key].strip()
                           or len(run[key]) > 512):
            raise ValueError(f"Analyser-response {key} is invalid.")
    _iso_timestamp(run.get("recorded_at"), "Analyser-response recording time")
    if type(run.get("successful")) is not bool:
        raise ValueError("Analyser-response successful flag must be Boolean.")
    timings = ("recommended_delay_s", "command_to_change_s", "command_to_stable_s",
               "flow_to_stable_s")
    values = {}
    for key in timings:
        values[key] = _stored_number(run.get(key), key)
        if not 0 <= values[key] <= 3600:
            raise ValueError("Analyser-response timing is outside 0 to 3600 seconds.")
    if values["command_to_change_s"] > values["command_to_stable_s"]:
        raise ValueError("NO cannot stabilise before its detected change.")
    for key in ("t10_s", "t50_s", "t90_s", "rise_10_90_s"):
        if key in run and run[key] is not None and not 0 <= _stored_number(run[key], key) <= 3600:
            raise ValueError(f"{key} is outside 0 to 3600 seconds.")
    for key in ("baseline_no_ppm", "final_no_ppm", "baseline_sd_ppm", "final_sd_ppm"):
        if key in run and not 0 <= _stored_number(run[key], key) <= 5000:
            raise ValueError(f"{key} is outside the analyser range.")
    if "criteria" in run and not isinstance(run["criteria"], dict):
        raise ValueError("Analyser-response criteria must be an object.")
    if "caveat" in run and (not isinstance(run["caveat"], str) or len(run["caveat"]) > 4000):
        raise ValueError("Analyser-response caveat is invalid.")
    if "conditions" in run:
        conditions = run["conditions"]
        if not isinstance(conditions, dict) or set(conditions) != {"A", "B"}:
            raise ValueError("Analyser-response run has invalid condition snapshots.")
        for snapshot in conditions.values():
            validate_response_condition(snapshot)
    _validate_response_raw_samples(run.get("raw_samples"))


def validate_analyser_response(response):
    if response is None:  # schema-1/2 campaigns created before response calibration
        return
    if not isinstance(response, dict) or set(response) != {"conditions", "runs", "selected_run_id"}:
        raise ValueError("Invalid analyser-response campaign data.")
    conditions = response["conditions"]
    if not isinstance(conditions, dict) or set(conditions) != {"A", "B"}:
        raise ValueError("Analyser-response conditions must contain A and B.")
    for snapshot in conditions.values():
        if snapshot is not None:
            validate_response_condition(snapshot)
    runs = response["runs"]
    if not isinstance(runs, list) or len(runs) > MAX_RESPONSE_RUNS:
        raise ValueError("Invalid analyser-response run history.")
    identifiers = set()
    for run in runs:
        validate_response_run(run)
        if run["id"] in identifiers:
            raise ValueError("Duplicate analyser-response run ID.")
        identifiers.add(run["id"])
    selected = response["selected_run_id"]
    if selected is not None:
        matches = [run for run in runs if run["id"] == selected]
        if len(matches) != 1 or not matches[0]["successful"]:
            raise ValueError("Selected analyser-response run is missing or unsuccessful.")


_COMBUSTION_CALC = CombustionCalculator()


def observed_condition(flows):
    calc = _COMBUSTION_CALC
    flows = {key: max(0.0, finite(value, "Measured flow")) for key, value in flows.items()}
    nh3 = flows.get("nh3_rich", 0) + flows.get("nh3_lean", 0)
    h2 = flows.get("h2_rich", 0) + flows.get("h2_lean", 0)
    if nh3 + h2 <= 0:
        raise ValueError("No measured NH3/H2 fuel flow.")
    point = [h2 / (nh3 + h2),
             calc.phi(flows["nh3_rich"], flows["h2_rich"], flows["rich_air"]),
             calc.phi(nh3, h2, flows["rich_air"] + flows["lean_air"])]
    return point, calc.power_kw({"NH3": nh3, "H2": h2})


def observed_split(flows):
    rich = finite(flows.get("nh3_rich", 0), "Measured rich NH3") + finite(
        flows.get("h2_rich", 0), "Measured rich H2")
    lean = finite(flows.get("nh3_lean", 0), "Measured lean NH3") + finite(
        flows.get("h2_lean", 0), "Measured lean H2")
    if rich + lean <= 0:
        raise ValueError("No measured NH3/H2 fuel flow.")
    return rich / (rich + lean)


def _window_tolerances(window, roles):
    """The tolerance of each role in a saved window; the defaults if it names none.

    A window records one pair for each flow meter. One saved before that
    records a single pair, or nothing, for all of them.
    """
    stored = window.get("tracking_tolerances")
    if stored is not None:
        if not isinstance(stored, dict) or set(stored) != set(roles):
            raise ValueError("Saved flow tolerances do not match the target-flow roles.")
        result = {}
        for role, item in stored.items():
            if not isinstance(item, dict) or set(item) != {"relative", "absolute_slpm"}:
                raise ValueError("Invalid saved flow tolerance.")
            result[role] = checked_flow_tolerance(
                _stored_number(item["relative"], "Relative flow tolerance"),
                _stored_number(item["absolute_slpm"], "Absolute flow tolerance"))
        return result
    shared = checked_flow_tolerance(
        _stored_number(window.get("tracking_relative_tolerance", FLOW_REL_TOL),
                       "Relative flow tolerance"),
        _stored_number(window.get("tracking_absolute_tolerance_slpm", FLOW_ABS_TOL),
                       "Absolute flow tolerance"))
    return {role: shared for role in roles}


def _window_deviations(window, targets, tolerances):
    """The recorded excursions of a saved window, checked for form."""
    deviations = window.get("flow_deviations")
    if deviations is None:
        return {}
    if not isinstance(deviations, dict) or not deviations or not set(deviations) <= set(targets):
        raise ValueError("Invalid flow-deviation record.")
    for role, item in deviations.items():
        if not isinstance(item, dict) or set(item) != DEVIATION_KEYS:
            raise ValueError("Invalid flow-deviation record.")
        counts = [item["passes"], item["setpoint_passes"]]
        if (any(type(count) is not int or not 0 <= count <= window["samples"] for count in counts)
                or not any(counts)):
            raise ValueError("Flow-deviation counts do not match the window.")
        for key in ("worst_slpm", "worst_setpoint_slpm"):
            if abs(_stored_number(item[key], "Flow deviation")) > MAX_STORED_FLOW:
                raise ValueError("Flow deviation is out of range.")
        band = flow_band(_stored_number(targets[role], "Target flow"), tolerances[role])
        if not np.isclose(_stored_number(item["band_slpm"], "Flow tolerance band"), band,
                          atol=1e-12, rtol=1e-9):
            raise ValueError("Flow-deviation band does not match the saved tolerance.")
    return deviations


def _validate_role_statistics(statistics, means, targets, samples, kind, tolerances,
                              deviations):
    """Check one window's per-role statistics against themselves and its record.

    A minimum or maximum outside the role's tolerance is accepted only when the
    window also records that excursion, and the two must agree.
    """
    label = kind.capitalize()
    count_key, worst_key = (("passes", "worst_slpm") if kind == "flow" else
                            ("setpoint_passes", "worst_setpoint_slpm"))
    for role, item in statistics.items():
        if not isinstance(item, dict) or set(item) != {
                "count", "target_slpm", "mean_slpm", "sd_slpm", "min_slpm", "max_slpm"}:
            raise ValueError(f"Invalid per-role {kind} statistics.")
        if type(item["count"]) is not int or item["count"] != samples:
            raise ValueError(f"{label}-statistic sample count does not match the window.")
        target = _stored_number(item["target_slpm"], f"Target {kind}")
        mean = _stored_number(item["mean_slpm"], f"Mean {kind}")
        sd = _stored_number(item["sd_slpm"], f"{label} standard deviation")
        minimum = _stored_number(item["min_slpm"], f"Minimum {kind}")
        maximum = _stored_number(item["max_slpm"], f"Maximum {kind}")
        tracking_tolerance = flow_band(target, tolerances[role])
        serialization_epsilon = 8 * np.spacing(
            max(1.0, abs(target), tracking_tolerance))
        if (not np.isclose(target, targets[role], atol=1e-12, rtol=1e-12)
                or not np.isclose(mean, means[role], atol=1e-12, rtol=1e-12)
                or not 0 <= minimum <= MAX_STORED_FLOW
                or not minimum - 1e-12 <= mean <= maximum + 1e-12
                or maximum > MAX_STORED_FLOW or sd < 0):
            raise ValueError(f"Per-role {kind} statistics are inconsistent.")
        excursion = max(abs(minimum - target), abs(maximum - target))
        outside = excursion > tracking_tolerance + serialization_epsilon
        # A line that is off must be commanded off: any setpoint there counts.
        counted = excursion > 1e-6 if kind == "setpoint" and target == 0 else outside
        recorded = bool(deviations.get(role, {}).get(count_key, 0))
        if (outside and not recorded) or (recorded and not counted) or (
                recorded and not np.isclose(abs(deviations[role][worst_key]), excursion,
                                            atol=1e-9, rtol=1e-9)):
            raise ValueError(f"Per-role {kind} statistics are inconsistent.")


def _validate_window_targets(window, config, requested_point):
    targets = window.get("target_flows")
    statistics = window.get("flow_statistics")
    if (targets is None) != (statistics is None):
        raise ValueError("Target flows and flow statistics must be saved together.")
    tolerances, deviations = {}, {}
    if targets is not None:
        if not isinstance(targets, dict) or set(targets) != set(window["mean_flows"]):
            raise ValueError("Saved target-flow roles do not match the measured roles.")
        if requested_point is not None:
            expected_targets = config.targets(requested_point)
            if set(targets) != set(expected_targets) or any(
                    abs(_stored_number(targets[role], "Target flow") - expected_targets[role]) > 1e-8
                    for role in targets):
                raise ValueError("Saved target flows do not match the requested condition.")
        if not isinstance(statistics, dict) or set(statistics) != set(targets):
            raise ValueError("Flow statistics do not cover every target role.")
        tolerances = _window_tolerances(window, targets)
        deviations = _window_deviations(window, targets, tolerances)
        _validate_role_statistics(
            statistics, window["mean_flows"], targets, window["samples"], "flow", tolerances,
            deviations)
    elif "flow_deviations" in window:
        raise ValueError("Flow deviations need the target flows they are measured against.")
    mean_setpoints = window.get("mean_setpoints")
    setpoint_statistics = window.get("setpoint_statistics")
    if (mean_setpoints is None) != (setpoint_statistics is None):
        raise ValueError("Mean setpoints and setpoint statistics must be saved together.")
    if mean_setpoints is not None:
        if (targets is None or not isinstance(mean_setpoints, dict)
                or set(mean_setpoints) != set(targets)
                or not isinstance(setpoint_statistics, dict)
                or set(setpoint_statistics) != set(targets)):
            raise ValueError("Setpoint statistics do not match the target-flow roles.")
        _validate_role_statistics(
            setpoint_statistics, mean_setpoints, targets, window["samples"], "setpoint",
            tolerances, deviations)
    elif any(item["setpoint_passes"] for item in deviations.values()):
        raise ValueError("Setpoint deviations need the setpoint statistics they come from.")


def campaign_departures(window, config):
    """Where a window's measured condition leaves the campaign, one sentence each.

    A campaign's own test is saved and fitted at its measured point all the
    same, so these are shown to the operator, not enforced. A test imported
    from another campaign is refused on any of them.
    """
    found = []
    observed = config.observed_vector(window)
    for name, value, (lower, upper) in zip(config.variable_names, observed, config.bounds):
        if not lower - 1e-10 <= value <= upper + 1e-10:
            found.append(f"Measured {VARIABLE_LABELS[name]} {value:.4g} is outside the campaign "
                         f"bounds {lower:.4g} to {upper:.4g}.")
    # With a searched bulk velocity the thermal input differs at every point.
    if (config.throughput == "power" and not config.optimise_power
            and abs(window["power_kw"] / config.power_kw - 1) > config.power_tolerance):
        found.append(f"Measured thermal input {window['power_kw']:.4g} kW differs from this "
                     f"campaign's fixed {config.power_kw:.4g} kW by more than "
                     f"{config.power_tolerance * 100:g}%.")
    if not config.optimise_split:
        split = observed_split(window["mean_flows"])
        if abs(split / config.split_rich - 1) > .03:
            found.append(f"Measured stage-1 fuel split {split * 100:.4g}% differs from this "
                         f"campaign's fixed {config.split_rich * 100:.4g}% by more than 3%.")
    return found


def validate_window(window, config, requested_point=None):
    if not isinstance(window, dict):
        raise ValueError("Capture and finish a valid flow-measurement window first.")
    if len(window["observed_point"]) != 3:
        raise ValueError("Measured operating point must have three coordinates.")
    # The measured condition may lie off the request, outside the search bounds
    # or away from a fixed thermal input: it is what the rig ran, and the model
    # is fitted there. ``campaign_departures`` says where it does.
    for value in window["observed_point"]:
        finite(value, "Measured coordinate")
    finite(window["power_kw"], "Measured power")
    if (type(window["samples"]) is not int or window["samples"] < 3
            or not config.window_seconds <= finite(window["duration_s"], "Window duration") <= 3600):
        raise ValueError("Measurement window is too short or has fewer than three fresh polling passes.")
    duration = (datetime.fromisoformat(window["end"]) - datetime.fromisoformat(window["start"])).total_seconds()
    if abs(duration - window["duration_s"]) > .001:
        raise ValueError("Measurement timestamps disagree with the recorded duration.")
    delay = finite(window.get("pre_window_delay_s", 0), "Pre-window response delay")
    if not 0 <= delay <= 3600:
        raise ValueError("Pre-window response delay is outside 0 to 3600 seconds.")
    run_id = window.get("response_run_id")
    if run_id is not None and (not isinstance(run_id, str) or not run_id or len(run_id) > 128):
        raise ValueError("Invalid analyser-response run reference.")
    total = finite(window.get("total_observation_s", window["duration_s"] + delay),
                   "Total observation duration")
    if not window["duration_s"] <= total <= 7200 or abs(total - window["duration_s"] - delay) > .001:
        raise ValueError("Total observation duration must equal response delay plus measurement window.")
    point, power = observed_condition(window["mean_flows"])
    split = observed_split(window["mean_flows"])
    if (not np.allclose(point, window["observed_point"], atol=1e-8, rtol=1e-8)
            or abs(power - window["power_kw"]) > 1e-8
            or ("split_rich" in window and abs(split - window["split_rich"]) > 1e-8)):
        raise ValueError("Measured coordinates do not match the saved flow averages.")
    for name, value in zip(config.variable_names, config.observed_vector(window)):
        finite(value, f"Measured {VARIABLE_LABELS[name]}")
    _validate_window_targets(window, config, requested_point)
    assignments = window.get("assignments")
    if not isinstance(assignments, dict):
        raise ValueError("Measurement assignments must be an object.")
    _bounded_json(assignments, "Measurement assignments", max_depth=2, max_items=1000,
                  max_bytes=100_000)
    for key in ("rig_start", "rig_end"):
        if key in window:
            _bounded_json(window[key], key.replace("_", " "), max_depth=8,
                          max_items=5000, max_bytes=200_000)
    for key in ("communication_faults", "missed_passes"):
        if key in window and (type(window[key]) is not int or not 0 < window[key] <= 1_000_000):
            raise ValueError("Invalid count of controller read faults.")
    flow_log_path = window.get("flow_audit_log")
    if flow_log_path is not None and (not isinstance(flow_log_path, str)
                                      or not flow_log_path or len(flow_log_path) > 4000):
        raise ValueError("Invalid continuous flow-log reference.")
    if "mexa" in window:
        validate_mexa_window(window, config)
    if "labview_capture" in window:
        validate_labview_capture(window, config)


def validate_labview_capture(window, config):
    """Keep physical pressure timing separate from the later analyser window."""
    capture = window["labview_capture"]
    fields = {"start", "stop", "no_start", "no_end", "delay_s",
              "pressure_min_seconds", "tdms_source"}
    if not isinstance(capture, dict) or set(capture) != fields:
        raise ValueError("Invalid LabVIEW acquisition timing record.")
    times = {}
    for key in ("start", "stop", "no_start", "no_end"):
        _iso_timestamp(capture[key], f"LabVIEW {key}")
        stamp = datetime.fromisoformat(capture[key])
        if stamp.tzinfo is None:
            raise ValueError("LabVIEW acquisition timestamps must include a timezone.")
        times[key] = stamp.timestamp()
    delay = _stored_number(capture["delay_s"], "LabVIEW analyser delay")
    minimum = _stored_number(capture["pressure_min_seconds"], "Minimum pressure duration")
    start, stop, no_start, no_end = (times[k] for k in ("start", "stop", "no_start", "no_end"))
    first = datetime.fromisoformat(window["start"]).timestamp()
    last = datetime.fromisoformat(window["end"]).timestamp()
    if (not 0 <= delay <= 3600 or not 0 < minimum <= 3600
            or not first - 2 <= start < stop <= last + 1e-6
            or abs(no_start - start - delay) > .001
            or no_end < stop + delay - .001 or no_end > last + .001
            or no_end - no_start < config.window_seconds - .001):
        raise ValueError("LabVIEW, pressure and delayed NO timing are inconsistent.")
    if capture["tdms_source"] is not None:
        profile = validate_tdms_source(capture["tdms_source"], require_folder=False)
        if minimum != profile["min_recording_s"]:
            raise ValueError("Pressure duration differs from the TDMS settings.")
    if window.get("mexa"):
        actual = window["mexa"]
        if epoch(actual["start"]) < no_start - .001 or epoch(actual["end"]) > no_end + .001:
            raise ValueError("NO samples lie outside the delay-compensated averaging interval.")


_STAT_KEYS = frozenset({"count", "mean", "sd", "min", "max"})


def _validate_mexa_summary(item, label, *, max_count, exact_count=None, bounds=None):
    if not isinstance(item, dict) or set(item) != _STAT_KEYS:
        raise ValueError(f"Invalid MEXA {label} statistics.")
    count = item["count"]
    if exact_count is not None:
        if type(count) is not int or count != exact_count:
            raise ValueError(f"MEXA {label} sample count disagrees with the window.")
    elif type(count) is not int or not 1 <= count <= max_count:
        raise ValueError(f"Invalid MEXA {label} sample count.")
    mean = _stored_number(item["mean"], f"MEXA {label} mean")
    minimum = _stored_number(item["min"], f"MEXA {label} minimum")
    maximum = _stored_number(item["max"], f"MEXA {label} maximum")
    sd = item["sd"]
    if sd is not None:
        sd = _stored_number(sd, f"MEXA {label} standard deviation")
    elif exact_count is not None:
        raise ValueError(f"MEXA {label} standard deviation must be a number.")
    in_bounds = bounds is None or (bounds[0] <= minimum and maximum <= bounds[1])
    if (not minimum <= mean <= maximum or not in_bounds
            or (exact_count is None and (count == 1) != (sd is None))
            or (sd is not None and sd < 0)):
        raise ValueError(f"Inconsistent MEXA {label} statistics.")


def _validate_mexa_channel_stats(data):
    channel_statistics = data.get("channel_statistics")
    if channel_statistics is None:
        return
    if not isinstance(channel_statistics, dict) or not set(channel_statistics) <= set(CHANNEL_FIELDS):
        raise ValueError("MEXA channel statistics contain an unknown channel.")
    for key, item in channel_statistics.items():
        _validate_mexa_summary(item, "channel", max_count=data["samples"])
    for channel, mean_key, sd_key, range_key in (
            ("no_ppm", "no_ppm", "no_sd", "no_range"),
            ("o2_percent", "o2_percent", "o2_sd", "o2_range")):
        item = channel_statistics.get(channel)
        if (item is None or item["count"] != data["samples"]
                or item["mean"] != data[mean_key] or item["sd"] != data[sd_key]
                or [item["min"], item["max"]] != data[range_key]):
            raise ValueError("MEXA channel statistics disagree with the captured means.")
    _validate_mexa_summary(
        data.get("cycle_statistics_s"), "cycle", max_count=data["samples"],
        exact_count=data["samples"], bounds=(0, 10))
    for key in ("received_start", "received_end"):
        _iso_timestamp(data[key], f"MEXA {key}")
    for key in ("states_seen", "alarms_seen", "warnings_seen"):
        values = data.get(key)
        if not isinstance(values, list) or len(values) > 100 or any(
                not isinstance(value, str) or len(value) > 300 for value in values):
            raise ValueError(f"Invalid MEXA {key}.")


def validate_mexa_window(window, config):
    data = window["mexa"]
    if (not isinstance(data, dict) or data["protocol"] != PROTOCOL or data["validated"] is not True
            or data["simulated"] is not False or data["basis"] != "dry_uncorrected"):
        raise ValueError("Invalid MEXA measurement provenance")
    uuid.UUID(data["source_id"])
    if (type(data["samples"]) is not int or not 3 <= data["samples"] <= 4000
            or type(data["first_seq"]) is not int or type(data["last_seq"]) is not int
            or data["first_seq"] < 1 or data["last_seq"] - data["first_seq"] + 1 != data["samples"]):
        raise ValueError("MEXA sample count/sequence mismatch")
    start, end = epoch(data["start"]), epoch(data["end"])
    flow_start = datetime.fromisoformat(window["start"]).timestamp()
    flow_end = datetime.fromisoformat(window["end"]).timestamp()
    acquisition = window.get("labview_capture")
    coverage_start = epoch(acquisition["no_start"]) if acquisition else flow_start
    if (abs((end - start) - number(data["duration_s"], "MEXA duration")) > .001
            or end - start < config.window_seconds or not flow_start <= start < end <= flow_end
            or start < coverage_start or start - coverage_start > 5 or flow_end - end > 5):
        raise ValueError("MEXA measurement does not cover the saved flow window")
    corrected_no(data["no_ppm"], data["o2_percent"], config.reference_o2)
    for key, mean_key, ceiling in (("no", "no_ppm", 5000), ("o2", "o2_percent", O2_CORRECTION_AIR_PERCENT)):
        if number(data[key + "_sd"], "MEXA standard deviation") < 0:
            raise ValueError("Negative MEXA standard deviation")
        limits = data[key + "_range"]
        if len(limits) != 2 or not 0 <= number(limits[0], "minimum") <= data[mean_key] <= number(limits[1], "maximum") <= ceiling:
            raise ValueError("Invalid MEXA measurement range")
    if not isinstance(data["log_path"], str) or not data["log_path"]:
        raise ValueError("MEXA audit-log reference is missing")
    _validate_mexa_channel_stats(data)


def validate_mexa_result(window, result):
    mexa = window.get("mexa")
    if mexa:
        if (result.get("source") != "mexa_stream" or result["no_ppm"] != mexa["no_ppm"]
                or result["o2_percent"] != mexa["o2_percent"] or result.get("no_sem") is not None):
            raise ValueError("MEXA result differs from the captured means")
    elif result.get("source", "manual") != "manual":
        raise ValueError("A streamed result must have a saved MEXA window")


class MeasurementWindow:
    """Accumulate fresh flow passes; no gas analyser is polled.

    A pass outside a meter's tolerance is kept and counted in ``deviations``.
    ``tolerances`` maps a role to its ``(relative, absolute)`` pair; a role it
    does not name has the defaults.
    """

    def __init__(self, config, targets, assignments, *, rig_context=None,
                 flow_audit_log=None, tolerances=None):
        self.config = config
        self.targets = dict(targets)
        self.tolerances = {
            role: checked_flow_tolerance(*((tolerances or {}).get(role)
                                           or (FLOW_REL_TOL, FLOW_ABS_TOL)))
            for role in self.targets}
        self.deviations = {}
        self.latest = {}
        self.assignments = dict(assignments)
        self.rig_context = deepcopy(rig_context)
        self.flow_audit_log = None if flow_audit_log is None else str(flow_audit_log)
        self.rows = []
        self.setpoint_rows = []
        self.stamps = []

    def add(self, stamp, flows, setpoints=None):
        if self.stamps and stamp <= self.stamps[-1]:
            raise ValueError("Polling timestamps must advance throughout the measurement.")
        checked = {}
        for role, target in self.targets.items():
            value = finite(flows.get(role), f"Flow for {role}")
            setpoint = finite((setpoints or self.targets).get(role), f"Setpoint for {role}")
            checked[role] = (value - target, setpoint - target)
        latest = {}
        for role, (flow_error, setpoint_error) in checked.items():
            target = self.targets[role]
            band = flow_band(target, self.tolerances[role])
            flow_out = abs(flow_error) > band
            setpoint_out = abs(setpoint_error) > (1e-6 if target == 0 else band)
            if not flow_out and not setpoint_out:
                continue
            item = self.deviations.setdefault(role, {
                "band_slpm": float(band), "passes": 0, "worst_slpm": 0.0,
                "setpoint_passes": 0, "worst_setpoint_slpm": 0.0})
            latest[role] = dict(item, passes=0, setpoint_passes=0, worst_slpm=0.0,
                                worst_setpoint_slpm=0.0)
            for out, error, count_key, worst_key in (
                    (flow_out, flow_error, "passes", "worst_slpm"),
                    (setpoint_out, setpoint_error, "setpoint_passes", "worst_setpoint_slpm")):
                if out:
                    item[count_key] += 1
                    if abs(error) > abs(item[worst_key]):
                        item[worst_key] = float(error)
                    latest[role][count_key], latest[role][worst_key] = 1, float(error)
        self.latest = latest  # what is outside tolerance on this pass alone
        self.stamps.append(stamp)
        self.rows.append(dict(flows))
        self.setpoint_rows.append(dict(self.targets if setpoints is None else setpoints))

    def finish(self, *, end_context=None):
        if len(self.rows) < 3:
            raise ValueError("At least three fresh polling passes are required.")
        duration = (self.stamps[-1] - self.stamps[0]).total_seconds()
        def summaries(rows):
            result = {}
            for key, target in self.targets.items():
                values = np.asarray([row[key] for row in rows], dtype=float)
                result[key] = {
                    "count": len(values), "target_slpm": float(target),
                    "mean_slpm": float(np.mean(values)),
                    "sd_slpm": float(np.std(values, ddof=1)),
                    "min_slpm": float(np.min(values)), "max_slpm": float(np.max(values)),
                }
            return result
        statistics = summaries(self.rows)
        setpoint_statistics = summaries(self.setpoint_rows)
        means = {key: item["mean_slpm"] for key, item in statistics.items()}
        mean_setpoints = {key: item["mean_slpm"] for key, item in setpoint_statistics.items()}
        point, power = observed_condition(means)
        split = observed_split(means)
        window = {"start": self.stamps[0].astimezone(timezone.utc).isoformat(),
                  "end": self.stamps[-1].astimezone(timezone.utc).isoformat(),
                  "duration_s": duration, "samples": len(self.rows), "mean_flows": means,
                  "target_flows": {key: float(value) for key, value in self.targets.items()},
                  "flow_statistics": statistics,
                  "mean_setpoints": mean_setpoints,
                  "setpoint_statistics": setpoint_statistics,
                  "observed_point": point, "power_kw": power, "split_rich": split,
                  "assignments": self.assignments,
                  "tracking_tolerances": {
                      role: {"relative": pair[0], "absolute_slpm": pair[1]}
                      for role, pair in self.tolerances.items()}}
        if self.deviations:
            window["flow_deviations"] = deepcopy(self.deviations)
        if self.rig_context is not None:
            window["rig_start"] = deepcopy(self.rig_context)
        if end_context is not None:
            window["rig_end"] = deepcopy(end_context)
        if self.flow_audit_log is not None:
            window["flow_audit_log"] = self.flow_audit_log
        validate_window(window, self.config)
        return window
