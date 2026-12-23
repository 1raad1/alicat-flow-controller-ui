"""Operator-approved Bayesian experiments with live or manual NO/O2 measurements."""

from collections import deque
from pathlib import Path
from copy import deepcopy
from datetime import datetime
import math
import time

import numpy as np

from PySide6.QtCore import Qt, QPoint, QPointF, QThread, QTimer, Signal, QRectF, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from ..core.campaign_export import new_campaign_path
from ..core.combustion_prefs import SCOPE_STAGE1
from ..core.optimisation import (FLOW_ABS_TOL, FLOW_ABS_TOL_RANGE, FLOW_REL_TOL,
                                 FLOW_REL_TOL_RANGE, MAX_TRIALS, campaign_departures,
                                 validate_plan)
from ..core.session import DEFAULT_LOG_DIR
from ..domain.analyser_response import RESPONSE_SETTING_RANGES
from ..domain.bayesian import (FIXED_POWER_TOLERANCE, FIXED_POWER_TOLERANCE_RANGE,
                               OPTIONAL_VARIABLES, SearchConfig, corrected_no, finite)
from ..domain.convergence import (DEFAULT_CONSECUTIVE, DEFAULT_MIN_IMPROVEMENT_PPM,
                                  MIN_TESTS_PER_VARIABLE)
from ..domain.gas_properties import O2_CORRECTION_AIR_PERCENT
from ..domain.roles import ROLE_LABELS, ROLES, STAGES
from . import qt_motion as motion
from . import qt_theme as theme
from .qt_widgets import divider, label, mono, paint_glass, set_text_color, set_variant, ui_font


SUFFIX = ".fcbo.json"
PRESSURE_LABELS = {"rms_pa": "RMS",
                   "dominant_amplitude_pa": "Dominant spectral amplitude"}
PRESSURE_UNITS = {"rms_pa": "Pa", "dominant_amplitude_pa": "Pa RMS"}
# Pressure response shown beside each test in History; the maps choose their own.
HISTORY_PRESSURE_METRIC = "rms_pa"
#: Widest the lane of tests and the bar under it are drawn, in logical pixels.
#: A line of text much longer than this is hard to follow across a wide window.
LANE_WIDTH = 780
#: Width the model's views start at, beside the lane.
MODEL_WIDTH = 440
#: How far back the live NO trace beside the lane reaches, in seconds.
LIVE_TRACE_SECONDS = 300
#: Longest step between two live readings drawn as one line, in seconds. A
#: longer one is a break in the link, and the trace is broken there too.
LIVE_TRACE_GAP_SECONDS = 5
#: Room every chart keeps for its left axis and for its bottom one, numbers and
#: label together, in logical pixels.
PLOT_AXIS_WIDTH = 58
PLOT_AXIS_HEIGHT = 44
#: Points along the axis of the model view's slice.
SLICE_POINTS = 61
#: Half-width of the band drawn round the model's mean, in standard deviations.
BAND_SIGMAS = 2
MAP_VARIABLES = {"h2_fraction": ("H2 in fuel", "%", 100),
                 "phi_stage1": ("Stage-1 phi", "", 1),
                 "phi_overall": ("Overall phi", "", 1),
                 "bulk_velocity": ("Stage-1 inlet bulk velocity", "m/s", 1),
                 "power_kw": ("Thermal input", "kW", 1),
                 "split_rich": ("Stage-1 fuel split", "%", 100)}
# Workers outlive a pane that is destroyed during an appearance refresh. Qt
# disconnects its slots; keeping application ownership prevents a running
# QThread being destroyed with the pane.
_MAP_WORKERS = set()
_SLICE_WORKERS = set()
_TDMS_INSPECTORS = set()


def _dual_transducers(value):
    """Return canonical transducers without confusing legacy pressure objects."""
    items = value.get("transducers") if isinstance(value, dict) else None
    return items if isinstance(items, list) and len(items) == 2 else None


def _transducer_metric(item, key):
    metrics = item.get("metrics") if isinstance(item, dict) else None
    return metrics.get(key) if isinstance(metrics, dict) else None


def inspect_tdms(path):
    """Lazy reader import keeps optional file dependencies out of UI startup."""
    from ..domain.tdms_capture import inspect_tdms as inspect
    return inspect(path)


