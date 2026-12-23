"""Guarded Qt orchestration for a two-condition NO response test."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
# Wall-clock seconds are compared with acquisition timestamps for timeouts.
import time

from PySide6.QtCore import QObject, QTimer, Signal

from ..domain.analyser_response import (
    AnalyserResponseDetector, RESPONSE_SETTINGS, ResponseCriteria, checked_response_setting)
from ..domain.bayesian import finite
from ..domain.roles import RAMP_KEYS, ROLE_LABELS
from mexa_bridge.records import epoch


FLOW_STABLE_HOLD_S = 3.0
# How long a commanded line's measured flow may stay outside A to B at a time.
FLOW_OVERSHOOT_S = 30.0
BASELINE_TIMEOUT_S = 120.0


class AnalyserResponseController(QObject):
    """Measure one A-to-B system response using validated live NO samples.

    The only automatic actuation is the explicitly confirmed transition to
    condition B. Every command uses :meth:`FlowSession.set_role_setpoint`, so
    controller ceilings, zero locks and configured ramp policies remain in
    force. Cancelling never sends a recovery condition.
    """

    changed = Signal()
    message = Signal(str)
    progress = Signal(str)

    def __init__(self, session, owner, parent=None, *, wall_clock=time.time, preferences=None):
        super().__init__(parent)
        self.session = session
        self.owner = owner
        self._wall_clock = wall_clock
        # A QSettings to keep the operator's settling limits in, or None.
        self._preferences = preferences
        self.criteria = self._remembered_criteria()
        self.detector = None
        self.phase = "idle"
        self.flow_reached_at = None
        self._flow_hold_started = None
        self._overshoot_started = {}  # role -> when its flow left the A-to-B range
        self._command_pc_at = None
        self._condition_a = None
        self._condition_b = None
        self._log_path = ""
        self._started_at = None
        self.last_message = "Store live conditions A and B to measure the NO response."

        session.samples_updated.connect(self._flow_sample)
        session.mexa.sample_received.connect(self._mexa_sample)
        session.mexa.interrupted.connect(
            lambda reason: self._interrupt(f"MEXA interrupted: {reason}"))
        for signal in (session.assignments_changed, session.mode_changed,
                       session.connection_changed, session.monitoring_changed,
                       session.communication_fault, session.sequence_state_changed,
                       session.max_flow_changed, session.unit_ramp_changed,
                       session.zero_started):
            signal.connect(self._configuration_changed)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)

    @property
    def experiment(self):
        return self.owner.experiment

    @property
    def active(self):
        return self.phase in ("baseline", "response")

    def _say(self, text):
        self.last_message = str(text)
        self.message.emit(self.last_message)

    # -- the settling limits the operator may change ---------------------
    def _remembered_criteria(self):
        """The default criteria with the operator's own limits; a bad entry is dropped."""
        found = {}
        if self._preferences is not None:
            for name in RESPONSE_SETTINGS:
                try:
                    found[name] = checked_response_setting(
                        name, self._preferences.value(f"response_test/{name}"))
                except (ValueError, TypeError):
                    pass
        return replace(ResponseCriteria(), **found)

    def _require_settings_unlocked(self):
        if self.active:
            raise ValueError("Finish or cancel the response test before changing its limits.")

    def set_setting(self, name, value):
        """Change one settling limit for the next test.

        One test is judged on one set, so none changes while a test runs.
        """
        value = checked_response_setting(name, value)
        if value == getattr(self.criteria, name):
            return
        self._require_settings_unlocked()
        self.criteria = replace(self.criteria, **{name: value})
        if self._preferences is not None:
            self._preferences.setValue(f"response_test/{name}", value)
        self.owner.changed.emit()

    def reset_settings(self):
        """Put every settling limit back on its default."""
        self._require_settings_unlocked()
        self.criteria = ResponseCriteria()
        if self._preferences is not None:
            self._preferences.remove("response_test")
        self.owner.changed.emit()

    def condition(self, label):
        if self.experiment is None:
            return None
        return self.experiment.response_condition(label)

    def _require_available(self):
        if self.experiment is None:
            raise ValueError("Create or open a Bayesian experiment first.")
        if self.active:
            raise ValueError("Cancel the active response measurement first.")
        if self.owner.worker or self.owner.capture or self.owner.settle_wait:
            raise ValueError("Finish the optimiser calculation or measurement first.")
        if not self.session.controllers_connected or not self.session.is_monitoring:
            raise ValueError("Connect and monitor the flow controllers first.")
        if not self.session.estop_armed:
            raise ValueError("The flow safety controls are not armed.")
        if self.session.sequence_state != "idle" or self.session._ramps.active:
            raise ValueError("Finish sequences and ramps first.")
        if self.session.ignition_state != "IDLE":
            raise ValueError("Finish or abort the ignition sequence first.")

    def _require_fresh_flow(self):
        stamp = getattr(self.session, "_latest_timestamp", None)
        freshness = max(5.0, 3 * self.session.poll_interval_s)
        if stamp is None or not -1 <= (datetime.now() - stamp).total_seconds() <= freshness:
            raise ValueError("Fresh flow telemetry is required.")
        return stamp

    def _live_snapshot(self):
        self._require_available()
        self._require_fresh_flow()
        samples = self.session.latest_samples()
        targets = self.session.commanded_setpoints()
        measured, assignments, cleaned_targets = {}, {}, {}
        for meta in self.session.track_metas():
            if meta.key not in ROLE_LABELS:
                continue
            sample = samples.get(meta.unit, {})
            flow = finite(sample.get("flow"), f"Fresh flow for unit {meta.unit}")
            setpoint = finite(sample.get("sp"), f"Fresh setpoint for unit {meta.unit}")
            target = finite(targets.get(meta.key, setpoint), f"Setpoint for {meta.key}")
            tolerance = self.owner.flow_band(meta.key, target)
            if abs(flow - target) > tolerance or abs(setpoint - target) > tolerance:
                raise ValueError(
                    f"{ROLE_LABELS[meta.key]} (unit {meta.unit}) is not settled: it reads "
                    f"{flow:g} SLPM with setpoint {setpoint:g}, and {target:g} SLPM was "
                    "commanded. Wait for the flow to reach its setpoint, then store again.")
            cleaned_targets[meta.key] = target
            measured[meta.key] = flow
            assignments[meta.key] = meta.unit
        if not cleaned_targets:
            raise ValueError("Assign at least one supported burner role first.")
        request = self.session.autocalc_request
        return {
            "target_flows": cleaned_targets,
            "measured_flows": measured,
            "assignments": assignments,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            **({"request": asdict(request)} if request is not None else {}),
        }

    def store_condition(self, label):
        snapshot = self._live_snapshot()
        self.experiment.set_response_condition(label, snapshot)
        self._say(
            f"Condition {str(label).upper()} stored from settled live flows. "
            "Any earlier selected response calibration was cleared.")
        self.changed.emit()
        self.owner.changed.emit()
        return snapshot

    def _frozen_conditions(self):
        first, second = self.condition("A"), self.condition("B")
        if first is None or second is None:
            raise ValueError("Store both live conditions A and B first.")
        if (first["assignments"] != second["assignments"]
                or set(first["target_flows"]) != set(second["target_flows"])):
            raise ValueError("Conditions A and B use different controller assignments.")
        changed = [role for role in first["target_flows"]
                   if abs(first["target_flows"][role] - second["target_flows"][role]) > 1e-9]
        if not changed:
            raise ValueError("Conditions A and B are identical; an NO response cannot be measured.")
        return first, second, changed

    def transition_text(self):
        first, second, changed = self._frozen_conditions()
        lines = []
        for role in changed:
            unit = self.session.unit_for_role(role)
            if unit != first["assignments"][role]:
                raise ValueError("Current controller assignments differ from the stored conditions.")
            start, target = first["target_flows"][role], second["target_flows"][role]
            maximum = self.session.max_flow_for(unit)
            if maximum is not None and target > maximum:
                raise ValueError(
                    f"{ROLE_LABELS[role]} condition B exceeds the current MAX FLOW of {maximum:g} SLPM.")
            seconds = self.session.ramp_seconds_for(unit, role, target - start)
            if seconds > 0:
                policy = f"ramped over approximately {seconds:g} s"
            elif role in RAMP_KEYS:
                policy = "DIRECT STEP because RAMPING OFF is declared"
            else:
                policy = "direct step"
            lines.append(
                f"{ROLE_LABELS[role]} / unit {unit}: {start:g} → {target:g} SLPM ({policy})")
        return "\n".join(lines)

    def _mismatch(self, snapshot):
        """The first controller that is not at ``snapshot``, in words, or ''."""
        samples = self.session.latest_samples()
        for role, target in snapshot["target_flows"].items():
            name = ROLE_LABELS.get(role, role)
            unit = self.session.unit_for_role(role)
            if unit != snapshot["assignments"].get(role):
                return f"{name} is no longer assigned to unit {snapshot['assignments'].get(role)}"
            sample = samples.get(unit, {})
            try:
                flow = finite(sample.get("flow"), "flow")
                setpoint = finite(sample.get("sp"), "setpoint")
            except ValueError:
                return f"{name} (unit {unit}) has no live flow reading"
            tolerance = self.owner.flow_band(role, target)
            if abs(flow - target) > tolerance or abs(setpoint - target) > tolerance:
                return (f"{name} (unit {unit}) reads {flow:g} SLPM with setpoint {setpoint:g}, "
                        f"but the stored value is {target:g} SLPM")
        return ""

    def _matches(self, snapshot):
        return not self._mismatch(snapshot)

    def _not_at_a(self, first, second):
        """Why the rig is not at stored condition A, and what to do about it."""
        flows = ", ".join(f"{ROLE_LABELS.get(role, role)} {value:g}"
                          for role, value in first["target_flows"].items())
        where = ("The rig is at condition B." if self._matches(second)
                 else f"The rig is not at stored condition A: {self._mismatch(first)}.")
        return (f"{where} The test starts from A and commands B itself, so set the flows back "
                f"to condition A ({flows} SLPM), wait for them to settle, then press Start again.")

    def check_ready(self):
        """Raise ``ValueError`` saying what stops a start now; command nothing."""
        self._require_available()
        first, second, _changed = self._frozen_conditions()
        self.transition_text()  # recheck assignments, limits and ramp policy
        self._require_fresh_flow()
        if not self._matches(first):
            raise ValueError(self._not_at_a(first, second))
        try:
            sample = self.session.mexa.checked_sample()
        except ValueError as exc:
            detail = str(exc).rstrip(".")
            raise ValueError(f"The NO analyser reading cannot be used. {detail}.") from None
        return first, second, sample

    def _outside_commanded_transition(self, timestamp):
        """The first controller outside the frozen A-to-B envelope, in words, or ''.

        A controller overshoots for a moment when its setpoint steps, so the
        measured flow of a line that B changes may leave the envelope for up to
        ``FLOW_OVERSHOOT_S`` at a time. Its setpoint, and both readings of a
        line that B leaves alone, may not.
        """
        samples = self.session.latest_samples()
        for role, start in self._condition_a["target_flows"].items():
            target = self._condition_b["target_flows"][role]
            name = ROLE_LABELS.get(role, role)
            unit = self.session.unit_for_role(role)
            sample = samples.get(unit, {})
            try:
                flow = finite(sample.get("flow"), "flow")
                setpoint = finite(sample.get("sp"), "setpoint")
            except ValueError:
                return f"{name} (unit {unit}) has no live flow reading"
            tolerance = self.owner.flow_band(role, max(abs(start), abs(target)))
            lower, upper = min(start, target) - tolerance, max(start, target) + tolerance
            flow_inside = lower <= flow <= upper
            if flow_inside:
                self._overshoot_started.pop(role, None)
            if flow_inside and lower <= setpoint <= upper:
                continue
            said = (f"{name} (unit {unit}) read {flow:g} SLPM with setpoint {setpoint:g}; "
                    f"between A and B it may be {lower:g} to {upper:g} SLPM")
            if not lower <= setpoint <= upper or abs(start - target) <= 1e-9:
                return said
            since = self._overshoot_started.setdefault(role, timestamp)
            if timestamp - since > FLOW_OVERSHOOT_S:
                return f"{said}, and it has been outside for over {FLOW_OVERSHOOT_S:g} s"
        return ""

    def start(self, *, confirmed=False):
        self._require_available()
        if not confirmed:
            raise ValueError("Confirm the displayed A-to-B transition before starting.")
        first, second, sample = self.check_ready()
        self.detector = AnalyserResponseDetector(self.criteria)
        self.phase = "baseline"
        self.flow_reached_at = None
        self._flow_hold_started = None
        self._overshoot_started = {}
        self._command_pc_at = None
        self._condition_a, self._condition_b = first, second
        self._log_path = sample.log_path
        self._started_at = self._wall_clock()
        self._timer.start()
        self._say(
            "Collecting a stable 15 s NO baseline at condition A. Condition B will be "
            "commanded automatically when the baseline passes its drift check.")
        self.changed.emit()
        self.owner.changed.emit()
        return True

    def _command_b(self, latest_sample):
        moved = self._mismatch(self._condition_a)
        if moved:
            raise ValueError(f"Condition A moved before the step ({moved}).")
        self.transition_text()
        # Use the last packet time for response timestamps; use local elapsed
        # time for the watchdog so clock offsets cannot cause false timeouts.
        command_at = epoch(latest_sample.packet["acquired_at"])
        self.detector.begin_step(command_at)
        self._command_pc_at = datetime.now().timestamp()
        self._started_at = self._wall_clock()
        changed = [role for role in self._condition_b["target_flows"]
                   if abs(self._condition_a["target_flows"][role]
                          - self._condition_b["target_flows"][role]) > 1e-9]
        for role in changed:
            if not self.session.set_role_setpoint(
                    role, self._condition_b["target_flows"][role]):
                raise ValueError(
                    f"The session refused {ROLE_LABELS[role]}; the transition may be partial. "
                    "Use the established operator recovery procedure.")
        self.phase = "response"
        self._say(
            "Condition B commanded through the normal setpoint/ramp path. Waiting for "
            "a sustained NO change, settled B flows and a stable final plateau.")
        self.changed.emit()

    def _mexa_sample(self, sample):
        if not self.active:
            return
        try:
            problem = sample.problem(experimental=True)
            if problem:
                raise ValueError(problem)
            if not sample.log_path or sample.log_path != self._log_path:
                raise ValueError("The MEXA receiver log or acquisition changed.")
            packet = sample.packet
            acquired_ts = sample.acquired_epoch()
            result = self.detector.add_sample(
                acquired_ts, packet["no_ppm"],
                packet["source_id"], packet["seq"],
                allow_stable=self.flow_reached_at is not None)
            if self.phase == "baseline":
                metrics = self.detector.baseline_metrics
                if self.detector.baseline_ready:
                    self._command_b(sample)
                elif metrics:
                    self.progress.emit(
                        f"Baseline at A: NO {metrics.mean_ppm:.1f} ppm. "
                        f"Waiting: {self.detector.waiting_for}.")
            elif result is not None:
                self._finish(result)
            else:
                elapsed = acquired_ts - self.detector.command_at
                state = "NO change detected" if self.detector.change_detected else "no NO change yet"
                flow = "B flows settled" if self.flow_reached_at is not None else "B flows not settled yet"
                self.progress.emit(
                    f"Response: {elapsed:.0f} s since B was commanded; {state}; {flow}. "
                    f"Waiting: {self.detector.waiting_for}.")
        except (ValueError, RuntimeError, OSError) as exc:
            self.cancel(f"Response measurement discarded: {exc}")

    def _flow_sample(self, _generation):
        if not self.active:
            return
        try:
            if self.phase == "baseline":
                moved = self._mismatch(self._condition_a)
                if moved:
                    raise ValueError(
                        f"Condition A did not remain settled during the baseline ({moved}).")
                return
            stamp = getattr(self.session, "_latest_timestamp", None)
            if stamp is None:
                raise ValueError("Fresh flow telemetry was lost.")
            timestamp = stamp.timestamp()
            outside = self._outside_commanded_transition(timestamp)
            if outside:
                raise ValueError(
                    f"A flow or setpoint left the confirmed A-to-B transition envelope: {outside}.")
            if self._matches(self._condition_b):
                if self._flow_hold_started is None:
                    self._flow_hold_started = timestamp
                elif (self.flow_reached_at is None
                      and timestamp - self._flow_hold_started >= FLOW_STABLE_HOLD_S):
                    self.flow_reached_at = self._flow_hold_started
                    self.progress.emit("Condition B flows have remained settled for 3 s.")
            else:
                if self.flow_reached_at is not None:
                    raise ValueError(
                        "Condition B flows moved after reaching the target: "
                        f"{self._mismatch(self._condition_b)}.")
                self._flow_hold_started = None
        except ValueError as exc:
            self.cancel(f"Response measurement discarded: {exc}")

    def _finish(self, result):
        if self.flow_reached_at is None:
            raise ValueError("The NO plateau completed before condition B flow stability was confirmed.")
        # flow_reached_at and _command_pc_at share this PC's clock, while
        # command_at and stable_window_end are on the analyser PC's.  Using the
        # local elapsed settle time removes any offset between the two clocks
        # in either direction, and clamping at stable_window_end handles a ramp
        # whose final settle coincides with plateau completion.
        elapsed_to_flow = (
            max(0.0, self.flow_reached_at - self._command_pc_at)
            if self._command_pc_at is not None
            else max(0.0, self.flow_reached_at - result.command_at)
        )
        flow_reached_at = min(result.command_at + elapsed_to_flow, result.stable_window_end)
        result = result.with_flow_reached_at(flow_reached_at)
        raw = []
        for sample in result.raw_accepted_samples:
            elapsed = sample.timestamp_s - result.command_at
            raw.append({
                "timestamp": sample.timestamp_s,
                "elapsed_s": elapsed,
                "no_ppm": sample.no_ppm,
                "seq": sample.sequence,
                "phase": "baseline" if elapsed <= 0 else "response",
                "flow_stable": bool(result.flow_reached_at is not None
                                    and sample.timestamp_s >= result.flow_reached_at),
            })
        record = {
            "successful": True,
            "source_id": result.source_id,
            "source": "validated live MEXA NO stream",
            "provenance": self._log_path,
            "algorithm_version": "response-detector-2",
            "recommended_delay_s": result.recommended_delay_s,
            "command_to_change_s": result.command_to_change_s,
            "command_to_stable_s": result.command_to_stable_s,
            "flow_to_stable_s": result.flow_to_stable_s,
            "t10_s": result.t10_s, "t50_s": result.t50_s,
            "t90_s": result.t90_s, "rise_10_90_s": result.rise_10_90_s,
            "baseline_no_ppm": result.baseline.mean_ppm,
            "final_no_ppm": result.final.mean_ppm,
            "baseline_sd_ppm": result.baseline.sd_ppm,
            "final_sd_ppm": result.final.sd_ppm,
            "final_fluctuation_ppm": result.final.fluctuation_ppm,
            "final_window_s": result.final.span_s,
            "signed_amplitude_ppm": result.signed_amplitude_ppm,
            "sample_resolution_s": result.sample_resolution_s,
            "criteria": asdict(result.criteria),
            "caveat": " ".join(result.caveats),
            "raw_samples": raw,
        }
        stored = self.experiment.record_response_run(record)
        self.phase = "complete"
        self._timer.stop()
        self._say(
            f"Response measured: change after {result.command_to_change_s:.1f} s; "
            f"stable after {result.command_to_stable_s:.1f} s from command and "
            f"{result.flow_to_stable_s:.1f} s after B flows settled. Future live "
            f"windows will wait {result.recommended_delay_s:g} s, then average for "
            f"{self.experiment.config.window_seconds:g} s (total logged observation "
            f"{self.experiment.total_live_logging_seconds:g} s).")
        self.changed.emit()
        self.owner.changed.emit()
        return stored

    def _tick(self):
        if not self.active:
            self._timer.stop()
            return
        try:
            self.session.mexa.checked_sample()
            self._require_fresh_flow()
            if (self.phase == "baseline"
                    and self._wall_clock() - self._started_at > BASELINE_TIMEOUT_S):
                raise TimeoutError(
                    "A stable NO baseline was not found within 120 seconds "
                    f"({self.detector.waiting_for}).")
            if self.phase == "response":
                waiting = self.detector.waiting_for
                try:
                    self.detector.check_timeout(
                        self.detector.command_at + self._wall_clock() - self._started_at)
                except TimeoutError:
                    raise TimeoutError(
                        f"No stable NO plateau was accepted within "
                        f"{self.detector.criteria.timeout_s:g} seconds of commanding B "
                        f"({waiting}).") from None
        except (ValueError, TimeoutError) as exc:
            self.cancel(f"Response measurement discarded: {exc}")

    def _configuration_changed(self, *_args):
        if self.active:
            self.cancel("Response measurement discarded because the rig configuration or run state changed.")

    def _interrupt(self, reason):
        if self.active:
            self.cancel(f"Response measurement discarded: {reason}")

    def cancel(self, reason="Response measurement cancelled. No recovery setpoints were sent."):
        if self.detector and self.detector.state not in ("completed", "failed", "cancelled"):
            self.detector.cancel(reason)
        self.phase = "idle"
        self.detector = None
        self.flow_reached_at = None
        self._flow_hold_started = None
        self._overshoot_started = {}
        self._command_pc_at = None
        self._condition_a = self._condition_b = None
        self._log_path = ""
        self._started_at = None
        self._timer.stop()
        self._say(reason)
        self.changed.emit()
        self.owner.changed.emit()

    def shutdown(self):
        self._timer.stop()
        if self.active:
            self.cancel("Response measurement stopped during application shutdown.")
        return True