class _ApplicationWorker(QThread):
    """Keep background work alive until it finishes, even if its pane closes."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self):
        super().__init__(QApplication.instance())
        self._registry.add(self)
        self.finished.connect(self._release)
        QApplication.instance().aboutToQuit.connect(self._shutdown)

    def run(self):
        try:
            result = self._compute()
            if not self.isInterruptionRequested():
                self.succeeded.emit(result)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))

    def _release(self):
        self._registry.discard(self)
        self.deleteLater()

    def _shutdown(self):
        self.requestInterruption()
        self.wait()


class TdmsInspectionWorker(_ApplicationWorker):
    _registry = _TDMS_INSPECTORS

    def __init__(self, path):
        path = str(path)
        super().__init__()
        self.path = path

    def _compute(self):
        return inspect_tdms(self.path)


def _dialog_scroll(viewport_name):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.viewport().setObjectName(viewport_name)
    scroll.viewport().setStyleSheet(f"#{viewport_name} {{ background-color: {theme.BG}; }}")
    content = QWidget()
    layout = QVBoxLayout(content)
    scroll.setWidget(content)
    return scroll, layout


def _plain_note(text, *, selectable=False):
    widget = note(text)
    widget.setObjectName("")
    if selectable:
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return widget


class TdmsSourceDialog(QDialog):
    """Configure an existing LabVIEW waveform source without changing LabVIEW."""

    TRANSDUCER_IDS = ("pressure_1", "pressure_2")
    DEFAULT_LABELS = ("Pressure transducer 1", "Pressure transducer 2")

    def __init__(self, source=None, parent=None, *, dual=None):
        super().__init__(parent)
        motion.fade_in(self)
        self.setWindowTitle("TDMS pressure source")
        self.resize(theme.scale(920), theme.scale(760))
        self.source = None
        self.worker = None
        self._sample_path = None
        self._source = dict(source or {})
        self.dual = ("transducers" in self._source if dual is None and self._source else
                     True if dual is None else bool(dual))
        outer = QVBoxLayout(self)
        outer.addWidget(note(
            "Use the TDMS files LabVIEW already records. After each test the app checks that a new "
            "recording covers the local log/stop interval. The recordings are read, and the pressure "
            "responses calculated, when you press Read pressure recordings on the Maps tab."))
        scroll, body = _dialog_scroll("TdmsSourceViewport")
        outer.addWidget(scroll)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.entries = {}
        folder_row = QWidget()
        row = QHBoxLayout(folder_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.entries["folder"] = QLineEdit(str(self._source.get("folder", "")))
        self.entries["folder"].setAccessibleName("TDMS recording folder")
        row.addWidget(self.entries["folder"], 1)
        self.folder_button = QPushButton("Browse…")
        self.folder_button.clicked.connect(self._choose_folder)
        row.addWidget(self.folder_button)
        form.addRow("Recording folder", folder_row)
        self.inspect_button = QPushButton("Inspect sample TDMS…")
        self.inspect_button.clicked.connect(self._choose_sample)
        form.addRow(self.inspect_button)
        body.addLayout(form)

        transducers = self._source.get("transducers") or []
        if not self.dual:
            transducers = [self._source]
        self.sensor_entries = {}
        self.channel_pickers = {}
        self.metadata_by_id = {}
        self.pressure_units_by_id = {}
        sensor_grid = QGridLayout()
        sensor_grid.addWidget(QLabel("Setting"), 0, 0)
        for column, sensor_id in enumerate(self.TRANSDUCER_IDS[:2 if self.dual else 1], 1):
            saved = dict(transducers[column - 1]) if column <= len(transducers) else {}
            label_default = self.DEFAULT_LABELS[column - 1]
            fields = {}
            label_entry = QLineEdit(str(saved.get("label", label_default)))
            label_entry.setMaxLength(64)
            label_entry.setAccessibleName(f"{sensor_id} display label")
            fields["label"] = label_entry
            sensor_grid.addWidget(label_entry, 0, column)

            picker = QComboBox()
            picker.setAccessibleName(f"{sensor_id} TDMS waveform channel")
            picker.setPlaceholderText("Inspect a file to list waveform channels")
            picker.currentIndexChanged.connect(
                lambda _index, identity=sensor_id: self._channel_selected(identity))
            self.channel_pickers[sensor_id] = picker
            if column == 1:
                sensor_grid.addWidget(QLabel("Waveform in sample file"), 1, 0)
            sensor_grid.addWidget(picker, 1, column)

            metadata = _plain_note("Select a time-domain waveform. FFT/spectrum channels are excluded.")
            self.metadata_by_id[sensor_id] = metadata
            if column == 1:
                sensor_grid.addWidget(QLabel("Sample metadata"), 2, 0)
            sensor_grid.addWidget(metadata, 2, column)

            units = QComboBox()
            units.setAccessibleName(f"{sensor_id} known units of stored pressure values")
            units.addItem("Custom / enter calibration scale", "custom")
            units.addItem("Values already in Pa", "pa")
            units.addItem("Values already in kPa", "kpa")
            units.setToolTip("Choose documented stored units; TDMS metadata does not infer calibration.")
            units.currentIndexChanged.connect(
                lambda _index, identity=sensor_id: self._pressure_units_changed(identity))
            self.pressure_units_by_id[sensor_id] = units

            for row_number, (key, title, default, placeholder) in enumerate((
                ("group", "TDMS group", "", "Choose or enter the group"),
                ("channel", "TDMS channel", "", "Choose or enter the channel"),
                ("units", "Known pressure units", None, ""),
                ("scale_pa_per_unit", "Pressure scale (Pa per stored unit)", "", "Required calibration scale"),
                ("offset_pa", "Pressure offset (Pa)", 0, "0"),
                ("calibration_id", "Calibration identifier", "", "Required calibration reference"),
                ("clip_min", "Lower clipping limit (stored units)", None, "Optional"),
                ("clip_max", "Upper clipping limit (stored units)", None, "Optional"),
            ), 3):
                if column == 1:
                    sensor_grid.addWidget(QLabel(title), row_number, 0)
                if key == "units":
                    sensor_grid.addWidget(units, row_number, column)
                    continue
                value = saved.get(key, default)
                entry = QLineEdit("" if value is None else str(value))
                entry.setPlaceholderText(placeholder)
                entry.setAccessibleName(f"{sensor_id} {title}")
                fields[key] = entry
                sensor_grid.addWidget(entry, row_number, column)
            self.sensor_entries[sensor_id] = fields
        body.addLayout(sensor_grid)

        shared_form = QFormLayout()
        for key, label, default, placeholder in (
            ("sample_rate_hz", "Fallback sample rate (Hz)", None, "Optional; TDMS timing takes precedence"),
            ("min_recording_s", "Minimum pressure recording (s)", 1.0, "Independent of the NO averaging window"),
            ("band_low_hz", "Spectrum lower frequency (Hz)", 0, "0"),
            ("band_high_hz", "Spectrum upper frequency (Hz)", None, "Blank = Nyquist"),
            ("segment_samples", "Spectral segment (samples)", 4096, "4096"),
            ("overlap_samples", "Spectral overlap (samples)", 2048, "2048"),
        ):
            value = self._source.get(key, default)
            entry = QLineEdit("" if value is None else str(value))
            entry.setPlaceholderText(placeholder)
            entry.setAccessibleName(label)
            self.entries[key] = entry
            shared_form.addRow(label, entry)
        body.addLayout(shared_form)

        # Compatibility aliases for the established one-channel tests and callers.
        primary = self.TRANSDUCER_IDS[0]
        self.entries.update(self.sensor_entries[primary])
        self.channel_picker = self.channel_pickers[primary]
        self.metadata = self.metadata_by_id[primary]
        self.pressure_units = self.pressure_units_by_id[primary]
        body.addWidget(note(
            "Pressure = stored value × scale + offset. A group called 'converted' does not "
            "establish its units. Enter scale 1 only when you know its values already represent Pa."))
        self.use_trigger_time = QCheckBox(
            "If TDMS has no start timestamp, use trigger time\n"
            "I confirm LabVIEW writes one new file per trigger")
        self.use_trigger_time.setChecked(bool(self._source.get("use_trigger_time", False)))
        body.addWidget(self.use_trigger_time)
        self.error = note("")
        outer.addWidget(self.error)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)

    def _pressure_units_changed(self, sensor_id="pressure_1"):
        units = self.pressure_units_by_id[sensor_id].currentData()
        entry = self.sensor_entries[sensor_id]["scale_pa_per_unit"]
        entry.setReadOnly(units != "custom")
        if units in ("pa", "kpa"):
            entry.setText("1" if units == "pa" else "1000")

    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose LabVIEW TDMS recording folder", self.entries["folder"].text() or str(DEFAULT_LOG_DIR))
        if folder:
            self.entries["folder"].setText(folder)

    def _choose_sample(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Inspect a sample TDMS recording", self.entries["folder"].text() or str(DEFAULT_LOG_DIR),
            "TDMS (*.tdms)")
        if path:
            self.inspect_sample(path)

    def inspect_sample(self, path):
        if self.worker is not None:
            return
        self._sample_path = str(path)
        self.inspect_button.setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.metadata.setText("Reading TDMS channel metadata in the background…")
        self.error.setText("")
        self.worker = TdmsInspectionWorker(path)
        self.worker.succeeded.connect(self._inspected)
        self.worker.failed.connect(self.error.setText)
        self.worker.finished.connect(self._inspection_finished)
        self.worker.start()

    def _inspected(self, channels):
        candidates = [channel for channel in channels if not channel.get("is_spectrum")]
        used = set()
        for sensor_id, picker in self.channel_pickers.items():
            picker.blockSignals(True)
            picker.clear()
            for channel in candidates:
                picker.addItem(f"{channel['group']} / {channel['channel']}", channel)
            fields = self.sensor_entries[sensor_id]
            selected = next((index for index, channel in enumerate(candidates)
                             if channel["group"] == fields["group"].text()
                             and channel["channel"] == fields["channel"].text()), -1)
            if selected < 0:
                ranked = sorted(range(len(candidates)), key=lambda index: (
                    2 * ("converted" in candidates[index]["group"].casefold())
                    + (candidates[index]["channel"].casefold() == "pd_cc_3_1")), reverse=True)
                selected = next((index for index in ranked if index not in used), -1)
            if selected >= 0:
                used.add(selected)
            picker.setCurrentIndex(selected)
            picker.blockSignals(False)
        if candidates:
            if not self.entries["folder"].text().strip():
                self.entries["folder"].setText(str(Path(self._sample_path).resolve().parent))
            for sensor_id in self.channel_pickers:
                self._channel_selected(sensor_id)
        else:
            for metadata in self.metadata_by_id.values():
                metadata.setText("No time-domain waveform channels found. Spectrum channels cannot be selected.")

    def _channel_selected(self, sensor_id="pressure_1"):
        channel = self.channel_pickers[sensor_id].currentData()
        if not channel:
            return
        fields = self.sensor_entries[sensor_id]
        fields["group"].setText(channel["group"])
        fields["channel"].setText(channel["channel"])
        rate = channel.get("sample_rate_hz")
        rate_text = f"{rate:g} Hz" if rate else "no sample-rate metadata"
        self.metadata_by_id[sensor_id].setText(
            f"{channel.get('samples', 0):,} samples · {rate_text} · stored unit: {channel.get('unit') or 'unspecified'}\n"
            f"TDMS start: {channel.get('start') or 'not recorded'}")

    def _inspection_finished(self):
        self.worker = None
        self.inspect_button.setEnabled(True)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

    def _parse_sensor_fields(self, sensor_id, *, include_label):
        prefix = f"{sensor_id} " if include_label else ""
        fields = {key: entry.text().strip()
                  for key, entry in self.sensor_entries[sensor_id].items()
                  if include_label or key != "label"}
        for key in ("clip_min", "clip_max"):
            fields[key] = None if not fields[key] else finite(fields[key], f"{prefix}{key}")
        for key in ("scale_pa_per_unit", "offset_pa"):
            fields[key] = finite(fields[key], f"{prefix}{key}")
        return fields

    def accept(self):
        if self.worker is not None:
            return
        try:
            from ..domain.tdms_capture import validate_tdms_source
            shared_keys = ("folder", "sample_rate_hz", "min_recording_s", "band_low_hz",
                           "band_high_hz", "segment_samples", "overlap_samples")
            values = {key: self.entries[key].text().strip() for key in shared_keys}
            for key in ("sample_rate_hz", "band_high_hz"):
                values[key] = None if not values[key] else finite(values[key], key)
            for key in ("min_recording_s", "band_low_hz"):
                values[key] = finite(values[key], key)
            for key in ("segment_samples", "overlap_samples"):
                number = finite(values[key], key)
                if not number.is_integer():
                    raise ValueError(f"{key} must be a whole number.")
                values[key] = int(number)
            values["use_trigger_time"] = self.use_trigger_time.isChecked()
            if self.dual:
                values["transducers"] = []
                labels, channels = set(), set()
                for sensor_id in self.TRANSDUCER_IDS:
                    fields = self._parse_sensor_fields(sensor_id, include_label=True)
                    label_key = fields["label"].casefold()
                    if not fields["label"] or len(fields["label"]) > 64:
                        raise ValueError(f"{sensor_id} label must contain 1 to 64 characters.")
                    if label_key in labels:
                        raise ValueError("Pressure transducer labels must be distinct.")
                    labels.add(label_key)
                    pair = (fields["group"], fields["channel"])
                    if pair in channels:
                        raise ValueError("Pressure transducer group/channel selections must be distinct.")
                    channels.add(pair)
                    fields["id"] = sensor_id
                    values["transducers"].append(fields)
            else:
                values.update(self._parse_sensor_fields("pressure_1", include_label=False))
            self.source = validate_tdms_source(values)
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))
            return
        super().accept()

    def reject(self):
        if self.worker is not None:
            self.worker.requestInterruption()
        super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            self.worker.requestInterruption()
        super().closeEvent(event)


def _project_trials_for_worker(trials, *, include_pressure=False):
    """Copy only the fields needed by GP slice/map workers instead of deepcopy(trials)."""
    projected = []
    for trial in trials:
        if trial.get("status") != "completed":
            continue
        window = trial.get("window")
        result = trial.get("result")
        entry = {
            "status": "completed",
            # Everything SearchConfig.observed_vector reads from a window.
            "window": {
                key: deepcopy(window[key])
                for key in ("observed_point", "mean_flows", "power_kw", "split_rich")
                if key in window
            } if isinstance(window, dict) else deepcopy(window),
            "result": {
                "corrected_no": result["corrected_no"],
                "corrected_sem": result.get("corrected_sem"),
            } if isinstance(result, dict) and "corrected_no" in result else deepcopy(result),
        }
        if include_pressure and trial.get("pressure"):
            entry["pressure"] = deepcopy(trial["pressure"])
        projected.append(entry)
    return projected


class MappingWorker(_ApplicationWorker):
    _registry = _MAP_WORKERS

    def __init__(self, config, trials, points, context):
        trials, points = _project_trials_for_worker(trials, include_pressure=True), points.copy()
        super().__init__()
        self.config, self.trials = config, trials
        self.points, self.context = points, context

    def _compute(self):
        from ..domain.response_maps import predict_maps
        feasible = self.context["feasible"]
        predictions = predict_maps(self.config, self.trials, self.points[feasible],
                                   self.context["metric"])
        result = {}
        for name, values in predictions.items():
            grid = np.full(len(self.points), np.nan)
            grid[feasible] = values
            result[name] = grid
        if self.config.throughput == "bulk_velocity":
            # Thermal input is an exact function of the searched variables, so
            # it is calculated at each cell rather than fitted from the tests.
            power = np.full(len(self.points), np.nan)
            power[feasible] = [self.config.values(point)["power_kw"]
                               for point in self.points[feasible]]
            result["power_kw_mean"] = power
        return result, self.context


class SliceWorker(_ApplicationWorker):
    """Fit the model and predict along one axis, off the interface thread."""

    _registry = _SLICE_WORKERS

    def __init__(self, config, trials, points, context):
        trials, points = _project_trials_for_worker(trials, include_pressure=False), points.copy()
        super().__init__()
        self.config, self.trials = config, trials
        self.points, self.context = points, context

    def _compute(self):
        from ..domain.response_maps import predict_slice
        return predict_slice(self.config, self.trials, self.points), self.context


def style_plot(plot, height=None):
    """Draw a chart in the window's own colours.

    The sheet under the chart shows through, the plotting area is a sunken
    well like an entry field, and the axes take the muted text colour. The
    mouse does not pan or zoom: these charts sit in a scrolling panel, where a
    wheel turned over one should scroll the panel.
    """
    plot.setBackground(None)
    plot.setStyleSheet("background: transparent; border: none;")
    if height is not None:
        plot.setFixedHeight(theme.scale(height))
    item = plot.getPlotItem()
    box = item.getViewBox()
    box.setBackgroundColor(QColor(*theme.well(70)))
    box.setBorder(pg.mkPen(QColor(*theme.veil(26))))
    item.setMouseEnabled(False, False)
    item.setMenuEnabled(False)
    item.hideButtons()
    item.showGrid(x=True, y=True, alpha=.12)
    for side in ("left", "bottom"):
        axis = item.getAxis(side)
        axis.setPen(pg.mkPen(QColor(*theme.veil(40))))
        axis.setTextPen(pg.mkPen(theme.TEXT_MUTED))
        axis.setStyle(tickLength=-4, tickTextOffset=theme.scale(5))
        axis.enableAutoSIPrefix(False)
    # The room each axis takes is fixed, not fitted to its numbers, so the
    # plotting areas of charts stacked in a panel begin and end on the same
    # lines whatever each one is showing.
    item.getAxis("left").setWidth(theme.scale(PLOT_AXIS_WIDTH))
    item.getAxis("bottom").setHeight(theme.scale(PLOT_AXIS_HEIGHT))
    item.layout.setContentsMargins(0, theme.scale(4), theme.scale(4), 0)
    return plot


def axis_label(plot, side, text, unit=""):
    plot.setLabel(side, f"{text} ({unit})" if unit else text, color=theme.TEXT_MUTED)


def note(text):
    widget = QLabel(text)
    widget.setWordWrap(True)
    widget.setObjectName("Hint")
    return widget


def point_text(config, point):
    request = config.request(point)
    parts = [f"H2 {request.h2_fraction * 100:.4g}%",
             f"φ1 {request.phi_stage1:.5g}", f"φ overall {request.phi_global:.5g}"]
    if config.throughput == "bulk_velocity":
        parts.append(f"inlet velocity {config.values(point)['bulk_velocity']:.4g} m/s")
        parts.append(f"power {request.power_kw:.4g} kW (derived)")
    if config.optimise_power:
        parts.append(f"power {request.power_kw:.5g} kW")
    if config.optimise_split:
        parts.append(f"stage-1 split {request.split_rich * 100:.4g}%")
    return " · ".join(parts)


class ExperimentDialog(QDialog):
    def __init__(self, request=None, parent=None, *, mexa=None, inlet_area_mm2=None):
        super().__init__(parent)
        motion.fade_in(self)
        self._mexa = mexa
        self._stored_area = getattr(request, "inlet_area_mm2", None)
        self.setWindowTitle("New Bayesian experiment")
        self.resize(theme.scale(980), theme.scale(700))
        outer = QVBoxLayout(self)
        scroll, layout = _dialog_scroll("ExperimentViewport")
        outer.addWidget(scroll)
        layout.addWidget(note(
            "Pilot-off NH3/H2, rich stage 1 and lean overall. Enter a rig-approved search "
            "region; these bounds do not establish flame stability or safe transitions."))
        # Left: the searched variables and their bounds. Right: what stays fixed.
        columns = QHBoxLayout()
        columns.setSpacing(theme.scale(28))
        layout.addSpacing(theme.PAD_SM)
        layout.addLayout(columns, 1)  # the notes below stay put when a row comes or goes
        search_column, settings_column = QVBoxLayout(), QVBoxLayout()
        row_gap = layout.spacing()  # a nested layout would take the column gap instead
        for column in (search_column, settings_column):
            column.setSpacing(row_gap)
            columns.addLayout(column, 1)
        self.entries = {}
        existing_names = getattr(request, "variable_names", ())
        variables = 3 + sum(name in existing_names for name in OPTIONAL_VARIABLES)
        # Defaults per searched variable; each follows the search buttons until edited.
        self._default_initial = 2 * variables
        self._default_planned = 10 * variables
        self._default_min_tests = MIN_TESTS_PER_VARIABLE * variables
        self.planned_tests = None
        self.min_tests = None
        self.min_improvement_ppm = DEFAULT_MIN_IMPROVEMENT_PPM
        self.consecutive = DEFAULT_CONSECUTIVE
        form = self.settings_form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(row_gap)
        form.setHorizontalSpacing(theme.PAD_MD)
        settings_column.addLayout(form)
        sections = {"power": "Fixed settings", "initial": "Initial design",
                    "planned": "Plan and stopping"}
        for key, title, value in (
            ("power", "Thermal input (kW)", getattr(request, "power_kw", 10)),
            ("power_tolerance", "Thermal input tolerance (± %)",
             100 * getattr(request, "power_tolerance", FIXED_POWER_TOLERANCE)),
            ("split", "Stage-1 fuel split (%)", 100 * getattr(request, "split_rich", 1)),
            ("reference", "Reporting reference O2 (dry vol%)", getattr(request, "reference_o2", 15)),
            ("window", "Minimum averaging window (s)", getattr(request, "window_seconds", 30)),
            ("initial", "Initial space-filling points",
             getattr(request, "initial_points", None) or self._default_initial),
            ("pool", "Candidate pool size", getattr(request, "candidate_pool_size", None) or 1024),
            ("planned", "Planned completed tests (blank = no plan)", self._default_planned),
            ("min_tests", "Minimum completed tests before convergence", self._default_min_tests),
            ("min_improvement", "Smallest NO improvement that matters (ppm)", DEFAULT_MIN_IMPROVEMENT_PPM),
            ("consecutive", "Consecutive suggestions meeting the criteria", DEFAULT_CONSECUTIVE),
        ):
            if key in sections:
                heading = QLabel(sections[key])
                heading.setObjectName("SectionLabel")
                heading.setContentsMargins(0, theme.PAD_SM if form.rowCount() else 0, 0, 0)
                form.addRow(heading)
            entry = QLineEdit(f"{value:g}")
            entry.setAccessibleName(title)
            self.entries[key] = entry
            if key == "reference":
                reference_field = QWidget()
                reference_row = QHBoxLayout(reference_field)
                reference_row.setContentsMargins(0, 0, 0, 0)
                reference_row.addWidget(entry, 1, Qt.AlignmentFlag.AlignVCenter)
                self.record_reference_button = QPushButton("Use current O₂")
                self.record_reference_button.setProperty("density", "compact")
                self.record_reference_button.setAccessibleName("Use current MEXA oxygen as reporting reference")
                self.record_reference_button.setToolTip(
                    "Copy one fresh, validated, uncorrected dry MEXA O2 reading. "
                    "Receiver logging must be enabled. This does not change the burner "
                    "or make the reference follow later readings.")
                self.record_reference_button.setEnabled(mexa is not None)
                self.record_reference_button.clicked.connect(self._record_reference_o2)
                reference_row.addWidget(self.record_reference_button)
                form.addRow(title, reference_field)
                self.record_reference_button.setMinimumHeight(
                    self.record_reference_button.sizeHint().height())
                self.reference_status = note(
                    "O₂ reference is copied once or entered manually, then fixed for the campaign.")
                entry.textEdited.connect(lambda _text: self.reference_status.setText(
                    "Manually entered O₂ reporting reference; fixed for the campaign."))
                form.addRow(self.reference_status)
            else:
                form.addRow(title, entry)
        self.entries["power_tolerance"].setToolTip(
            "How far a test's measured thermal input may sit from the fixed value and still "
            "count as it. A test further off is flagged, and the model then places every test "
            "at its measured input. It can be changed later on the Tolerances tab.")
        self.entries["planned"].setToolTip(
            "Completed tests after which Suggest next test pauses until you extend the plan. "
            "Defaults to ten per searched variable. Leave blank for an open-ended campaign. "
            "Repeats remain available after the plan is reached. Tests imported from an "
            "earlier campaign do not count.")
        self.entries["min_tests"].setToolTip(
            "Convergence is never reported before this many completed tests. "
            "Defaults to five per searched variable.")
        self.entries["min_improvement"].setToolTip(
            "Expected improvements below this, or below the measured noise if "
            "that is larger, are treated as not worth another test.")
        self.entries["consecutive"].setToolTip(
            "Number of consecutive model suggestions that must all meet the criteria before the "
            "campaign is reported as converged. 3 to 5 is recommended. A stopping guide, not proof "
            "of a global minimum.")
        settings_column.addStretch(1)
        heading = QLabel("Search space")
        heading.setObjectName("SectionLabel")
        search_column.addWidget(heading)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setVerticalSpacing(row_gap)
        grid.setHorizontalSpacing(theme.PAD_SM)
        search_column.addLayout(grid)
        search_column.addStretch(1)
        for column, title in enumerate(("Variable", "Lower", "Upper")):
            grid.addWidget(QLabel(title), 0, column)
        def _bound_pair(row_idx, title_text, values, scale=1):
            pair = []
            for column in (1, 2):
                entry = QLineEdit()
                entry.setPlaceholderText("Required")
                entry.setAccessibleName(f"{title_text} {'lower' if column == 1 else 'upper'}")
                if values is not None:
                    entry.setText(f"{values[column - 1] * scale:g}")
                grid.addWidget(entry, row_idx, column)
                pair.append(entry)
            return pair

        req_bounds = getattr(request, "bounds", ())
        self.bounds = []
        for row_idx, title in enumerate(("H2 in fuel (volume %)", "Stage-1 phi", "Overall phi"), 1):
            grid.addWidget(QLabel(title), row_idx, 0)
            initial = req_bounds[row_idx - 1] if len(req_bounds) >= row_idx else None
            self.bounds.append(_bound_pair(row_idx, title, initial, 100 if row_idx == 1 else 1))
        # A button per optional variable: on, it is searched and shows its bounds
        # here; off, it shows its fixed value in the other column.
        self.optional = {}
        existing_bounds = dict(zip(existing_names, req_bounds))
        for row_idx, (key, title, scale, tip) in enumerate((
                ("power_kw", "Search thermal input (kW)", 1,
                 "Search thermal input between two bounds instead of holding it fixed."),
                ("split_rich", "Search stage-1 fuel split (%)", 100,
                 "Search the stage-1 fuel split between two bounds instead of holding it fixed."),
                ("bulk_velocity", "Search inlet bulk velocity (m/s)", 1,
                 "Search the Stage 1 inlet bulk velocity. Thermal input is then calculated "
                 "from it.")), 4):
            enabled = key in existing_names
            toggle = QPushButton(title)
            toggle.setCheckable(True)
            toggle.setChecked(enabled)
            toggle.setProperty("density", "compact")
            toggle.setToolTip(tip)
            grid.addWidget(toggle, row_idx, 0)
            pair = _bound_pair(row_idx, title, existing_bounds[key] if enabled else None, scale)
            self.optional[key] = (toggle, pair, scale)
        area_title = "Stage 1 inlet area (mm²)"
        self.area_label = QLabel(area_title)
        grid.addWidget(self.area_label, 7, 0)
        area = self._stored_area if self._stored_area is not None else inlet_area_mm2
        # repr keeps every digit, so a reopened campaign reproduces its area exactly.
        area_entry = QLineEdit("" if area is None else repr(float(area)))
        area_entry.setPlaceholderText("Required for bulk velocity")
        area_entry.setAccessibleName(area_title)
        area_entry.setToolTip(
            "Cross-sectional area that Stage 1 fuel and Stage 1 air pass through. Prefilled from "
            "the Stage 1 inlet geometry declared on the combustion card, then fixed for the campaign.")
        grid.addWidget(area_entry, 7, 1, 1, 2)
        self.entries["inlet_area"] = area_entry
        for toggle, _pair, _scale in self.optional.values():
            toggle.toggled.connect(self._sync_search)
            toggle.toggled.connect(self._update_initial_points)
            toggle.toggled.connect(self._update_planned_tests)
        self._sync_search()
        layout.addWidget(note(
            "The first three variables are always searched. Bulk velocity is the cold-flow "
            "velocity of Stage 1 fuel plus Stage 1 air through the inlet area at standard "
            "conditions; when it is searched, thermal input is calculated from it and is not "
            "an independent setting. Search thermal input or fuel split only when "
            "they can be measured reliably and every value inside the bounds is approved."))
        layout.addWidget(note(
            f"Objective: dry NO × ({O2_CORRECTION_AIR_PERCENT:g} − reference O2) / "
            f"({O2_CORRECTION_AIR_PERCENT:g} − measured O2). "
            "Use uncorrected dry analyser readings. NO is not total NOx; NH3 slip, "
            "N2O and combustion efficiency are not measured or constrained here."))
        self.approved = QCheckBox("Search region and transition procedure checked\n"
                                  "Raw dry NO/O2 reporting basis verified")
        layout.addWidget(self.approved)
        self.error = note("")
        outer.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self.config = None

    def _sync_search(self, *_args):
        """Show bounds for a searched variable, and its fixed value otherwise."""
        velocity = self.optional["bulk_velocity"][0].isChecked()
        power_toggle = self.optional["power_kw"][0]
        # Bulk velocity and thermal input describe the same thing; search one.
        if velocity:
            power_toggle.setChecked(False)
        power_toggle.setEnabled(not velocity)
        for toggle, pair, _scale in self.optional.values():
            searched = toggle.isChecked()
            for entry in pair:
                entry.setVisible(searched)
            set_variant(toggle, "chosen" if searched else "")
        fixed = {"power": not velocity and not power_toggle.isChecked(),
                 "split": not self.optional["split_rich"][0].isChecked()}
        fixed["power_tolerance"] = fixed["power"]
        for key, shown in fixed.items():
            self.entries[key].setEnabled(shown)
            self.settings_form.setRowVisible(self.entries[key], shown)
        self.area_label.setVisible(velocity)
        self.entries["inlet_area"].setVisible(velocity)
        self.entries["inlet_area"].setEnabled(velocity)

    def _update_initial_points(self):
        default = 2 * (3 + sum(check.isChecked() for check, _pair, _scale in self.optional.values()))
        entry = self.entries["initial"]
        if entry.text().strip() == str(self._default_initial):
            entry.setText(str(default))
        self._default_initial = default

    def _update_planned_tests(self):
        variables = 3 + sum(check.isChecked() for check, _pair, _scale in self.optional.values())
        for key, attribute, default in (("planned", "_default_planned", 10 * variables),
                                        ("min_tests", "_default_min_tests",
                                         MIN_TESTS_PER_VARIABLE * variables)):
            entry = self.entries[key]
            if entry.text().strip() == str(getattr(self, attribute)):
                entry.setText(str(default))
            setattr(self, attribute, default)

    def accept(self):
        def whole(key, name):
            value = finite(self.entries[key].text(), name)
            if not value.is_integer():
                raise ValueError(f"{name} must be a whole number.")
            return int(value)

        try:
            if not self.approved.isChecked():
                raise ValueError("Check the search region and reporting basis before continuing.")
            bounds = [[finite(entry.text(), "Bound") for entry in pair] for pair in self.bounds]
            bounds[0] = [value / 100 for value in bounds[0]]
            initial = whole("initial", "Initial points")
            pool = whole("pool", "Candidate pool size")
            selected = {name: toggle.isChecked()
                        for name, (toggle, _pair, _scale) in self.optional.items()}
            searched = {}
            for name in OPTIONAL_VARIABLES:  # the order SearchConfig takes the bounds in
                _toggle, pair, scale = self.optional[name]
                if selected[name]:
                    searched[name] = [finite(entry.text(), "Bound") / scale for entry in pair]
                    bounds.append(searched[name])
            # A searched variable has no fixed value to enter. SearchConfig still wants
            # one inside the bounds, so it gets their middle; nothing reads it.
            power = (sum(searched["power_kw"]) / 2 if selected["power_kw"]
                     else self.entries["power"].text())
            split = (sum(searched["split_rich"]) / 2 if selected["split_rich"]
                     else finite(self.entries["split"].text(), "Fuel split") / 100)
            self.config = SearchConfig(
                power_kw=power, bounds=bounds, split_rich=split,
                reference_o2=self.entries["reference"].text(),
                initial_points=initial, window_seconds=self.entries["window"].text(),
                optimise_power=selected["power_kw"], optimise_split=selected["split_rich"],
                candidate_pool_size=pool,
                throughput="bulk_velocity" if selected["bulk_velocity"] else "power",
                inlet_area_mm2=(finite(self.entries["inlet_area"].text(), "Stage 1 inlet area")
                                if selected["bulk_velocity"] else self._stored_area),
                # Only a fixed thermal input has a tolerance; a hidden entry is not read.
                power_tolerance=(finite(self.entries["power_tolerance"].text(),
                                        "Thermal input tolerance") / 100
                                 if self.entries["power_tolerance"].isEnabled()
                                 else FIXED_POWER_TOLERANCE))
            planned = (whole("planned", "Planned completed tests")
                       if self.entries["planned"].text().strip() else None)
            min_tests = whole("min_tests", "Minimum completed tests before convergence")
            min_improvement = finite(self.entries["min_improvement"].text(),
                                     "Smallest NO improvement that matters")
            consecutive = whole("consecutive", "Consecutive suggestions meeting the criteria")
            validate_plan({"planned_tests": planned, "min_tests": min_tests,
                           "min_improvement_ppm": min_improvement,
                           "consecutive": consecutive, "extensions": []}, self.config)
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.planned_tests, self.min_tests = planned, min_tests
        self.min_improvement_ppm, self.consecutive = min_improvement, consecutive
        super().accept()

    def _record_reference_o2(self):
        """Copy a checked reading into the draft reference without any device commands."""
        try:
            if self._mexa is None:
                raise ValueError("Connect the MEXA analyser before copying its O2 reading.")
            sample = self._mexa.checked_sample()
            value = finite(sample.packet["o2_percent"], "Current MEXA O2")
            if not 0 <= value < O2_CORRECTION_AIR_PERCENT:
                raise ValueError(f"Reference O2 must be below {O2_CORRECTION_AIR_PERCENT:g}%.")
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.entries["reference"].setText(f"{value:.12g}")
        self.reference_status.setText(
            f"Copied dry O₂ {value:g}% from sample acquired {sample.packet['acquired_at']}. "
            "This reporting reference stays fixed for the campaign; burner flows are unchanged.")
        self.error.setText("")


def point_values(config, point):
    """One operating point as (caption, value) pairs, in the order it is read."""
    request = config.request(point)
    pairs = [("H2 in fuel", f"{request.h2_fraction * 100:.4g} %"),
             ("Stage-1 φ", f"{request.phi_stage1:.4g}"),
             ("Overall φ", f"{request.phi_global:.4g}"),
             ("Thermal input", f"{request.power_kw:.4g} kW")]
    if config.throughput == "bulk_velocity":
        pairs.append(("Inlet velocity", f"{config.values(point)['bulk_velocity']:.4g} m/s"))
    if config.optimise_split:
        pairs.append(("Stage-1 split", f"{request.split_rich * 100:.4g} %"))
    return pairs


def measured_values(config, window, point):
    """A saved window's condition, from its mean meter flows, as (caption, value,
    note) with the requested value as the note. None when it cannot be worked out."""
    try:
        observed = dict(zip(config.variable_names, config.observed_vector(window)))
        values = [f"{observed['h2_fraction'] * 100:.4g} %", f"{observed['phi_stage1']:.4g}",
                  f"{observed['phi_overall']:.4g}",
                  f"{finite(window['power_kw'], 'Measured thermal input'):.4g} kW"]
        if config.throughput == "bulk_velocity":
            values.append(f"{observed['bulk_velocity']:.4g} m/s")
        if config.optimise_split:
            values.append(f"{observed['split_rich'] * 100:.4g} %")
        return [(caption, value, f"target {asked}")
                for (caption, asked), value in zip(point_values(config, point), values)]
    except (KeyError, TypeError, ValueError):
        return None


def measured_flows_text(window):
    """The mean flow each meter read over a saved window, on one line."""
    flows = window.get("mean_flows") or {}
    shown = [(ROLE_LABELS.get(key, key), value) for key, value in flows.items() if value > 0]
    if not shown:
        return ""
    return "Measured flows " + "  ·  ".join(f"{name} {value:.4g}" for name, value in shown) + "  SLPM"


def targets_text(config, point):
    """The flows a point asks for, on one line."""
    try:
        targets = config.targets(point)
    except ValueError as exc:
        return str(exc)
    # Lines the point leaves at zero are loaded as zero too, but listing them
    # hides the ones that carry the test.
    shown = [(ROLE_LABELS.get(key, key), value) for key, value in targets.items() if value > 0]
    return "Target flows   " + "  ·  ".join(f"{name} {value:.4g}" for name, value in shown) + "  SLPM"


def _clock(stamp):
    """An ISO time as the short local time shown beside a test."""
    try:
        return datetime.fromisoformat(str(stamp)).astimezone().strftime("%d %b  %H:%M")
    except ValueError:
        return ""


class _TargetRow(QFrame):
    """One line's target flow, drawn like that controller's row in the sidebar:
    the gas in its own colour, the figure in the reading face, on a faint
    rounded ground. Its stage is the heading over its group, not on the row."""

    def __init__(self, role, value, parent=None):
        super().__init__(parent)
        self.role = role
        gas = ROLE_LABELS.get(role, role).partition(" ")[0]
        self.setToolTip(ROLE_LABELS.get(role, role))
        line = QHBoxLayout(self)
        line.setContentsMargins(theme.PAD_SM, 4, theme.PAD_SM, 4)
        line.setSpacing(theme.PAD_SM)
        line.addWidget(label(gas, color=theme.GAS_COLORS.get(gas, theme.TEXT), size=10, bold=True))
        line.addStretch(1)
        figure = label(f"{value:.4g}", color=theme.TEXT_BRIGHT, size=11, monospace=True)
        figure.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        line.addWidget(figure)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(*theme.veil(11)))
        painter.drawRoundedRect(QRectF(self.rect()), theme.RADIUS_CONTROL, theme.RADIUS_CONTROL)


def target_rows(config, point):
    """The flows a point asks for, one sidebar-style row per line that flows."""
    holder = QWidget()
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(4)
    head = QHBoxLayout()
    head.addWidget(label("Target flows", color=theme.TEXT_DIM, size=8))
    head.addStretch(1)
    head.addWidget(label("SLPM", color=theme.TEXT_DIM, size=8, monospace=True))
    column.addLayout(head)
    try:
        targets = config.targets(point)
    except ValueError as exc:
        problem = label(str(exc), color=theme.WARN, size=9)
        problem.setWordWrap(True)
        column.addWidget(problem)
        return holder
    # All on one line, each stage's lines together under its name as in the
    # sidebar, with a wider gap between stages. Lines the point leaves at zero
    # are loaded as zero too, but listing them hides the ones that carry the test.
    line = QHBoxLayout()
    line.setSpacing(theme.scale(14))
    staged = {role for _stage, roles in STAGES for role in roles}
    groups = list(STAGES) + [("Other", [role for role in targets if role not in staged])]
    for stage, roles in groups:
        rows = [_TargetRow(role, targets[role]) for role in roles if targets.get(role, 0) > 0]
        if not rows:
            continue
        group = QVBoxLayout()
        group.setSpacing(2)
        heading = label(stage.upper(), color=theme.TEXT_DIM, size=7, bold=True)
        heading.setContentsMargins(theme.PAD_SM, 0, 0, 0)
        group.addWidget(heading)
        together = QHBoxLayout()
        together.setSpacing(4)
        for row in rows:
            together.addWidget(row, 1)
        group.addLayout(together)
        line.addLayout(group, len(rows))
    column.addLayout(line)
    return holder


def _value_grid(pairs, size=10):
    """Small captions over monospace values, side by side. A third item in a
    pair is a dim note under its value."""
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(theme.scale(20))
    for caption, value, *note_text in pairs:
        cell = QVBoxLayout()
        cell.setSpacing(1)
        cell.addWidget(label(caption, color=theme.TEXT_DIM, size=8))
        cell.addWidget(label(value, color=theme.TEXT_BRIGHT, size=size, bold=size > 10,
                             monospace=True))
        if note_text:
            cell.addWidget(label(note_text[0], color=theme.TEXT_DIM, size=8, monospace=True))
        row.addLayout(cell)
    row.addStretch(1)
    return holder


class _Sheet(QFrame):
    """A glass sheet without a title, for one block on the optimiser's lane."""

    def paintEvent(self, _event):
        paint_glass(self, radius=theme.RADIUS_TILE)


class _Canvas(QWidget):
    """A blank widget drawn by the function it is given."""

    def __init__(self, paint, parent=None):
        super().__init__(parent)
        self._paint = paint

    def paintEvent(self, event):
        self._paint(event)


class _CaptureTimeline(QWidget):
    """The running measurement drawn against time, with a mark that slides
    along at the present moment.

    One row is LabVIEW's TDMS recording, from its start to its stop. The row
    under it is the NO recording: the analyser's response delay first, then the
    averaging, which runs on past the LabVIEW stop by that same delay. A window
    started by hand has only the NO row.
    """

    GUTTER, ROW, GAP, HEAD, FOOT = 104, 12, 7, 16, 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self._timeline = None
        self._received = 0.0
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        self.caption = note("")
        column.addWidget(self.caption)
        self.canvas = _Canvas(self._paint)
        column.addWidget(self.canvas)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def set_timeline(self, timeline):
        """Show ``OptimiserController.capture_timeline``, or hide for None."""
        self._timeline = timeline
        self._received = time.monotonic()
        self.setVisible(timeline is not None)
        if timeline is None:
            self._timer.stop()
            return
        rows = 2 if timeline["labview"] else 1
        self.canvas.setFixedHeight(theme.scale(
            self.HEAD + rows * self.ROW + (rows - 1) * self.GAP + self.FOOT))
        if not self._timer.isActive() and self.isVisible():
            # Without animations the mark still moves, a step at a time.
            self._timer.start(40 if motion.enabled() else 500)
        self._tick()

    def showEvent(self, event):
        super().showEvent(event)
        if self._timeline is not None:
            self.set_timeline(self._timeline)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()

    def now(self):
        """Seconds from the measurement's start, carried on between refreshes."""
        if self._timeline is None:
            return 0.0
        return self._timeline["now_s"] + time.monotonic() - self._received

    def caption_text(self):
        timeline, now = self._timeline, self.now()
        delay, stop, end = timeline["delay_s"], timeline["stop_s"], timeline["end_s"]
        if not timeline["labview"]:
            if now < delay:
                return f"Analyser response delay: averaging starts in {delay - now:.0f} s."
            if now < end:
                return f"Averaging NO: {end - now:.0f} s to the minimum window."
            return "Minimum window reached. Press Finish window when ready."
        if stop is None:
            text = f"LabVIEW is recording: {now:.0f} s."
            if now < delay:
                return text + f" NO averaging starts in {delay - now:.0f} s."
            if now < end:
                return text + f" The minimum NO window needs {end - now:.0f} s more."
            return text + (f" Stop it from LabVIEW; NO recording then runs on for {delay:g} s."
                           if delay else " Stop it from LabVIEW when ready.")
        if now < end:
            return (f"LabVIEW stopped at {stop:.0f} s. NO recording runs on for {end - now:.0f} s. "
                    "Keep the condition steady.")
        return "LabVIEW stopped. Waiting for the last fresh NO and flow readings."

    def _tick(self):
        if self._timeline is None:
            return
        text = self.caption_text()
        if text != self.caption.text():
            self.caption.setText(text)
        self.canvas.update()

    def _paint(self, _event):
        timeline = self._timeline
        if timeline is None:
            return
        painter = QPainter(self.canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = theme.scale
        now = self.now()
        delay, stop, end = timeline["delay_s"], timeline["stop_s"], timeline["end_s"]
        # The axis always holds the end still to come and the present moment,
        # so a recording that runs long draws its bars shorter, not off the end.
        span = max(end, now, 1.0) * 1.04
        left, right = s(self.GUTTER), self.canvas.width() - s(6)
        row, radius = s(self.ROW), s(3)

        def x(seconds):
            return left + (right - left) * min(max(seconds, 0.0), span) / span

        def bar(top, start, finish, brush, pen=Qt.PenStyle.NoPen):
            if finish <= start:
                return
            painter.setPen(pen)
            painter.setBrush(brush)
            painter.drawRoundedRect(QRectF(x(start), top, x(finish) - x(start), row), radius, radius)

        track = QColor(*theme.veil(20))
        muted, accent, ok = QColor(theme.TEXT_MUTED), QColor(theme.ACCENT_LINE), QColor(theme.OK)
        painter.setFont(ui_font(8))
        top = s(self.HEAD)
        rows = []
        if timeline["labview"]:
            rows.append(("TDMS recording", top))
            bar(top, 0, span, track)
            bar(top, 0, now if stop is None else stop, accent)
            top += row + s(self.GAP)
        rows.append(("NO recording", top))
        bar(top, 0, span, track)
        if delay > 0:   # the analyser has not caught up yet: not averaged
            bar(top, 0, delay, QBrush(QColor(*theme.veil(70)), Qt.BrushStyle.BDiagPattern))
        faint = QColor(ok)
        faint.setAlpha(60)
        bar(top, delay, end, faint)                         # what must be recorded
        bar(top, delay, now, ok)                            # what has been
        bottom = top + row
        painter.setPen(muted)
        for title, y in rows:
            painter.drawText(QRectF(0, y - s(2), left - s(8), row + s(4)),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title)

        # Marks under the rows, the ones that matter most first. Each gets its
        # line; a caption that would run into one already drawn is left out.
        marks = [(end, f"NO ends {end:.0f} s" if stop is not None else f"minimum {end:.0f} s")]
        if stop is not None:
            marks.append((stop, f"stop {stop:.0f} s"))
        if delay > 0:
            marks.append((delay, f"NO from {delay:g} s"))
        marks.append((0.0, "start"))
        painter.setFont(mono(8))
        metrics = painter.fontMetrics()
        taken = []
        for seconds, text in marks:
            painter.setPen(QPen(QColor(*theme.veil(60)), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x(seconds), s(self.HEAD) - s(2)), QPointF(x(seconds), bottom + s(3)))
            width = metrics.horizontalAdvance(text)
            at = min(max(x(seconds) - width / 2, left), right - width)
            if any(at < other_end + s(8) and other < at + width + s(8) for other, other_end in taken):
                continue
            taken.append((at, at + width))
            painter.setPen(muted)
            painter.drawText(QPointF(at, bottom + s(self.FOOT) - s(3)), text)

        # The present moment.
        bright = QColor(theme.TEXT_BRIGHT)
        painter.setPen(QPen(bright, 1.6))
        painter.drawLine(QPointF(x(now), s(self.HEAD) - s(3)), QPointF(x(now), bottom + s(3)))
        text = f"{now:.0f} s"
        width = metrics.horizontalAdvance(text)
        painter.drawText(QPointF(min(max(x(now) - width / 2, left), right - width), s(self.HEAD) - s(6)), text)


class _TimelineItem(QWidget):
    """One entry on the lane: a node on the rail down the left, the entry beside it.

    The node says what became of the test: a tick for a completed one, filled
    for the lowest NO so far, a dash for an invalid one and a dot for the test
    in hand.
    """

    def __init__(self, content, state="done", last=False, parent=None):
        super().__init__(parent)
        self.state, self.last = state, last
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 0, 0, 18)
        layout.addWidget(content)

    def set_state(self, state, last):
        if (state, last) != (self.state, self.last):
            self.state, self.last = state, last
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        centre = QPointF(8.5, 11.5)
        if not self.last:
            painter.setPen(QPen(QColor(*theme.veil(34)), 1))
            painter.drawLine(QPointF(8.5, 24), QPointF(8.5, self.height()))
        ok, accent, dim = QColor(theme.OK), QColor(theme.ACCENT_LINE), QColor(theme.TEXT_DIM)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.state == "best":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ok)
            painter.drawEllipse(centre, 7.5, 7.5)
            self._tick(painter, QColor(theme.BG))
        elif self.state == "done":
            painter.setPen(QPen(ok, 1.2))
            painter.drawEllipse(centre, 7, 7)
            self._tick(painter, ok)
        elif self.state == "invalid":
            painter.setPen(QPen(dim, 1.2))
            painter.drawEllipse(centre, 7, 7)
            painter.drawLine(QPointF(5.5, 11.5), QPointF(11.5, 11.5))
        else:
            painter.setPen(QPen(accent, 1.2))
            painter.drawEllipse(centre, 7, 7)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(centre, 3.5, 3.5)

    @staticmethod
    def _tick(painter, color):
        pen = QPen(color, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline([QPointF(5.2, 11.8), QPointF(7.6, 14.1), QPointF(11.9, 9.2)])


class OptimiserPane(QWidget):
    """The optimiser's page, laid out as the record of a campaign.

    Every test is an entry on a lane that scrolls, oldest at the top, with the
    test in hand last.  The bar under the lane holds the next action.  The
    model's views (history, maps, response time) are beside the lane.
    """

    #: Whether the live analyser view is folded. Kept on the class so the
    #: choice outlasts the pane, which is rebuilt when the appearance changes.
    _live_folded = False

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._trial_id = None
        self.map_worker = None
        self._map_result = None
        self._map_signature = None
        self.model_worker = None
        self._model_drawn = None    # what the slice on screen was fitted from
        self._model_asked = None    # what the running or last fit was asked for
        self._stats_shown = None
        self._dirty = False
        self._history_key = None
        self._convergence_cache = (None, None)
        self._entries = {}          # trial id -> (what it was drawn from, its entry)
        self._lane_state = None     # what the lane last scrolled to the end for
        self._shown_pending = None
        self.mexa = getattr(getattr(controller, "session", None), "mexa", None)
        self._live_trace = deque()  # (monotonic arrival time, raw NO ppm, O2 %)
        self.status = note(controller.last_message)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.tabs = QTabWidget()

        main = QWidget()
        column = QVBoxLayout(main)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_header())
        column.addWidget(divider())
        column.addWidget(self._build_lane(), 1)
        dock = QVBoxLayout()
        dock.setContentsMargins(24, 0, 24, 10)
        dock.setSpacing(6)
        for widget in (self._build_composer(), self.status):
            row = QHBoxLayout()
            row.addStretch(1)
            row.addWidget(widget, 100)
            row.addStretch(1)
            dock.addLayout(row)
        self.status.setMaximumWidth(theme.scale(LANE_WIDTH))
        column.addLayout(dock)

        self._build_model()
        self._build_history()
        self._build_maps()
        self._build_response()
        self._build_tolerances()
        self.tabs.currentChanged.connect(lambda _index: self._refresh_model())
        panel = QWidget()
        panel.setMinimumWidth(theme.scale(340))
        side = QVBoxLayout(panel)
        side.setContentsMargins(12, 10, 14, 8)
        side.addWidget(self._build_live())
        side.addWidget(self.tabs, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(main)
        self.splitter.addWidget(panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([theme.scale(900), theme.scale(MODEL_WIDTH)])
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.splitter)

        controller.changed.connect(self.refresh)
        controller.message.connect(self.status.setText)
        controller.progress.connect(self.status.setText)
        controller.response.changed.connect(self.refresh)
        if self.mexa is not None:
            self.mexa.sample_received.connect(self._live_sample)
            self.mexa.changed.connect(self._refresh_live)
        self.refresh()

    def _button(self, title, callback, layout, compact=False):
        button = QPushButton(title)
        if compact:
            button.setProperty("density", "compact")
        button.clicked.connect(lambda _checked=False: self._run(callback))
        layout.addWidget(button)
        return button

    def _run(self, callback):
        try:
            callback()
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    @staticmethod
    def _discard(widget):
        """Remove a widget now.  ``deleteLater`` alone leaves it drawn, out of
        its layout, until the event loop next comes round."""
        widget.hide()
        widget.deleteLater()

    def _add_tab(self, page, title):
        """A model view, scrolling on its own when the window is short."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        # No side margins: the charts line up with the live one above the tabs.
        page.layout().setContentsMargins(0, theme.scale(8), 0, 0)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, title)

    # -- the analyser's live reading, above the model's views ------------ #
    def _build_live(self):
        """What the analyser reads now, and its corrected NO over the last minutes.

        It sits above the tabs, not on one, so the reading that says whether
        the flame has settled stays in view whichever model view is open. It is
        hidden while the analyser link gives no reading. Its heading folds it
        down to one line that still gives the corrected NO.
        """
        self.live_box = QWidget()
        outer = QVBoxLayout(self.live_box)
        outer.setContentsMargins(0, 0, 0, 8)
        outer.setSpacing(6)
        head = QHBoxLayout()
        self.live_toggle = QPushButton()
        self.live_toggle.setCheckable(True)
        self.live_toggle.setFlat(True)
        self.live_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.live_toggle.setFont(ui_font(9, True))
        self.live_toggle.setStyleSheet(
            f"QPushButton {{ color: {theme.TEXT_BRIGHT}; background: transparent; border: none; "
            f"padding: 0; min-height: 0; text-align: left; font-size: {theme.font_pt(9)}pt; "
            "font-weight: bold; }")
        self.live_toggle.setAccessibleName("Show or hide the live analyser view")
        head.addWidget(self.live_toggle)
        head.addStretch(1)
        self.live_brief = label("", color=theme.TEXT_BRIGHT, size=10, bold=True, monospace=True)
        head.addWidget(self.live_brief)
        outer.addLayout(head)
        self.live_body = QWidget()
        column = QVBoxLayout(self.live_body)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(6)
        outer.addWidget(self.live_body)
        cells = QHBoxLayout()
        cells.setSpacing(theme.scale(20))
        self.live_values = {}
        self.live_captions = {}
        for key, caption, size in (("corrected", "Corrected NO", 20), ("no", "Raw dry NO", 13),
                                   ("o2", "Dry O2", 13)):
            cell = QVBoxLayout()
            cell.setSpacing(1)
            self.live_captions[key] = label(caption, color=theme.TEXT_DIM, size=8)
            self.live_values[key] = label("—", color=theme.TEXT_BRIGHT, size=size, bold=True,
                                          monospace=True)
            cell.addWidget(self.live_captions[key])
            cell.addStretch(1)
            cell.addWidget(self.live_values[key])
            cells.addLayout(cell)
        cells.addStretch(1)
        column.addLayout(cells)
        self.live_status = label("", color=theme.TEXT_MUTED, size=8)
        self.live_status.setWordWrap(True)
        column.addWidget(self.live_status)
        self.live_plot = style_plot(pg.PlotWidget(), 130)
        axis_label(self.live_plot, "bottom", "Seconds before the latest reading")
        self.live_plot.setXRange(-LIVE_TRACE_SECONDS, 0, padding=0)
        self._live_curve = pg.PlotDataItem(pen=pg.mkPen(QColor(theme.ACCENT_LINE), width=2),
                                           connect="finite")
        self.live_plot.addItem(self._live_curve)
        column.addWidget(self.live_plot)
        outer.addWidget(divider())
        self.live_toggle.toggled.connect(self._fold_live)
        self.live_toggle.setChecked(OptimiserPane._live_folded)
        self._fold_live(OptimiserPane._live_folded)
        self.live_box.hide()
        return self.live_box

    def _fold_live(self, folded):
        """Fold the live view down to its heading, or open it again."""
        OptimiserPane._live_folded = bool(folded)
        self.live_toggle.setText(("▸" if folded else "▾") + "  Live analyser")
        self.live_toggle.setToolTip("Show the readings and the trace" if folded else
                                    "Fold down to one line")
        self.live_body.setVisible(not folded)
        self.live_brief.setVisible(bool(folded))
        self._refresh_live()

    def _live_sample(self, sample):
        """Keep one arriving reading for the trace."""
        trace = self._live_trace
        if trace and sample.received_mono - trace[-1][0] > LIVE_TRACE_GAP_SECONDS:
            trace.append((trace[-1][0], None, None))
        trace.append((sample.received_mono, sample.packet.get("no_ppm"),
                      sample.packet.get("o2_percent")))
        while trace and sample.received_mono - trace[0][0] > LIVE_TRACE_SECONDS:
            trace.popleft()
        self._refresh_live()

    @staticmethod
    def _live_corrected(no, o2, reference):
        """Corrected NO of one reading, or NaN where it cannot be corrected."""
        try:
            return corrected_no(no, o2, reference)[0]
        except (TypeError, ValueError):
            return float("nan")

    def _refresh_live(self):
        """Show the analyser's latest reading, or hide the view without one."""
        sample = self.mexa.latest if self.mexa is not None else None
        self.live_box.setVisible(sample is not None)
        if sample is None or not self.isVisible():
            return
        p = sample.packet
        freshness = sample.freshness_problem()
        problem = sample.problem(freshness=freshness)
        no = None if freshness else p["no_ppm"]
        o2 = None if freshness else p["o2_percent"]
        experiment = self.controller.experiment
        # With no campaign open, the reference a new one starts from.
        reference = (experiment.config if experiment else SearchConfig).reference_o2
        corrected = self._live_corrected(no, o2, reference)
        corrected_text = "—" if math.isnan(corrected) else f"{corrected:.4g} ppm"
        self.live_captions["corrected"].setText(f"NO at {reference:g} % O2")
        color = theme.WARN if problem else theme.SKY if p["simulated"] else theme.OK
        for key, text in (("no", "—" if no is None else f"{no:.4g} ppm"),
                          ("o2", "—" if o2 is None else f"{o2:.2f} %"),
                          ("corrected", corrected_text)):
            self.live_values[key].setText(text)
            set_text_color(self.live_values[key], color)
        self.live_brief.setText(f"NO at {reference:g} % O2  {corrected_text}")
        set_text_color(self.live_brief, color)
        if self.live_toggle.isChecked():
            return  # folded: the readings and the trace are not on show
        # With no fault, say whether a live window would accept this reading.
        unusable = problem or sample.problem(experimental=True, freshness=freshness)
        self.live_status.setText(
            unusable or ("Usable for live capture." if sample.log_path else
                         "Receiver logging is off, so live capture cannot use this reading."))
        latest = self._live_trace[-1][0] if self._live_trace else 0
        axis_label(self.live_plot, "left", f"NO at {reference:g} % O2", "ppm")
        self._live_curve.setData([stamp - latest for stamp, _no, _o2 in self._live_trace],
                                 [self._live_corrected(no, o2, reference)
                                  for _stamp, no, o2 in self._live_trace])

    # -- the campaign, above the lane ----------------------------------- #
    def _build_header(self):
        header = QWidget()
        row = QHBoxLayout(header)
        row.setContentsMargins(24, 12, 16, 10)
        row.setSpacing(8)
        self.summary = note("")
        row.addWidget(self.summary, 1)
        self.new_button = self._button("New experiment", self._new, row, compact=True)
        self.open_button = self._button("Open…", self._open, row, compact=True)
        self.import_trials_button = self._button(
            "Import earlier tests…", self._import_trials, row, compact=True)
        self.import_trials_button.setToolTip(
            "Copy the completed tests of earlier campaign files into this campaign as training "
            "data. Tests outside this campaign's limits or recorded with different fixed "
            "settings are skipped. Sends no commands.")
        self.initial_tests_button = self._button(
            "Import initial tests", self._import_initial_tests, row, compact=True)
        self.initial_tests_button.setToolTip(
            "Import every test folder copied into this campaign's 'initial tests' folder, with the "
            "same checks as Import earlier tests. Sends no commands.")
        self.folder_button = self._button("Open folder", self._open_folder, row, compact=True)
        self.folder_button.setToolTip(
            "Open the campaign folder: one folder per test with raw.csv, processed.csv, "
            "flow_log.csv and test.json, and the 'initial tests' folder.")
        return header

    # -- the lane: what the campaign is, then every test in order -------- #
    def _build_lane(self):
        self.lane_scroll = QScrollArea()
        self.lane_scroll.setWidgetResizable(True)
        self.lane_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.lane_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lane_scroll.viewport().setAutoFillBackground(False)
        outer = QWidget()
        centred = QHBoxLayout(outer)
        centred.setContentsMargins(24, 20, 24, 12)
        lane = QWidget()
        lane.setMaximumWidth(theme.scale(LANE_WIDTH))
        centred.addStretch(1)
        centred.addWidget(lane, 100)
        centred.addStretch(1)
        column = QVBoxLayout(lane)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.intro_title = label("", color=theme.TEXT_BRIGHT, size=15, bold=True)
        column.addWidget(self.intro_title)
        column.addSpacing(4)
        self.intro_text = note("")
        column.addWidget(self.intro_text)
        column.addSpacing(8)
        self.facts = QLabel("")
        self.facts.setWordWrap(True)
        self.facts.setTextFormat(Qt.TextFormat.RichText)
        column.addWidget(self.facts)
        column.addSpacing(6)
        self.plan_status = note("")
        self.plan_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(self.plan_status)
        column.addSpacing(12)
        column.addWidget(divider())
        column.addSpacing(16)
        self.trials_box = QVBoxLayout()
        self.trials_box.setSpacing(0)
        column.addLayout(self.trials_box)
        self.empty_note = note("No tests yet. Suggest next test proposes the first one.")
        column.addWidget(self.empty_note)
        column.addWidget(self._build_current())
        column.addStretch(1)
        self.lane_scroll.setWidget(outer)
        return self.lane_scroll

    def _section(self, title, layout):
        heading = QLabel(title)
        heading.setObjectName("SectionLabel")
        layout.addWidget(heading)

    def _build_current(self):
        """The test in hand: its point, its measurement window, the pressure
        record and the result.  One entry, kept and refilled, because it holds
        what the operator is typing."""
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.current_title = label("", color=theme.TEXT_BRIGHT, size=10, bold=True)
        self.current_method = label("", color=theme.TEXT_MUTED, size=9)
        head.addWidget(self.current_title)
        head.addWidget(self.current_method)
        head.addStretch(1)
        column.addLayout(head)
        sheet = _Sheet()
        layout = QVBoxLayout(sheet)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)
        self.current_point = QVBoxLayout()
        layout.addLayout(self.current_point)
        # The flows the operator sets next, a row each as in the sidebar.
        self.current_targets = QWidget()
        targets = QVBoxLayout(self.current_targets)
        targets.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.current_targets)

        layout.addWidget(divider())
        self._section("Measurement window", layout)
        self.window_label = note("No measurement window saved.")
        layout.addWidget(self.window_label)
        self.capture_timeline = _CaptureTimeline()
        layout.addWidget(self.capture_timeline)
        # What the window recorded outside tolerance. It is kept, not discarded.
        self.deviation_label = label("", color=theme.WARN, size=9)
        self.deviation_label.setWordWrap(True)
        self.deviation_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.deviation_label.hide()
        layout.addWidget(self.deviation_label)
        line = QHBoxLayout()
        self.finish_button = self._button("Finish window", self.controller.finish_window, line, compact=True)
        self.cancel_button = self._button("Discard window", self.controller.cancel_window, line, compact=True)
        line.addStretch(1)
        layout.addLayout(line)

        layout.addWidget(divider())
        self._section("Pressure record", layout)
        self.pressure_label = _plain_note("No pressure summary attached.", selectable=True)
        self.photo_label = _plain_note("", selectable=True)
        self.labview_ids = _plain_note("", selectable=True)
        self.labview_ids.hide()
        self.tdms_source_label = _plain_note("TDMS source not configured.", selectable=True)
        self.labview_status = _plain_note("Arm LabVIEW, then use LabVIEW's existing log/stop controls.")
        for widget in (self.pressure_label, self.photo_label, self.labview_ids,
                       self.tdms_source_label, self.labview_status):
            layout.addWidget(widget)
        line = QHBoxLayout()
        self.disarm_button = self._button("Disarm", lambda: self.controller.disarm_labview(), line, compact=True)
        self.disarm_button.setToolTip("Disable new LabVIEW start triggers. An active measurement continues; use Discard window to cancel it.")
        self.tdms_source_button = self._button("TDMS source…", self._configure_tdms, line, compact=True)
        self.pressure_import_button = self._button("Choose TDMS file…", self._import_tdms, line, compact=True)
        self.labview_export_button = self._button("Export LabVIEW request…", self._export_labview, line, compact=True)
        self.labview_export_button.hide()
        line.addStretch(1)
        layout.addLayout(line)

        layout.addWidget(divider())
        self._section("Result", layout)
        form = QFormLayout()
        self.inputs = {}
        for key, title, placeholder in (
            ("no", "Raw dry NO (ppm)", "Window average, 0–5000"),
            ("o2", "Dry O2 (vol%)", f"Same window, below {O2_CORRECTION_AIR_PERCENT:g}"),
            ("sem", "NO standard error (ppm)", "Optional; blank = unknown"),
            ("notes", "Notes", "Calibration, observations, limitations"),
        ):
            entry = QLineEdit(str(self.controller.draft.get(key, "")))
            entry.setPlaceholderText(placeholder)
            entry.setAccessibleName(title)
            entry.textChanged.connect(lambda value, name=key: self.controller.draft.update({name: value}))
            form.addRow(title, entry)
            self.inputs[key] = entry
        layout.addLayout(form)
        self.basis = QCheckBox("Uncorrected dry averages from this saved window")
        layout.addWidget(self.basis)
        layout.addWidget(note("Unknown noise is fitted by the model. Optional SEM covers NO only; "
                              "O2 uncertainty and calibration bias are not propagated. Live samples "
                              "may be autocorrelated, so their SD is recorded but not treated as SEM."))
        line = QHBoxLayout()
        self.save_button = self._button("Save result", self._save, line, compact=True)
        self.redo_button = self._button("Redo window", self._redo, line, compact=True)
        self.redo_button.setToolTip(
            "Drop this test's saved window and measure the same test again. The test keeps its "
            "number and its flows. Files already written stay on disk.")
        self.invalid_button = self._button("Mark test invalid…", self._invalid, line, compact=True)
        line.addStretch(1)
        layout.addLayout(line)
        column.addWidget(sheet)
        self.current_item = _TimelineItem(holder, "run", last=True)
        return self.current_item

    # -- the bar under the lane: the next action ------------------------- #
    def _build_composer(self):
        sheet = _Sheet()
        sheet.setMaximumWidth(theme.scale(LANE_WIDTH))
        box = QVBoxLayout(sheet)
        box.setContentsMargins(14, 11, 12, 11)
        box.setSpacing(9)
        self.candidate = QLabel("No pending test.")
        self.candidate.setWordWrap(True)
        self.candidate.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.candidate)
        checks = QHBoxLayout()
        checks.setSpacing(theme.scale(18))
        self.settled = QCheckBox("Flows settled")
        self.settled.setToolTip("The burner and all flows are settled, with the pilot and every line "
                                "outside this test at zero; the analyser is settled or a calibrated "
                                "delay is available.")
        self.labview = QCheckBox("LabVIEW trigger")
        self.labview.setToolTip(
            "Ticked: the button arms this test, and LabVIEW's log and stop commands start and end "
            "its window, so the pressure recording covers the same interval. Unticked: the button "
            "starts a window by hand, with no pressure recording.")
        self.labview.setChecked(bool(getattr(self.controller, "labview_mode", True)))
        self.labview.toggled.connect(self._labview_toggled)
        self.live = QCheckBox("Live MEXA capture")
        self.live.setToolTip(
            "Capture NO/O2 automatically from the MEXA network link. Connect in the NO Analyser tab "
            "with receiver logging enabled. Live capture requires validated, uncorrected dry readings, "
            "with no gaps or alarms. Simulation is excluded.")
        self.live.setChecked(self.controller.live_mode)
        self.live.toggled.connect(lambda checked: setattr(self.controller, "live_mode", checked))
        self.photo = QCheckBox("Burner photo")
        self.photo.setToolTip(
            "Take one burner photo as each measurement window starts, and keep it with the test. "
            "Connect and select a camera on the Camera tab first. A photo that cannot be taken "
            "is reported and skipped; it never stops the window.")
        self.photo.setChecked(bool(getattr(self.controller, "photo_mode", False)))
        self.photo.setEnabled(bool(getattr(self.controller, "photo_available", False)))
        self.photo.toggled.connect(lambda checked: setattr(self.controller, "photo_mode", checked))
        for check in (self.settled, self.labview, self.live, self.photo):
            checks.addWidget(check)
        checks.addStretch(1)
        box.addLayout(checks)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.extend_count = QSpinBox()
        self.extend_count.setRange(1, MAX_TRIALS)
        self.extend_count.setValue(5)
        self.extend_count.setAccessibleName("Tests to add to the plan")
        self.extend_count.setToolTip("Completed tests to add to the plan. Does not change any flow.")
        self.extend_count.setFixedWidth(theme.scale(66))
        actions.addWidget(self.extend_count)
        self.extend_button = self._button(
            "Extend plan", lambda: self.controller.extend_plan(self.extend_count.value()), actions,
            compact=True)
        actions.addStretch(1)
        self.load_button = self._button("Load target fields", self.controller.prepare_targets, actions,
                                        compact=True)
        self.load_button.setToolTip(
            "Fill the controller fields on the Operation page with this test's flows. Does not send "
            "commands: review the fields there, then apply through the existing controls.")
        # Arms the LabVIEW trigger or starts a window by hand: see ``_start``.
        self.start_button = self._button("Arm LabVIEW", self._start, actions, compact=True)
        self.ask_button = self._button("Suggest next test", self.controller.ask, actions, compact=True)
        box.addLayout(actions)
        box.addWidget(note("Suggestions fill the target fields only. No flow command is sent."))
        return sheet

    def _mark_next(self, button):
        """Draw the one button that moves the test on in the accent colour."""
        for candidate in (self.new_button, self.ask_button, self.start_button, self.save_button):
            set_variant(candidate, "accent" if candidate is button else None)

    def _trial_entry(self, experiment, trial, best):
        """One finished test as an entry on the lane."""
        config = experiment.config
        completed = trial["status"] == "completed"
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label(f"Test {trial['number']:02d}", color=theme.TEXT_BRIGHT, size=10, bold=True))
        origin = trial.get("imported_from")
        head.addWidget(label(trial["method"] + (f"  ·  from {origin['file']}" if origin else ""),
                             color=theme.TEXT_MUTED, size=9))
        head.addStretch(1)
        result = trial.get("result") or {}
        head.addWidget(label(_clock(result.get("recorded_at") or trial.get("created_at")),
                             color=theme.TEXT_DIM, size=8, monospace=True))
        column.addLayout(head)
        sheet = _Sheet()
        body = QVBoxLayout(sheet)
        body.setContentsMargins(14, 11, 14, 12)
        body.setSpacing(8)
        # A test with a saved window shows the condition the meters recorded,
        # which is the point the model is fitted on, over the one asked for.
        window = trial.get("window")
        measured = measured_values(config, window, trial["point"]) if window else None
        if measured:
            body.addWidget(label("Measured over the window", color=theme.TEXT_MUTED, size=8))
        body.addWidget(_value_grid(measured or point_values(config, trial["point"])))
        flows = [targets_text(config, trial["point"])]
        if measured and measured_flows_text(window):
            flows.append(measured_flows_text(window))
        for text in flows:
            line = label(text, color=theme.TEXT_MUTED, size=8, monospace=True)
            line.setWordWrap(True)
            body.addWidget(line)
        if measured:
            for sentence in campaign_departures(window, config):
                line = label(sentence, color=theme.WARN, size=8)
                line.setWordWrap(True)
                body.addWidget(line)
        if window:
            mexa = window.get("mexa")
            line = QHBoxLayout()
            line.addWidget(label(
                "Window saved" + (f"  ·  {window['duration_s']:.1f} s" if 'duration_s' in window else "")
                + (f"  ·  MEXA {mexa['samples']} samples" if mexa else "  ·  manual entry"),
                color=theme.TEXT_MUTED, size=9))
            line.addStretch(1)
            if completed and 'no_ppm' in result and 'o2_percent' in result:
                line.addWidget(label(f"NO {result['no_ppm']:.4g} ppm raw  ·  O2 {result['o2_percent']:.4g} %",
                                     color=theme.TEXT_MUTED, size=8, monospace=True))
            body.addLayout(line)
        pressure = trial.get("pressure")
        pairs = _dual_transducers(pressure)
        if pairs:
            values = [(item["label"], _transducer_metric(item, HISTORY_PRESSURE_METRIC)) for item in pairs]
            text = "  ·  ".join(f"{name} {value:.4g} Pa" for name, value in values if value is not None)
        elif pressure and HISTORY_PRESSURE_METRIC in pressure:
            text = f"{pressure[HISTORY_PRESSURE_METRIC]:.4g} Pa"
        else:
            text = ""
        if text:
            body.addWidget(label("Pressure RMS  ·  " + text, color=theme.TEXT_MUTED, size=9))
        elif trial.get("pressure_recording"):
            body.addWidget(label("Pressure recording  ·  " + Path(trial["pressure_recording"]["path"]).name
                                 + ", not read yet", color=theme.TEXT_MUTED, size=9))
        photo = trial.get("photo")
        if photo:
            taken = label("Burner photo  ·  " + Path(photo["path"]).name,
                          color=theme.TEXT_MUTED, size=9)
            taken.setToolTip(photo["path"])
            taken.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            body.addWidget(taken)
        body.addWidget(divider())
        if completed:
            line = QHBoxLayout()
            line.setSpacing(10)
            line.addWidget(label(f"{result['corrected_no']:.1f}", color=theme.TEXT_BRIGHT, size=14,
                                 bold=True, monospace=True))
            line.addWidget(label(f"ppm NO, dry, corrected to {config.reference_o2:g} % O2",
                                 color=theme.TEXT_MUTED, size=9))
            line.addStretch(1)
            if best:
                line.addWidget(label("lowest so far", color=theme.OK, size=9, bold=True))
            body.addLayout(line)
        else:
            reason = str(trial.get("reason") or "").strip()
            body.addWidget(label("Marked invalid" + (f"  ·  {reason}" if reason else ""),
                                 color=theme.TEXT_DIM, size=9))
        column.addWidget(sheet)
        return _TimelineItem(holder, "best" if best else "done" if completed else "invalid")

    def _refresh_lane(self, experiment, pending, window, capturing):
        """Bring the lane in line with the campaign: what it is, one entry per
        finished test, and the test in hand."""
        if experiment is None:
            self.intro_title.setText("No campaign open")
            self.intro_text.setText("Create a campaign with New experiment, or open a saved one. "
                                    "Each test then appears here in the order it was run.")
            self.facts.setText("")
        else:
            config = experiment.config
            planned = experiment.planned_tests
            self.intro_title.setText(f"Lowest NO at {config.reference_o2:g} % O2, pilot off")
            self.intro_text.setText(
                "The optimiser proposes an operating point. Load its target fields, send the flows "
                "from the Operation page, and one measurement window gives one corrected NO value "
                "for the test.")
            facts = [("Variables", ", ".join(MAP_VARIABLES[name][0] for name in config.variable_names)),
                     ("Initial points", f"{config.initial_points}"),
                     ("Plan", "open" if planned is None else f"{planned} tests"),
                     ("Window", f"{config.window_seconds:g} s")]
            self.facts.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(
                f'<span style="color:{theme.TEXT_DIM}">{caption}</span>&nbsp;'
                f'<span style="color:{theme.TEXT}">{value}</span>' for caption, value in facts))
        trials = [t for t in (experiment.trials if experiment else []) if t["status"] != "pending"]
        completed = [t for t in trials if t["status"] == "completed"]
        best_id = min(completed, key=lambda t: t["result"]["corrected_no"])["id"] if completed else None
        keep = {t["id"] for t in trials}
        for trial_id in [key for key in self._entries if key not in keep]:
            entry = self._entries.pop(trial_id)[1]
            self.trials_box.removeWidget(entry)
            self._discard(entry)
        for index, trial in enumerate(trials):
            drawn_from = (trial["status"], trial["id"] == best_id, bool(trial.get("pressure")))
            known = self._entries.get(trial["id"])
            if known is None or known[0] != drawn_from:
                entry = self._trial_entry(experiment, trial, trial["id"] == best_id)
                if known is None:
                    self.trials_box.insertWidget(index, entry)
                else:
                    self.trials_box.replaceWidget(known[1], entry)
                    self._discard(known[1])
                self._entries[trial["id"]] = (drawn_from, entry)
            entry = self._entries[trial["id"]][1]
            entry.set_state(entry.state, index == len(trials) - 1 and not pending)
        self.empty_note.setVisible(bool(experiment) and not trials and not pending)
        self.current_item.setVisible(bool(pending))
        if pending and pending["id"] != self._shown_pending:
            while self.current_point.count():
                self._discard(self.current_point.takeAt(0).widget())
            self.current_point.addWidget(
                _value_grid(point_values(experiment.config, pending["point"]), size=13))
            self.current_title.setText(f"Test {pending['number']:02d}")
            self.current_method.setText(pending["method"])
            targets = self.current_targets.layout()
            while targets.count():
                self._discard(targets.takeAt(0).widget())
            targets.addWidget(target_rows(experiment.config, pending["point"]))
        self._shown_pending = pending["id"] if pending else None
        self._mark_next(self.new_button if experiment is None else
                        self.ask_button if not pending else
                        self.save_button if window else
                        None if capturing else self.start_button)
        state = (len(trials), self._shown_pending)
        if state != self._lane_state:
            self._lane_state = state
            QTimer.singleShot(60, self._show_latest)

    def _show_latest(self):
        """Scroll to the newest entry: the head of the test in hand, or the end
        of the lane when there is none."""
        bar = self.lane_scroll.verticalScrollBar()
        if self.current_item.isVisibleTo(self):
            top = self.current_item.mapTo(self.lane_scroll.widget(), QPoint(0, 0)).y()
            bar.setValue(min(bar.maximum(), max(0, top - 12)))
        else:
            bar.setValue(bar.maximum())

    def _section_label(self, text):
        return label(text, color=theme.TEXT_BRIGHT, size=9, bold=True)

    def _build_model(self):
        """What the model has learned: its fit along one variable, and the
        lowest NO against the number of tests."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(8)
        self.model_stats = QVBoxLayout()
        self.model_stats.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self.model_stats)
        row = QHBoxLayout()
        row.addWidget(self._section_label("Model of corrected NO"))
        row.addStretch(1)
        row.addWidget(label("along", color=theme.TEXT_DIM, size=8))
        self.model_axis = QComboBox()
        self.model_axis.setAccessibleName("Variable the model is drawn along")
        self.model_axis.currentIndexChanged.connect(lambda _index: self._refresh_model())
        row.addWidget(self.model_axis)
        layout.addLayout(row)
        self.model_plot = style_plot(pg.PlotWidget(), 220)
        axis_label(self.model_plot, "left", "NO", "ppm")
        line = QColor(theme.ACCENT_LINE)
        wash = QColor(line)
        wash.setAlpha(58)
        # Two bands: the darker one is how well the mean is known, the paler
        # one adds the fitted test-to-test noise, so it is where one more test
        # at that point is expected to read.
        faint = QColor(line)
        faint.setAlpha(26)
        # Curve items, not data items: a data item drawn without a pen keeps
        # no path, and the fill between two of them is then empty.
        unseen = pg.mkPen(QColor(0, 0, 0, 0))
        self._band_low, self._band_high, self._wide_low, self._wide_high = (
            pg.PlotCurveItem(pen=unseen) for _edge in range(4))
        self._band = pg.FillBetweenItem(self._band_low, self._band_high, brush=pg.mkBrush(wash))
        self._wide = pg.FillBetweenItem(self._wide_low, self._wide_high, brush=pg.mkBrush(faint))
        for item in (self._wide_low, self._wide_high, self._wide):
            self.model_plot.addItem(item)
            item.setZValue(-30)
        self._mean = pg.PlotDataItem(pen=pg.mkPen(line, width=2))
        self._tests = pg.ScatterPlotItem(size=7, pen=pg.mkPen(None), brush=pg.mkBrush(theme.TEXT_BRIGHT))
        self._lowest = pg.ScatterPlotItem(size=10, pen=pg.mkPen(None), brush=pg.mkBrush(theme.OK))
        self._next = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(
            theme.TEXT_MUTED, width=1, style=Qt.PenStyle.DashLine))
        for item in (self._band_low, self._band_high, self._band, self._mean, self._next,
                     self._tests, self._lowest):
            self.model_plot.addItem(item)
        for depth, item in enumerate((self._band_low, self._band_high, self._band, self._mean,
                                      self._next, self._tests, self._lowest)):
            item.setZValue(-20 + 5 * depth)
        self._next.hide()
        layout.addWidget(self.model_plot)
        self.model_note = note("")
        layout.addWidget(self.model_note)
        layout.addWidget(divider())
        layout.addWidget(self._section_label("Lowest NO against tests"))
        self.plot = style_plot(pg.PlotWidget(), 170)
        axis_label(self.plot, "left", "NO", "ppm")
        axis_label(self.plot, "bottom", "Test number")
        layout.addWidget(self.plot)
        layout.addWidget(note("Points are the tests. The green line is the lowest value "
                              "measured up to each test."))
        layout.addStretch(1)
        self._add_tab(page, "Model")

    def _build_history(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(8)
        self.best_label = note("No completed tests.")
        layout.addWidget(self.best_label)
        self.history = QListWidget()
        self.history.setObjectName("CompactList")
        self.history.setFixedHeight(theme.scale(190))
        self.history.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.currentItemChanged.connect(self._selection)
        layout.addWidget(self.history)
        line = QHBoxLayout()
        self.repeat_button = self._button("Repeat selected", self._repeat, line)
        self.export_button = self._button("Export CSV…", self._export, line)
        layout.addLayout(line)
        layout.addWidget(note("Lowest observed value is provisional. Repeat promising points and "
                              "reference conditions; this does not prove a global minimum."))
        self.outcome_plot = style_plot(pg.PlotWidget(), 190)
        self.outcome_plot.setLabel("bottom", "Corrected dry NO", units="ppm")
        self.outcome_plot.setLabel("left", "Pressure RMS", units="Pa")
        self.outcome_plot.setTitle("Observed outcomes", color=theme.TEXT_MUTED,
                                   size=f"{theme.font_pt(9)}pt")
        self.outcome_plot.addLegend()
        layout.addWidget(self.outcome_plot)
        layout.addStretch(1)
        self._add_tab(page, "History")

    # -- the model view --------------------------------------------------- #
    def _model_request(self):
        """What the slice is to be fitted from and drawn along, or ``None``
        when there are too few tests to fit anything."""
        from ..domain.response_maps import MIN_SLICE_TESTS
        experiment = self.controller.experiment
        if experiment is None:
            return None
        config = experiment.config
        names = config.variable_names
        name = self.model_axis.currentData()
        completed = [t for t in experiment.trials if t["status"] == "completed"]
        if len(completed) < MIN_SLICE_TESTS or name not in names:
            return None
        index = names.index(name)
        bounds = np.asarray(config.bounds, dtype=float)
        observed = [config.observed_vector(t["window"]) for t in completed]
        lowest = min(range(len(completed)), key=lambda i: completed[i]["result"]["corrected_no"])
        pending = experiment.pending
        if pending:
            fixed, origin = pending["point"], f"suggested test {pending['number']}"
        else:
            fixed = observed[lowest]
            origin = f"test {completed[lowest]['number']}, the lowest so far"
        fixed = np.clip(np.asarray(fixed, dtype=float), bounds[:, 0], bounds[:, 1])
        x = np.linspace(bounds[index, 0], bounds[index, 1], SLICE_POINTS)
        points = np.tile(fixed, (SLICE_POINTS, 1))
        points[:, index] = x
        signature = (str(experiment.path), name, pending["id"] if pending else None,
                     tuple((t["id"], t["result"]["corrected_no"], t["result"].get("corrected_sem"))
                           for t in completed))
        context = {
            "signature": signature, "name": name, "x": x, "fixed": fixed.tolist(),
            "origin": origin, "names": names, "initial_points": config.initial_points,
            "tests": [(vector[index], t["result"]["corrected_no"])
                      for vector, t in zip(observed, completed)],
            "lowest": lowest,
            "next": float(pending["point"][index]) if pending else None,
        }
        return config, experiment.trials, points, context

    def _clear_model(self, text):
        self._model_drawn = None
        for item in (self._band_low, self._band_high, self._wide_low, self._wide_high,
                     self._mean):
            item.setData(np.empty(0), np.empty(0))
        self._tests.setData([], [])
        self._lowest.setData([], [])
        self._next.hide()
        self.model_note.setText(text)

    def _refresh_model(self):
        """Fit the slice again when the tests it is drawn from have changed.

        The fit runs in the background and only while the chart is showing,
        so a campaign that is being run from another view costs nothing here.
        """
        request = self._model_request()
        if request is None:
            experiment = self.controller.experiment
            self._clear_model("" if experiment is None else
                              "The fit is drawn from the second completed test on.")
            return
        signature = request[3]["signature"]
        if signature in (self._model_drawn, self._model_asked):
            return
        if not self.model_plot.isVisible() or self.model_worker is not None:
            return      # shown or finished later, and asked again then
        self._model_asked = signature
        self.model_worker = SliceWorker(*request)
        self.model_worker.succeeded.connect(self._draw_model)
        self.model_worker.failed.connect(self._clear_model)
        self.model_worker.finished.connect(self._model_finished)
        self.model_worker.start()

    def _model_finished(self):
        self.model_worker = None
        self._refresh_model()

    def _draw_model(self, payload):
        result, context = payload
        current = self._model_request()
        if current is None or current[3]["signature"] != context["signature"]:
            return      # the campaign moved on while this was being fitted
        self._model_drawn = context["signature"]
        title, unit, factor = MAP_VARIABLES[context["name"]]
        x = np.asarray(context["x"]) * factor
        mean, sd = np.asarray(result["mean"]), np.asarray(result["sd"])
        self._mean.setData(x, mean)
        self._band_low.setData(x, mean - BAND_SIGMAS * sd)
        self._band_high.setData(x, mean + BAND_SIGMAS * sd)
        spread = BAND_SIGMAS * np.sqrt(sd ** 2 + result["noise_sd"] ** 2)
        self._wide_low.setData(x, mean - spread)
        self._wide_high.setData(x, mean + spread)
        tests = context["tests"]
        self._tests.setData([value * factor for value, _no in tests], [no for _value, no in tests])
        value, no = tests[context["lowest"]]
        self._lowest.setData([value * factor], [no])
        if context["next"] is None:
            self._next.hide()
        else:
            self._next.setValue(context["next"] * factor)
            self._next.show()
        axis_label(self.model_plot, "bottom", title, unit)
        # Set rather than left to autorange, which counts the empty origin of
        # the filled bands and draws every chart from zero.
        low = min(float((mean - spread).min()), min(no for _value, no in tests))
        high = max(float((mean + spread).max()), max(no for _value, no in tests))
        margin = max(.06 * (high - low), .5)
        self.model_plot.setXRange(float(x[0]), float(x[-1]), padding=.02)
        self.model_plot.setYRange(low - margin, high + margin, padding=0)
        others = []
        for name, fixed in zip(context["names"], context["fixed"]):
            if name != context["name"]:
                other, other_unit, scale = MAP_VARIABLES[name]
                others.append(f"{other} {fixed * scale:.4g} {other_unit}".strip())
        text = (f"Line: the model's mean. Darker band: ±{BAND_SIGMAS} standard deviations of "
                f"that mean. Paler band: the same with the fitted test-to-test noise of "
                f"{result['noise_sd']:.3g} ppm added, where one more test is expected to read. "
                f"Fitted from {result['tests']} tests.")
        if others:
            text += f"\nOther variables fixed at {context['origin']}: " + "; ".join(others) + "."
        text += ("\nPoints are every completed test, the green one the lowest. Tests away "
                 "from this slice need not lie on the line."
                 + (" The dashed line is the suggested test." if context["next"] is not None else ""))
        if result["tests"] < context["initial_points"]:
            text += (f"\nThe search does not use this fit until the {context['initial_points']} "
                     "initial tests are complete.")
        self.model_note.setText(text)

    def showEvent(self, event):
        super().showEvent(event)
        if self._dirty:
            self.refresh()
        self._refresh_live()
        QTimer.singleShot(0, self._refresh_model)

    def _build_maps(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(note(
            "Maps are fitted from the completed tests after the fact and never influence which "
            "test is suggested. The NO map uses every completed test; the pressure maps use the "
            "tests that have a pressure result. Tests cluster where NO is low, so expect large "
            "uncertainty elsewhere.\n"
            "Operating-space slices: select two variables. Other variables are fixed to the "
            "selected completed test's measured condition, or to their bounds midpoint. "
            "Colours show predicted responses; uncertainty shows latent standard deviation. "
            "Blank cells exceed configured bounds or flow ceilings. These maps do not "
            "establish a safe operating region."))
        row = QHBoxLayout()
        self.map_x, self.map_y = QComboBox(), QComboBox()
        self.map_x.setAccessibleName("Map horizontal variable")
        self.map_y.setAccessibleName("Map vertical variable")
        row.addWidget(QLabel("Horizontal"))
        row.addWidget(self.map_x)
        row.addWidget(QLabel("Vertical"))
        row.addWidget(self.map_y)
        layout.addLayout(row)
        self.map_x.currentIndexChanged.connect(self._map_axes_changed)
        self.map_y.currentIndexChanged.connect(self._map_axes_changed)
        self.map_metric = QComboBox()
        self.map_metric.setAccessibleName("Pressure response to map")
        for key, label in PRESSURE_LABELS.items():
            self.map_metric.addItem(label + f" ({PRESSURE_UNITS[key]})", key)
        self.map_metric.setToolTip(
            "Response mapped for each pressure transducer. RMS is the mean-removed "
            "broadband RMS of the whole recording.")
        self.map_metric.currentIndexChanged.connect(self._map_metric_changed)
        row = QHBoxLayout()
        row.addWidget(QLabel("Pressure response"))
        row.addWidget(self.map_metric, 1)
        layout.addLayout(row)
        self.map_slice_label = _plain_note("")
        layout.addWidget(self.map_slice_label)
        # On a row of its own, so the tab needs no more width than before.
        row = QHBoxLayout()
        self.read_pressure_button = self._button(
            "Read pressure recordings", lambda: self.controller.read_pressure_recordings(), row)
        self.read_pressure_button.setToolTip(
            "Read the TDMS recording of every saved test that has no pressure result yet, and "
            "attach the RMS and the dominant spectral amplitude and frequency to each test. "
            "Runs in the background and sends no flow command.")
        row.addStretch(1)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.map_refresh_button = self._button("Refresh maps", self._refresh_maps, row)
        self.map_uncertainty = QCheckBox("Show uncertainty (latent SD)")
        self.map_uncertainty.toggled.connect(self._draw_maps)
        row.addWidget(self.map_uncertainty)
        layout.addLayout(row)
        self.map_plots, self.map_images, self.map_colours = [], [], []
        # NO, up to two transducers, the larger of the two, and derived thermal input.
        for title, unit in (("Corrected dry NO", "ppm"), ("Pressure", "Pa"), ("Pressure", "Pa"),
                            ("Pressure", "Pa"), ("Thermal input", "kW")):
            plot = style_plot(pg.PlotWidget(), 240)
            plot.setTitle(title, color=theme.TEXT_MUTED, size=f"{theme.font_pt(9)}pt")
            image = pg.ImageItem(axisOrder="row-major")
            plot.addItem(image)
            colours = pg.ColorBarItem(values=(0, 1), colorMap=pg.colormap.get("viridis"),
                                      label=unit, interactive=False)
            colours.setImageItem(image, insert_in=plot.getPlotItem())
            layout.addWidget(plot)
            self.map_plots.append(plot)
            self.map_images.append(image)
            self.map_colours.append(colours)
        self.map_status = note("Complete the initial design to view operating-space slices.")
        layout.addWidget(self.map_status)
        self._add_tab(page, "Maps")

    def _map_axes_changed(self, *_args):
        if self.map_x.count() < 2:
            return
        if self.map_x.currentData() == self.map_y.currentData():
            other = self.map_y if self.sender() is self.map_x else self.map_x
            other.blockSignals(True)
            other.setCurrentIndex((other.currentIndex() + 1) % other.count())
            other.blockSignals(False)
        self._invalidate_maps()
        self._update_slice_label()

    def _map_metric_changed(self, *_args):
        if self._map_result is not None:
            self._invalidate_maps()

    def _slice(self):
        experiment = self.controller.experiment
        if experiment is None:
            return None
        item = self.history.currentItem()
        trial = next((t for t in experiment.trials if item
                      and t["id"] == item.data(Qt.ItemDataRole.UserRole)
                      and t["status"] == "completed"), None)
        fixed = (experiment.config.observed_vector(trial["window"]) if trial else
                 [sum(pair) / 2 for pair in experiment.config.bounds])
        origin = f"measured test {trial['number']}" if trial else "bounds midpoints"
        return fixed, origin

    def _update_slice_label(self):
        selected = self._slice()
        if selected is None:
            self.map_slice_label.setText("")
            return
        fixed, origin = selected
        config = self.controller.experiment.config
        axes = (self.map_x.currentData(), self.map_y.currentData())
        values = []
        for name, value in zip(config.variable_names, fixed):
            if name not in axes:
                label, unit, scale = MAP_VARIABLES[name]
                values.append(f"{label} = {value * scale:.5g} {unit}".strip())
        self.map_slice_label.setText(f"Fixed at {origin}: " + "; ".join(values))

    def _invalidate_maps(self):
        self._map_result = None
        for image in self.map_images:
            image.clear()
        self.map_status.setText("Slice changed. Refresh maps to calculate this slice.")

    def _refresh_maps(self):
        experiment = self.controller.experiment
        if experiment is None or self.map_worker is not None:
            return
        config = experiment.config
        names = config.variable_names
        x_name, y_name = self.map_x.currentData(), self.map_y.currentData()
        if x_name == y_name or x_name not in names or y_name not in names:
            raise ValueError("Select two different active variables.")
        fixed, origin = self._slice()
        xi, yi = names.index(x_name), names.index(y_name)
        x = np.linspace(*config.bounds[xi], 20)
        y = np.linspace(*config.bounds[yi], 20)
        xx, yy = np.meshgrid(x, y)
        points = np.tile(fixed, (400, 1))
        points[:, xi], points[:, yi] = xx.ravel(), yy.ravel()
        limits = self.controller.limits()
        if hasattr(config, "targets_batch"):
            feasible = config.targets_batch(points, limits=limits)
        else:
            feasible = []
            for point in points:
                try:
                    targets = config.targets(point)
                    feasible.append(all(targets.get(role, 0) <= ceiling
                                        for role, ceiling in limits.items()))
                except ValueError:
                    feasible.append(False)
            feasible = np.asarray(feasible, dtype=bool)
        if not feasible.any():
            raise ValueError("This fixed slice has no points inside the bounds and current flow ceilings.")
        completed = [t for t in experiment.trials if t["status"] == "completed"]
        measured = [t for t in completed if t.get("pressure")]
        transducers = next((deepcopy(items) for items in map(
            lambda t: _dual_transducers(t["pressure"]), measured) if items), None)
        pressure_note = (
            f"Pressure maps use the {len(measured)} of {len(completed)} completed tests that "
            "have a pressure result." if len(measured) >= config.initial_points else
            f"No pressure maps: {len(measured)} of {len(completed)} completed tests have a "
            f"pressure result and {config.initial_points} are needed.")
        context = {"signature": self._current_map_signature(), "x": x, "y": y,
                   "x_name": x_name, "y_name": y_name,
                   "feasible": feasible,
                   "metric": self.map_metric.currentData(),
                   "transducers": transducers,
                   "slice_label": self.map_slice_label.text(),
                   "pressure_note": pressure_note}
        self.map_worker = MappingWorker(config, experiment.trials, points, context)
        self.map_worker.succeeded.connect(self._maps_ready)
        self.map_worker.failed.connect(self.map_status.setText)
        self.map_worker.finished.connect(self._maps_finished)
        self.map_refresh_button.setEnabled(False)
        self.map_status.setText("Calculating 20 × 20 response maps in the background…")
        self.map_worker.start()

    @staticmethod
    def _trials_fingerprint(experiment):
        if experiment is None:
            return None
        return (
            id(experiment),
            getattr(experiment, "revision", None),
            tuple(
                (
                    t.get("id"),
                    t.get("number"),
                    t.get("status"),
                    tuple(t.get("point", ())),
                    (t.get("result") or {}).get("corrected_no"),
                    (t.get("result") or {}).get("corrected_sem"),
                    (t.get("pressure") or {}).get(HISTORY_PRESSURE_METRIC),
                    tuple(
                        (item.get("label"), _transducer_metric(item, HISTORY_PRESSURE_METRIC))
                        for item in (_dual_transducers(t.get("pressure")) or ())
                    ),
                    bool(t.get("pressure_recording")),
                    bool(t.get("imported_from")),
                )
                for t in experiment.trials
            ),
        )

    def _current_map_signature(self):
        experiment = self.controller.experiment
        if experiment is None:
            return None
        fixed, _origin = self._slice()
        return (str(experiment.path), self._trials_fingerprint(experiment),
                self.map_x.currentData(), self.map_y.currentData(),
                tuple(fixed), tuple(sorted(self.controller.limits().items())),
                self.map_metric.currentData())

    def _maps_ready(self, payload):
        result, context = payload
        if context["signature"] != self._current_map_signature():
            self.map_status.setText("Campaign or slice changed. Refresh maps for current data.")
            return
        self._map_result = payload
        self._draw_maps()
        self.map_status.setText("Predictions on a 20 × 20 slice. " + context["slice_label"]
                                + "\n" + context["pressure_note"])

    def _maps_finished(self):
        self.map_worker = None
        self._update_map_controls()

    def _draw_maps(self, *_args):
        if self._map_result is None:
            return
        result, context = self._map_result
        uncertainty = self.map_uncertainty.isChecked()
        suffix = "sd" if uncertainty else "mean"
        xl, xu, xs = MAP_VARIABLES[context["x_name"]]
        yl, yu, ys = MAP_VARIABLES[context["y_name"]]
        x, y = context["x"] * xs, context["y"] * ys
        dx, dy = x[1] - x[0], y[1] - y[0]
        transducers = context.get("transducers")
        metric_label = PRESSURE_LABELS[context["metric"]]
        metric_unit = PRESSURE_UNITS[context["metric"]]
        # (result key, title, unit, fitted model?) in display order.
        descriptors = [("no", "Corrected dry NO", "ppm", True)]
        if "pressure_1_mean" in result:
            labels = ([item["label"] for item in transducers] if transducers else
                      TdmsSourceDialog.DEFAULT_LABELS)
            descriptors += [(sensor_id, f"{label} · {metric_label}", metric_unit, True)
                            for sensor_id, label in zip(TdmsSourceDialog.TRANSDUCER_IDS, labels)]
            descriptors.append(("pressure_larger",
                                f"Larger of the two transducers · {metric_label}",
                                metric_unit, True))
        elif "pressure_mean" in result:
            descriptors.append(("pressure", metric_label, metric_unit, True))
        if "power_kw_mean" in result:
            descriptors.append(("power_kw", "Thermal input", "kW", False))
        for index, (key, label, unit, modelled) in enumerate(descriptors):
            values = np.asarray(result[f"{key}_{suffix if modelled else 'mean'}"]).reshape(20, 20)
            image, plot = self.map_images[index], self.map_plots[index]
            image.setImage(values, autoLevels=False)
            image.setRect(QRectF(x[0] - dx / 2, y[0] - dy / 2,
                                x[-1] - x[0] + dx, y[-1] - y[0] + dy))
            low, high = float(np.nanmin(values)), float(np.nanmax(values))
            self.map_colours[index].setLevels((low, high if high > low else low + 1e-9))
            self.map_colours[index].getAxis("left").setLabel(unit)
            plot.setLabel("bottom", xl, units=xu or None)
            plot.setLabel("left", yl, units=yu or None)
            title = f"{label} ({unit})"
            plot.setTitle(title + (" — calculated from the flow equations" if not modelled else
                                   " — latent SD" if uncertainty else " — predicted mean"),
                          color=theme.TEXT_MUTED, size=f"{theme.font_pt(9)}pt")
            plot.setRange(xRange=(x[0], x[-1]), yRange=(y[0], y[-1]), padding=0)
        for index, plot in enumerate(self.map_plots):
            plot.setVisible(index < len(descriptors))
            if index >= len(descriptors):
                self.map_images[index].clear()

    def _update_map_controls(self):
        experiment = self.controller.experiment
        if self._map_result is None:
            # Until a slice is calculated only the empty NO plot is shown.
            for index, plot in enumerate(self.map_plots):
                plot.setVisible(index == 0)
        count = sum(t["status"] == "completed" for t in experiment.trials) if experiment else 0
        self.map_refresh_button.setEnabled(bool(experiment and count >= experiment.config.initial_points
                                               and self.map_worker is None and not self.controller.busy))
        controller = self.controller
        waiting = len(controller.pressure_backlog()) if hasattr(controller, "pressure_backlog") else 0
        self.read_pressure_button.setText(
            f"Read pressure recordings ({waiting})" if waiting else "Read pressure recordings")
        self.read_pressure_button.setEnabled(bool(
            waiting and not controller.busy and controller.capture is None
            and controller.settle_wait is None and not controller.response.active))

    def closeEvent(self, event):
        if self.model_worker is not None:
            self.model_worker.requestInterruption()
        if self.map_worker is not None:
            self.map_worker.requestInterruption()
        super().closeEvent(event)

    def _build_response(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(note(
            "1. Settle the rig at one condition and store it as A.\n"
            "2. Settle it at a condition with clearly different NO and store it as B.\n"
            "3. Set the flows back to A and let them settle.\n"
            "4. Press Start. The test records a stable NO baseline at A, commands B itself through "
            "the existing setpoint/ramp rules, then waits for a sustained NO change and a stable "
            "plateau.\n"
            "This measures the combined burner, sample-line and analyser path. An analyser-only "
            "test requires a calibration-gas step at its inlet."))
        grid = QGridLayout()
        self.response_labels = {}
        self.response_store_buttons = {}
        for row, label_name in enumerate(("A", "B")):
            title = QLabel(f"Condition {label_name}")
            title.setObjectName("SectionLabel")
            grid.addWidget(title, row, 0)
            description = note("Not stored.")
            description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(description, row, 1)
            button = QPushButton(f"Store live as {label_name}")
            button.clicked.connect(
                lambda _checked=False, label=label_name: self._run_response(
                    f"Condition {label} was not stored",
                    lambda: self.controller.response.store_condition(label)))
            grid.addWidget(button, row, 2)
            self.response_labels[label_name] = description
            self.response_store_buttons[label_name] = button
        layout.addLayout(grid)
        line = QHBoxLayout()
        self.response_start_button = QPushButton("Start A → B response test")
        self.response_start_button.setProperty("variant", "accent")
        self.response_start_button.clicked.connect(self._start_response)
        self.response_cancel_button = QPushButton("Cancel response test")
        self.response_cancel_button.clicked.connect(
            lambda _checked=False: self.controller.response.cancel())
        line.addWidget(self.response_start_button)
        line.addWidget(self.response_cancel_button)
        layout.addLayout(line)
        self.response_result = note("No completed response calibration.")
        self.response_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.response_result)
        self.response_status = note("")
        self.response_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._response_said(self.controller.response.last_message)
        layout.addWidget(self.response_status)
        self.controller.response.message.connect(self._response_said)
        self.controller.response.progress.connect(self._response_said)
        layout.addWidget(note(
            "For future live optimiser windows, the selected calibration is used as a pre-averaging "
            "delay. Transient readings remain in the receiver audit log but are excluded from the "
            "Bayesian NO/O2 mean."))
        self._build_response_settings(layout)
        layout.addStretch(1)
        self._add_tab(page, "Response time")

    def _build_response_settings(self, layout):
        """The limits that decide when NO has settled at B."""
        heading = QLabel("Settling limits")
        heading.setObjectName("SectionLabel")
        layout.addWidget(heading)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        # Criterion name -> its box and how many of the box's units make one of its own.
        self.response_setting_boxes = {}
        # The two drift boxes share a cell; only the one in the chosen unit is shown.
        for row, name, title, suffix, scale, decimals, step in (
                (0, "stable_drift_rel_amplitude", "Allowed drift", " %", 100, 1, .5),
                (0, "stable_drift_ppm", "Allowed drift", " ppm", 1, 1, .5),
                (1, "stable_window_max_s", "Longest averaging time", " s", 1, 0, 30),
                (2, "stable_confirm_s", "Time it must stay settled", " s", 1, 0, 5)):
            if name != "stable_drift_ppm":
                grid.addWidget(_plain_note(title), row, 0)
            low, high = RESPONSE_SETTING_RANGES[name]
            box = QDoubleSpinBox()
            box.setDecimals(decimals)
            box.setSingleStep(step)
            box.setRange(low * scale, high * scale)
            box.setSuffix(suffix)
            box.setKeyboardTracking(False)
            box.setAccessibleName(f"Response test: {title}")
            box.valueChanged.connect(
                lambda _value, setting=name: self._response_setting_edited(setting))
            grid.addWidget(box, row, 1)
            self.response_setting_boxes[name] = (box, scale)
        self.response_drift_unit = QComboBox()
        self.response_drift_unit.addItem("% of the NO change", "percent")
        self.response_drift_unit.addItem("ppm", "ppm")
        self.response_drift_unit.setAccessibleName("Response test: unit of the allowed drift")
        self.response_drift_unit.currentIndexChanged.connect(self._response_drift_unit_edited)
        grid.addWidget(self.response_drift_unit, 0, 2)
        grid.setColumnStretch(3, 1)
        layout.addLayout(grid)
        line = QHBoxLayout()
        self.response_settings_reset_button = QPushButton("Reset to defaults")
        self.response_settings_reset_button.clicked.connect(
            lambda _checked=False: self._run_response(
                "The limits were not reset", self.controller.response.reset_settings))
        line.addWidget(self.response_settings_reset_button)
        line.addStretch(1)
        layout.addLayout(line)
        layout.addWidget(note(
            "The size of the normal NO fluctuation is measured by the test, so it is not set "
            "here. If the test says NO fluctuates too much, first choose A and B further apart, "
            "then allow a longer averaging time. A larger allowed drift can end the test before "
            "NO has settled and make the delay too short. As a percentage, a drift of 1.5 ppm is "
            "always allowed; in ppm, the limit is exactly the value set. "
            "The limits are kept between sessions, cannot change while a test runs, and are saved "
            "with each test."))
        self._refresh_response_settings(self.controller, self.controller.response.active)

    def _response_setting_edited(self, name):
        box, scale = self.response_setting_boxes[name]
        self._run_response("The limit was not changed", lambda: self.controller.response.set_setting(
            name, box.value() / scale))
        self._refresh_response_settings(self.controller, self.controller.response.active)

    def _response_drift_unit_edited(self, _index):
        self._run_response("The limit was not changed", lambda: self.controller.response.set_setting(
            "stable_drift_unit", self.response_drift_unit.currentData()))
        self._refresh_response_settings(self.controller, self.controller.response.active)

    def _refresh_response_settings(self, c, running):
        """Show the controller's limits without sending them back to it."""
        for name, (box, scale) in self.response_setting_boxes.items():
            value = getattr(c.response.criteria, name) * scale
            if abs(box.value() - value) > 1e-9:
                box.blockSignals(True)
                box.setValue(value)
                box.blockSignals(False)
            box.setEnabled(not running)
        unit = c.response.criteria.stable_drift_unit
        self.response_drift_unit.blockSignals(True)
        self.response_drift_unit.setCurrentIndex(self.response_drift_unit.findData(unit))
        self.response_drift_unit.blockSignals(False)
        self.response_drift_unit.setEnabled(not running)
        self.response_setting_boxes["stable_drift_rel_amplitude"][0].setVisible(unit == "percent")
        self.response_setting_boxes["stable_drift_ppm"][0].setVisible(unit == "ppm")
        self.response_settings_reset_button.setEnabled(not running)

    def _build_tolerances(self):
        """How far each flow meter may sit from its target before it is flagged."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(note(
            "How far each flow meter, and its setpoint, may sit from a test's target. A reading "
            "is within tolerance when it is within the larger of the two limits. A reading "
            "outside is still recorded: the window is kept, the test shows how far it was off, "
            "and you choose to save the result or redo the window. Not a safety limit."))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        for column, title in enumerate(("Flow meter", "Unit", "% of target", "or SLPM")):
            head = QLabel(title)
            head.setObjectName("SectionLabel")
            grid.addWidget(head, 0, column)
        self.tolerance_boxes = {}
        self.tolerance_units = {}
        for row, (role, title) in enumerate(ROLES, 1):
            grid.addWidget(_plain_note(title), row, 0)
            unit = _plain_note("")
            grid.addWidget(unit, row, 1)
            percent = QDoubleSpinBox()
            percent.setDecimals(1)
            percent.setSingleStep(0.5)
            percent.setRange(FLOW_REL_TOL_RANGE[0] * 100, FLOW_REL_TOL_RANGE[1] * 100)
            percent.setSuffix(" %")
            percent.setAccessibleName(f"{title} tolerance, percent of target")
            slpm = QDoubleSpinBox()
            slpm.setDecimals(3)
            slpm.setSingleStep(0.05)
            slpm.setRange(*FLOW_ABS_TOL_RANGE)
            slpm.setSuffix(" SLPM")
            slpm.setAccessibleName(f"{title} tolerance, SLPM")
            for column, box in ((2, percent), (3, slpm)):
                box.setKeyboardTracking(False)
                box.valueChanged.connect(
                    lambda _value, name=role: self._tolerance_edited(name))
                grid.addWidget(box, row, column)
            self.tolerance_boxes[role] = (percent, slpm)
            self.tolerance_units[role] = unit
        grid.setColumnStretch(4, 1)
        layout.addLayout(grid)
        line = QHBoxLayout()
        self.tolerance_reset_button = self._button(
            "Set all to", self._set_all_tolerances, line, compact=True)
        self.tolerance_all_percent = QDoubleSpinBox()
        self.tolerance_all_percent.setDecimals(1)
        self.tolerance_all_percent.setSingleStep(0.5)
        self.tolerance_all_percent.setRange(
            FLOW_REL_TOL_RANGE[0] * 100, FLOW_REL_TOL_RANGE[1] * 100)
        self.tolerance_all_percent.setSuffix(" %")
        self.tolerance_all_percent.setValue(FLOW_REL_TOL * 100)
        self.tolerance_all_percent.setAccessibleName("Tolerance for every meter, percent of target")
        self.tolerance_all_slpm = QDoubleSpinBox()
        self.tolerance_all_slpm.setDecimals(3)
        self.tolerance_all_slpm.setSingleStep(0.05)
        self.tolerance_all_slpm.setRange(*FLOW_ABS_TOL_RANGE)
        self.tolerance_all_slpm.setSuffix(" SLPM")
        self.tolerance_all_slpm.setValue(FLOW_ABS_TOL)
        self.tolerance_all_slpm.setAccessibleName("Tolerance for every meter, SLPM")
        line.addWidget(self.tolerance_all_percent)
        line.addWidget(_plain_note("or"))
        line.addWidget(self.tolerance_all_slpm)
        line.addStretch(1)
        layout.addLayout(line)
        layout.addWidget(note(
            "A meter that is not part of the test, such as the pilot, must read within its SLPM "
            "limit of zero with a zero setpoint; that still stops a window. The tolerances are "
            "kept between sessions, cannot change while a window is open, and are saved with "
            "each window. The response-time test uses them to judge that the flows have settled."))
        heading = QLabel("Fixed thermal input")
        heading.setObjectName("SectionLabel")
        layout.addWidget(heading)
        line = QHBoxLayout()
        self.power_tolerance_box = QDoubleSpinBox()
        self.power_tolerance_box.setDecimals(1)
        self.power_tolerance_box.setSingleStep(0.5)
        self.power_tolerance_box.setRange(
            FIXED_POWER_TOLERANCE_RANGE[0] * 100, FIXED_POWER_TOLERANCE_RANGE[1] * 100)
        self.power_tolerance_box.setPrefix("± ")
        self.power_tolerance_box.setSuffix(" %")
        self.power_tolerance_box.setValue(FIXED_POWER_TOLERANCE * 100)
        self.power_tolerance_box.setKeyboardTracking(False)
        self.power_tolerance_box.setAccessibleName(
            "Thermal input tolerance, percent of the fixed thermal input")
        self.power_tolerance_box.valueChanged.connect(self._power_tolerance_edited)
        line.addWidget(self.power_tolerance_box)
        # The label takes the rest of the row, and wraps when the panel is narrow.
        line.addWidget(_plain_note("of the campaign's fixed value"), 1)
        layout.addLayout(line)
        layout.addWidget(note(
            "A test whose measured thermal input is further than this from the campaign's "
            "fixed value is flagged, and from then on the model places every test at its "
            "measured input instead of at the fixed value. Saved with the campaign; a change "
            "applies from the next suggestion. A campaign that searches thermal input or "
            "bulk velocity has no fixed value, so the setting is not used."))
        layout.addStretch(1)
        self._add_tab(page, "Tolerances")

    def _tolerance_edited(self, role):
        percent, slpm = self.tolerance_boxes[role]
        self._run(lambda: self.controller.set_flow_tolerance(
            role, percent.value() / 100, slpm.value()))
        self._refresh_tolerances(self.controller, None)

    def _power_tolerance_edited(self, percent):
        self._run(lambda: self.controller.set_power_tolerance(percent / 100))
        self._refresh_tolerances(self.controller, None)

    def _set_all_tolerances(self):
        self.controller.set_all_flow_tolerances(
            self.tolerance_all_percent.value() / 100, self.tolerance_all_slpm.value())

    def _refresh_tolerances(self, c, measuring):
        """Show the controller's tolerances without sending them back to it."""
        assignments = c.session.assignments
        for role, (percent, slpm) in self.tolerance_boxes.items():
            relative, absolute = c.tolerance_for(role)
            for box, value in ((percent, relative * 100), (slpm, absolute)):
                if abs(box.value() - value) > 1e-9:
                    box.blockSignals(True)
                    box.setValue(value)
                    box.blockSignals(False)
                if measuring is not None:
                    box.setEnabled(not measuring)
            unit = assignments.get(role)
            self.tolerance_units[role].setText(str(unit) if unit else "—")
        if measuring is not None:
            for widget in (self.tolerance_reset_button, self.tolerance_all_percent,
                           self.tolerance_all_slpm):
                widget.setEnabled(not measuring)
        config = c.experiment.config if c.experiment else None
        fixed_power = bool(config and config.throughput == "power" and not config.optimise_power)
        if fixed_power and abs(self.power_tolerance_box.value()
                               - config.power_tolerance * 100) > 1e-9:
            self.power_tolerance_box.blockSignals(True)
            self.power_tolerance_box.setValue(config.power_tolerance * 100)
            self.power_tolerance_box.blockSignals(False)
        if measuring is not None:
            self.power_tolerance_box.setEnabled(fixed_power and not measuring and not c.busy)

    def _response_said(self, text, *, refused=False):
        """Show the response test's latest word on its own tab.

        A refusal or a discarded run is coloured as a warning, so that a press
        which changed nothing is never mistaken for one that was ignored.
        """
        text = str(text)
        warn = refused or text.startswith("Response measurement discarded")
        self.response_status.setText(text)
        # An empty sheet hands the colour back to the theme's own hint style.
        self.response_status.setStyleSheet(
            f"color: {theme.WARN}; background: transparent;" if warn else "")

    def _run_response(self, what, callback):
        """Run a Response-time action; a refusal is explained beside its button."""
        try:
            callback()
            return True
        except (ValueError, OSError) as exc:
            self._response_said(f"{what}: {exc}", refused=True)
            return False

    def _start_response(self):
        # Every check runs before the confirmation, so the operator is never
        # asked to approve a transition that cannot start.
        if not self._run_response("The response test did not start",
                                  self.controller.response.check_ready):
            return
        transition = self.controller.response.transition_text()
        answer = QMessageBox.warning(
            self, "Start live A-to-B response test?",
            "This action will command condition B after a 15 s stable NO baseline at A. "
            "It does not automatically return to A or zero the rig if cancelled. Verify that the "
            "entire transition is approved and that the normal recovery controls are available.\n\n"
            + transition,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._run_response("The response test did not start",
                               lambda: self.controller.response.start(confirmed=True))

    def _switch_ok(self):
        experiment = self.controller.experiment
        if experiment and experiment.pending:
            return QMessageBox.question(
                self, "Switch experiment?", "The pending test is saved in its experiment file. "
                "Unsaved measurement text will be cleared. Continue?") == QMessageBox.StandardButton.Yes
        return True

    def _new(self):
        if not self._switch_ok():
            return
        dialog = ExperimentDialog(self.controller.session.autocalc_request, self,
                                  mexa=self.controller.session.mexa,
                                  inlet_area_mm2=self.controller.session.combustion_area(SCOPE_STAGE1))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Create experiment", str(DEFAULT_LOG_DIR / "experiments" / ("ammonia-no" + SUFFIX)),
            "Bayesian experiment (*.fcbo.json)")
        if path:
            # The campaign is a folder of its own: the file, then one folder per test.
            path = new_campaign_path(path)
            self.controller.create(path, dialog.config, planned_tests=dialog.planned_tests,
                                   min_tests=dialog.min_tests,
                                   min_improvement_ppm=dialog.min_improvement_ppm,
                                   consecutive=dialog.consecutive)

    def _open(self):
        if not self._switch_ok():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open experiment",
                                            str(DEFAULT_LOG_DIR / "experiments"),
                                            "Bayesian experiment (*.fcbo.json)")
        if path:
            self.controller.load(path)

    def _import_trials(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import completed tests from earlier campaigns",
            str(DEFAULT_LOG_DIR / "experiments"), "Bayesian experiment (*.fcbo.json)")
        if paths:
            self.controller.import_trials(paths)

    def _import_initial_tests(self):
        self.controller.import_initial_tests()

    def _open_folder(self):
        experiment = self.controller.experiment
        if experiment is not None:
            folder = experiment.folder
            folder.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _start(self):
        """Begin the measurement the way the LabVIEW trigger box says."""
        if self.labview.isChecked():
            self._arm_labview()
        else:
            self.controller.start_window(self.settled.isChecked(), live=self.live.isChecked())

    def _labview_toggled(self, checked):
        self.controller.labview_mode = bool(checked)
        self.refresh()

    def _arm_labview(self):
        self.controller.arm_labview(settled=self.settled.isChecked(), live=self.live.isChecked())

    def _configure_tdms(self):
        dialog = TdmsSourceDialog(getattr(self.controller, "tdms_source", None), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.controller.configure_tdms_source(dialog.source)

    def _import_tdms(self):
        source = getattr(self.controller, "tdms_source", None) or {}
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose the TDMS recording for this test", source.get("folder") or str(DEFAULT_LOG_DIR),
            "TDMS (*.tdms)")
        if path:
            self.controller.choose_tdms_file(path)

    def _export_labview(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export LabVIEW request",
                                            str(DEFAULT_LOG_DIR / "labview-request.json"), "JSON (*.json)")
        if path:
            self.controller.export_labview_request(path)

    def _save(self):
        pending = self.controller.experiment.pending if self.controller.experiment else None
        if pending and (pending.get("window") or {}).get("mexa"):
            self.controller.complete_from_mexa(self.inputs["notes"].text())
            return
        sem = self.inputs["sem"].text().strip()
        self.controller.complete(self.inputs["no"].text(), self.inputs["o2"].text(),
                                 sem or None, self.inputs["notes"].text(), self.basis.isChecked())

    def _redo(self):
        answer = QMessageBox.question(
            self, "Redo this window?",
            "Drop the saved measurement window of this test and measure it again?\n\n"
            "Its pressure record and burner photo are detached with it. No flow command is sent.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.redo_window()

    def _invalid(self):
        reason, ok = QInputDialog.getText(self, "Mark test invalid", "Reason (excluded from the model):")
        if ok:
            self.controller.invalidate(reason)

    def _repeat(self):
        item = self.history.currentItem()
        if item:
            self.controller.repeat(item.data(Qt.ItemDataRole.UserRole))

    def _export(self):
        experiment = self.controller.experiment
        if experiment is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export experiment results",
                                            str(experiment.path.with_suffix(".csv")), "CSV (*.csv)")
        if path:
            experiment.export_csv(path)
            self.status.setText(f"CSV exported to {path}")

    def _selection(self, *_args):
        experiment = self.controller.experiment
        item = self.history.currentItem()
        trial = next((t for t in experiment.trials if item and t["id"] == item.data(Qt.ItemDataRole.UserRole)),
                     None) if experiment else None
        self.repeat_button.setEnabled(bool(trial and trial["status"] == "completed"
                                           and not experiment.pending and not self.controller.busy))
        self._update_slice_label()
        if self._map_result and self._map_result[1]["signature"] != self._current_map_signature():
            self._invalidate_maps()

    def _refresh_plan_and_actions(self, c, experiment, pending, window, capturing, busy, armed,
                                  trigger_capture_active, pressure, labview_capture, history_key):
        can_start = bool(pending and not busy and not capturing and not window and not armed)
        self.live.setEnabled(can_start)
        self.load_button.setEnabled(can_start)
        self.start_button.setEnabled(can_start)
        self.settled.setEnabled(not capturing and not window and not armed)
        self.labview.setEnabled(not capturing and not window and not armed)
        self.new_button.setEnabled(not busy and not capturing)
        self.open_button.setEnabled(not busy and not capturing)
        can_import = bool(experiment and not pending and not busy and not capturing and not armed)
        self.import_trials_button.setEnabled(can_import)
        self.initial_tests_button.setEnabled(can_import)
        self.folder_button.setEnabled(bool(experiment))

        plan_reached = bool(experiment and experiment.plan_reached)
        self.ask_button.setEnabled(bool(experiment and not pending and not busy and not plan_reached))
        self.ask_button.setToolTip(
            "The planned number of completed tests is reached. Extend the plan to suggest more "
            "tests; repeats remain available from History." if plan_reached else "")
        if experiment is None:
            self.plan_status.setText("")
        else:
            planned = experiment.planned_tests
            completed = experiment.completed_count
            conv_key = (history_key, planned)
            if history_key is not None and self._convergence_cache[0] == conv_key:
                assessment = self._convergence_cache[1]
            else:
                assessment = experiment.convergence()
                self._convergence_cache = (conv_key, assessment)
            text = (f"Plan: {completed} of {planned} tests completed" if planned is not None else
                    f"No planned test count: {completed} tests completed")
            if experiment.imported_count:
                text += f" · {experiment.imported_count} imported"
            text += f" · {assessment['headline']}."
            if plan_reached:
                text += " Extend the plan to suggest more tests."
            lines = [text]
            if assessment["detail"]:
                lines.append(assessment["detail"])
            lines.extend(f"Note: {warning}" for warning in assessment["warnings"])
            self.plan_status.setText("\n".join(lines))
            self.extend_button.setText("Set plan" if planned is None else "Extend plan")

        extend_enabled = bool(experiment and not c.busy)
        self.extend_count.setEnabled(extend_enabled)
        self.extend_button.setEnabled(extend_enabled)
        by_labview = self.labview.isChecked()
        self.start_button.setText("Arm LabVIEW" if by_labview else "Start window")
        self.start_button.setToolTip(
            "Arm this test for LabVIEW: its log command starts the measurement window and its "
            "stop command ends it, so the TDMS recording covers the same interval. Untick "
            "LabVIEW trigger to start a window by hand." if by_labview else
            "Start a manual NO measurement window now, with no pressure recording. Tick "
            "LabVIEW trigger to have LabVIEW's log and stop commands run the window.")
        self.finish_button.setEnabled(c.capture is not None and not trigger_capture_active)
        self.cancel_button.setEnabled(capturing)
        self.save_button.setEnabled(bool(window and not capturing and not busy))
        self.redo_button.setEnabled(bool(window and not capturing and not busy))
        self.disarm_button.setEnabled(armed)
        self.pressure_import_button.setEnabled(bool(window and labview_capture and not pressure
                                                  and not busy and not capturing))
        self.tdms_source_button.setEnabled(bool(experiment and not armed and not capturing
                                               and not busy and not pressure))
        self.labview_export_button.setEnabled(bool(pending and not busy))
        self.invalid_button.setEnabled(bool(pending and not capturing and not busy))
        self.export_button.setEnabled(bool(experiment and not busy))
        return by_labview

    @staticmethod
    def _format_pressure_line(prefix, getter):
        shown = lambda key: "—" if getter(key) is None else f"{getter(key):.5g}"
        return (f"{prefix}: RMS {shown('rms_pa')} Pa · dominant frequency "
                f"{shown('dominant_frequency_hz')} Hz · spectral amplitude "
                f"{shown('dominant_amplitude_pa')} Pa RMS")

    def _refresh_pressure_and_photo(self, c, pending, capturing, window, pressure):
        measured = _dual_transducers(pressure)
        activity = getattr(c, "pressure_activity", None)
        recording = pending.get("pressure_recording") if pending else None
        if activity:
            pressure_text = {
                "checking": "Checking that the TDMS recording was saved…",
                "reading": "Reading the pressure recordings of saved tests in the background…",
            }.get(activity, "Processing pressure data in the background…")
        elif recording and not pressure:
            pressure_text = (
                f"Pressure recording found: {Path(recording['path']).name}, "
                f"{recording['duration_s']:.4g} s. It is read after the test is saved, with "
                "Read pressure recordings on the Maps tab.")
        elif measured:
            pressure_text = "\n".join(
                self._format_pressure_line(item["label"], lambda k, cur=item: _transducer_metric(cur, k))
                for item in measured)
        elif pressure:
            pressure_text = self._format_pressure_line("Pressure", pressure.get)
        else:
            pressure_text = "No pressure recording for this test. Pressure is optional and does not affect the search."
        self.pressure_label.setText(pressure_text)

        photo = pending.get("photo") if pending else None
        photo_mode = bool(getattr(c, "photo_mode", False))
        self.photo_label.setText(
            f"Burner photo: {photo['path']}" if photo else
            "Burner photo: not received yet." if photo_mode and (capturing or window) else
            "Burner photo: taken when the window starts." if photo_mode else "")
        self.photo_label.setVisible(bool(photo or photo_mode))
        if self.photo.isChecked() != photo_mode:
            self.photo.blockSignals(True)
            self.photo.setChecked(photo_mode)
            self.photo.blockSignals(False)

        source = getattr(c, "tdms_source", None)
        source_transducers = _dual_transducers(source)
        if source_transducers:
            waveforms = "\n".join(f"{item['label']}: {item['group']} / {item['channel']}"
                                  for item in source_transducers)
            self.tdms_source_label.setText(f"TDMS folder: {source['folder']}\n{waveforms}")
        else:
            self.tdms_source_label.setText(
                f"TDMS folder: {source['folder']}\nWaveform: {source['group']} / {source['channel']}"
                if source else "TDMS source not configured. Choose a folder and calibrated waveform channel.")

    def _refresh_labview_section(self, c, pending, armed, by_labview, trigger_capture_active, tail, auto_pending):
        if tail:
            remaining = max(0, float(getattr(c, "labview_tail_remaining_s", 0)))
            status = (f"LabVIEW has stopped. At least {remaining:.1f} s remaining; waiting for full fresh "
                      "NO/flow coverage after the analyser delay and minimum NO window. Keep this condition steady. "
                      "The app will then check that the TDMS recording was saved.")
        elif trigger_capture_active:
            status = ("LabVIEW recording active. Use its existing stop control; NO collection may "
                      "continue afterwards. Keep the burner and flows steady.")
        elif auto_pending:
            status = ("NO window saved. Waiting for a matching TDMS recording in the configured folder. "
                      "You can choose the recording manually if needed.")
        elif armed:
            status = ("Armed for LabVIEW's existing log/stop controls. Keep this condition steady through "
                      "the extra NO collection after stop.")
        elif by_labview:
            status = ("Arm LabVIEW, then use LabVIEW's existing log/stop controls. No LabVIEW changes "
                      "are needed.")
        else:
            status = ("LabVIEW trigger is off: windows are started by hand, and LabVIEW's log and stop "
                      "commands only start and stop the flow log.")
        self.labview_status.setText(status)
        if not pending:
            self.labview_ids.setText("")
            return
        try:
            request = c.labview_request()
            ids = "\n".join(f"{k}: {request[k]}" for k in ("experiment_id", "trial_id", "capture_id"))
            self.labview_ids.setText(("LabVIEW armed" if armed else "LabVIEW disarmed") + "\n" + ids)
        except (ValueError, AttributeError) as exc:
            self.labview_ids.setText(str(exc))

    def _refresh_summary_and_response(self, c, experiment, pending, window, mexa, capturing, busy, response_active):
        for entry in self.inputs.values():
            entry.setEnabled(bool(pending))
        for key in ("no", "o2", "sem"):
            self.inputs[key].setReadOnly(bool(mexa))
        # A live MEXA window was only accepted as validated, uncorrected dry
        # readings, so there is nothing left for the operator to confirm.
        self.basis.setVisible(not mexa)
        if mexa:
            self.inputs["no"].setText(f"{mexa['no_ppm']:.8g}")
            self.inputs["o2"].setText(f"{mexa['o2_percent']:.8g}")
            self.inputs["sem"].setText("")
        self.summary.setText(
            "Create a campaign with approved variable bounds and O2 reference." if not experiment else
            f"{experiment.path.name}\n{experiment.config.dimensions} variables · "
            f"{experiment.config.initial_points} initial points · "
            f"NO @ {experiment.config.reference_o2:g}% O2"
            + (f" · inlet velocity over {experiment.config.inlet_area_mm2:g} mm²"
               if experiment.config.throughput == "bulk_velocity" else ""))
        if experiment:
            names = ", ".join(experiment.config.variable_names)
            self.summary.setToolTip(f"{experiment.path}\nVariables: {names}\nBounds: {experiment.config.bounds}")
        self.candidate.setText(
            "No pending test." if not pending else
            f"Test {pending['number']} · {pending['method']}\n{point_text(experiment.config, pending['point'])}")
        self.window_label.setText(
            f"Saved window: {window['duration_s']:.1f} s, {window['samples']} passes\n"
            f"{window['start']} → {window['end']}"
            + (f"\nMEXA: {mexa['samples']} samples · NO SD {mexa['no_sd']:.3g} ppm · "
               f"O2 SD {mexa['o2_sd']:.3g}%" if mexa else "") if window else
            ("Waiting through the calibrated analyser-response delay before averaging."
             if c.settle_wait else
             ("Window capture in progress." if c.capture else "No measurement window saved.")))
        off = c.saved_window_deviations(window) if window else c.window_deviations
        self.deviation_label.setText(
            ("Not within tolerance throughout. Save the result to keep this window, or press "
             "Redo window to measure again:\n" if window else
             "Outside tolerance so far; the window keeps recording:\n")
            + "\n".join(off) if off else "")
        # Where the measured condition left the campaign: kept all the same.
        departures = c.window_departures(window)
        if departures:
            self.deviation_label.setText("\n".join(filter(None, [
                self.deviation_label.text(), *departures,
                "The test is kept at its measured condition, which is where the model is fitted."])))
        self.deviation_label.setVisible(bool(off or departures))
        self._refresh_tolerances(c, capturing or response_active)
        self._refresh_response_settings(c, response_active)

        can_store_response = bool(experiment and not busy and not capturing)
        for button in self.response_store_buttons.values():
            button.setEnabled(can_store_response)
        conditions = {name: c.response.condition(name) for name in ("A", "B")}
        for label_name, condition in conditions.items():
            if condition:
                flows = " · ".join(f"{k} {v:g}" for k, v in condition["target_flows"].items())
                self.response_labels[label_name].setText(f"{condition['captured_at']}\n{flows} SLPM")
            else:
                self.response_labels[label_name].setText("Not stored.")
        blocked = ("Create or open a campaign first." if not experiment else
                   "Store conditions A and B first." if not all(conditions.values()) else
                   "Finish the running calculation, measurement or response test first."
                   if busy or capturing else "")
        self.response_start_button.setEnabled(not blocked)
        self.response_start_button.setToolTip(blocked)
        self.response_cancel_button.setEnabled(response_active)
        run = experiment.selected_response_run if experiment else None
        self.response_result.setText(
            "No completed response calibration." if not run else
            f"Selected response: change {run['command_to_change_s']:.1f} s · "
            f"stable {run['command_to_stable_s']:.1f} s from command · "
            f"{run['flow_to_stable_s']:.1f} s after B flow stability\n"
            f"Pre-averaging delay {run['recommended_delay_s']:g} s · averaging "
            f"{experiment.config.window_seconds:g} s · total live observation "
            f"{experiment.total_live_logging_seconds:g} s")

    def _refresh_history_and_plots(self, experiment, history_key):
        if history_key is not None and history_key == self._history_key:
            return
        self._history_key = history_key
        selected = self.history.currentItem()
        selected_id = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.history.blockSignals(True)
        self.history.clear()
        completed = []
        metric = HISTORY_PRESSURE_METRIC
        for t in experiment.trials if experiment else []:
            outcome = f"{t['result']['corrected_no']:.3f} ppm" if t["status"] == "completed" else t["status"]
            trial_transducers = _dual_transducers(t.get("pressure"))
            if trial_transducers:
                for transducer in trial_transducers:
                    value = _transducer_metric(transducer, metric)
                    if value is not None:
                        outcome += f" · {transducer['label']} {value:.4g} {PRESSURE_UNITS[metric]}"
            elif metric in (t.get("pressure") or {}):
                outcome += f" · {PRESSURE_LABELS[metric]} {t['pressure'][metric]:.4g} {PRESSURE_UNITS[metric]}"
            elif t.get("pressure_recording"):
                outcome += " · pressure not read yet"
            if t.get("imported_from"):
                outcome += " · imported"
            item = QListWidgetItem(f"#{t['number']}  {outcome}  ·  {point_text(experiment.config, t['point'])}")
            item.setData(Qt.ItemDataRole.UserRole, t["id"])
            item.setToolTip(str(t))
            self.history.addItem(item)
            if t["id"] == selected_id:
                self.history.setCurrentItem(item)
            if t["status"] == "completed":
                completed.append(t)
        self.history.blockSignals(False)

        self.plot.clear()
        self.outcome_plot.clear()
        self.outcome_plot.setVisible(any(t.get("pressure") for t in completed))
        if experiment:
            dual_trials = [t for t in completed if _dual_transducers(t.get("pressure"))]
            if dual_trials:
                self.outcome_plot.setLabel("left", PRESSURE_LABELS[metric], units=PRESSURE_UNITS[metric])
                for index, sensor_id in enumerate(TdmsSourceDialog.TRANSDUCER_IDS):
                    paired = [
                        (trial, entry, value)
                        for trial in dual_trials
                        if (entry := next((e for e in _dual_transducers(trial["pressure"])
                                           if e["id"] == sensor_id), None)) is not None
                        and (value := _transducer_metric(entry, metric)) is not None
                    ]
                    if paired:
                        self.outcome_plot.plot(
                            [tr["result"]["corrected_no"] for tr, _, _ in paired],
                            [val for _, _, val in paired], pen=None,
                            symbol="o" if index == 0 else "t", symbolSize=8,
                            symbolBrush=theme.TEXT_BRIGHT, name=paired[0][1]["label"])
            else:
                self.outcome_plot.setLabel("left", "Pressure " + PRESSURE_LABELS[metric], units=PRESSURE_UNITS[metric])
                paired = [t for t in completed if metric in (t.get("pressure") or {})]
                self.outcome_plot.plot([t["result"]["corrected_no"] for t in paired],
                                       [t["pressure"][metric] for t in paired], pen=None,
                                       symbol="o", symbolSize=8, symbolBrush=theme.TEXT_BRIGHT)
        best = None
        if completed:
            best = min(completed, key=lambda t: t["result"]["corrected_no"])
            self.best_label.setText(f"Lowest observed: {best['result']['corrected_no']:.3f} ppm "
                                    f"at {experiment.config.reference_o2:g}% O2 · test {best['number']}")
            ordered = sorted(completed, key=lambda t: t["number"])
            numbers = [t["number"] for t in ordered]
            values = [t["result"]["corrected_no"] for t in ordered]
            running = np.minimum.accumulate(values)
            # The lowest so far holds until the test that beats it, so the line
            # is drawn as steps and carried one test past the last.
            steps_x = np.repeat(numbers + [numbers[-1] + 1], 2)[1:-1]
            self.plot.plot(steps_x, np.repeat(running, 2), pen=pg.mkPen(theme.OK, width=2))
            self.plot.plot(numbers, values, pen=None, symbol="o", symbolSize=7,
                           symbolPen=None, symbolBrush=theme.TEXT_BRIGHT)
        else:
            self.best_label.setText("No completed tests.")
        self._cached_completed_count = len(completed)
        self._cached_best = best

    def _refresh_axis_combos(self, experiment):
        names = experiment.config.variable_names if experiment else ()
        if tuple(self.model_axis.itemData(i) for i in range(self.model_axis.count())) != names:
            self.model_axis.blockSignals(True)
            self.model_axis.clear()
            for name in names:
                self.model_axis.addItem(MAP_VARIABLES[name][0], name)
            self.model_axis.blockSignals(False)
        if tuple(self.map_x.itemData(i) for i in range(self.map_x.count())) != names:
            for combo in (self.map_x, self.map_y):
                combo.blockSignals(True)
                combo.clear()
                for name in names:
                    combo.addItem(MAP_VARIABLES[name][0], name)
            self.map_y.setCurrentIndex(1 if len(names) > 1 else -1)
            for combo in (self.map_x, self.map_y):
                combo.blockSignals(False)
            self._invalidate_maps()

    def refresh(self):
        win = self.window()
        if win is not self and win.isVisible() and not self.isVisible():
            self._dirty = True
            return
        self._dirty = False
        c = self.controller
        experiment = c.experiment
        pending = experiment.pending if experiment else None
        trial_id = pending["id"] if pending else None
        if trial_id != self._trial_id:
            self._trial_id = trial_id
            for key, entry in self.inputs.items():
                entry.setText(str(c.draft.get(key, "")))
            for box in (self.settled, self.basis):
                box.setChecked(False)

        response_active = c.response.active
        busy = c.busy or response_active
        armed = bool(getattr(c, "labview_armed", False))
        capturing = c.capture is not None or c.settle_wait is not None
        window = pending.get("window") if pending else None
        labview_capture = (window or {}).get("labview_capture")
        trigger_capture_active = bool(getattr(c, "trigger_capture_active", False))
        tail = bool(getattr(c, "trigger_collecting_after_stop", False))
        auto_pending = bool(getattr(c, "tdms_auto_pending", False))
        pressure = pending.get("pressure") if pending else None
        mexa = (window or {}).get("mexa")
        history_key = self._trials_fingerprint(experiment)

        by_labview = self._refresh_plan_and_actions(
            c, experiment, pending, window, capturing, busy, armed,
            trigger_capture_active, pressure, labview_capture, history_key)
        self._refresh_pressure_and_photo(c, pending, capturing, window, pressure)
        self._refresh_labview_section(c, pending, armed, by_labview, trigger_capture_active, tail, auto_pending)
        self._refresh_summary_and_response(c, experiment, pending, window, mexa, capturing, busy, response_active)
        self._refresh_history_and_plots(experiment, history_key)

        completed_count = getattr(self, "_cached_completed_count", 0)
        best = getattr(self, "_cached_best", None)
        stats = None
        if experiment:
            planned = experiment.planned_tests
            stats = [("Lowest NO", f"{best['result']['corrected_no']:.1f} ppm" if best is not None else "—"),
                     ("At test", f"{best['number']:02d}" if best is not None else "—"),
                     ("Tests", f"{completed_count}" + (f" of {planned}" if planned else ""))]
        if stats != self._stats_shown:
            self._stats_shown = stats
            while self.model_stats.count():
                self._discard(self.model_stats.takeAt(0).widget())
            if stats:
                self.model_stats.addWidget(_value_grid(stats))

        self._refresh_axis_combos(experiment)
        self._update_map_controls()
        self._selection()
        self._refresh_lane(experiment, pending, window, capturing)
        self.capture_timeline.set_timeline(getattr(c, "capture_timeline", None) if pending else None)
        self._refresh_live()
        self._refresh_model()


class OptimiserTab(QWidget):
    """The optimiser's page in the main window."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.pane = OptimiserPane(controller)
        outer.addWidget(self.pane)
