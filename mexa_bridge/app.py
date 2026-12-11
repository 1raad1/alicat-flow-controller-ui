"""Standalone MEXA reader with explicitly confirmed, local-only mode controls."""

import sys
import time

from PySide6.QtCore import QObject, QTimer, Signal, Qt
from PySide6.QtGui import QFont
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .bridge import Bridge
from .records import ReceivedSample, additional_reading_text, default_log_dir, reading_text, utc_now
from .relay import parse_relay_input
from .transport import DEFAULT_PORT, new_key

# This reader deliberately starts with a new in-memory shared key on each
# launch. It never writes a network credential into a measurement log.


class BridgeSignals(QObject):
    sample = Signal(object)
    status = Signal(str)
    control = Signal(str)


def _mono_font(size=10, bold=False):
    font = QFont("Consolas", size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setBold(bold)
    return font


class BridgeWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setFont(QFont("Segoe UI", 10))
        self.setWindowTitle("MEXA-584L reader and network bridge")
        self.resize(780, 820)
        self.bridge = None
        self.last_sample = None
        self._copy_timers = {}
        self._status_style_key = None
        self.signals = BridgeSignals(self)
        self.signals.sample.connect(self._sample)
        self.signals.status.connect(self._status)
        self.signals.control.connect(self._control_status)

        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setSpacing(10)

        title = QLabel("MEXA-584L · all-channel acquisition")
        title.setStyleSheet("font-size: 20px; font-weight: 600")
        layout.addWidget(title)
        hint = QLabel(
            "Close the HORIBA application before connecting. MEAS/STANDBY can be requested "
            "below or on the front panel. Calibration remains on the front panel. "
            "No burner controls or network control commands are provided."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.connection_form = form

        self.com = QComboBox()
        self.com.setMinimumWidth(0)
        self.com.setEditable(True)
        self.com.setPlaceholderText("Choose the analyser's COM port (9600, 8N1)")
        port_line = QHBoxLayout()
        port_line.addWidget(self.com, 1)
        refresh = QPushButton("Refresh ports")
        refresh.clicked.connect(self._ports)
        port_line.addWidget(refresh)
        form.addRow("Serial port", port_line)

        self.transport = QComboBox()
        self.transport.setMinimumWidth(0)
        self.transport.addItem("Direct LAN (TCP)", "lan")
        self.transport.addItem("Wormhole (outbound WSS)", "relay")
        self.transport.setCurrentIndex(self.transport.findData("relay"))
        form.addRow("Mode", self.transport)

        self.relay_url = QLineEdit()
        self.relay_url.setMinimumWidth(0)
        self.relay_url.setFont(_mono_font(10))
        self.relay_url.setPlaceholderText("Paste URL + key, wss:// URL, or tunnel code (e.g. amber-fox-12)")
        self.paste_pairing = QPushButton("Paste pairing")
        self.paste_pairing.setToolTip(
            "Paste the Wormhole URL (and optional 4-digit publisher key) copied from the flow-controller PC."
        )
        self.paste_pairing.clicked.connect(self._paste_pairing)
        relay_url_line = QHBoxLayout()
        relay_url_line.addWidget(self.relay_url, 1)
        relay_url_line.addWidget(self.paste_pairing)
        self._relay_url_row = relay_url_line
        form.addRow("Relay URL", relay_url_line)

        self.relay_key = QLineEdit()
        self.relay_key.setMinimumWidth(0)
        self.relay_key.setFont(_mono_font(11, bold=True))
        self.relay_key.setPlaceholderText("4-digit publisher key shown in the flow app")
        form.addRow("Publisher key", self.relay_key)

        self.host = QLineEdit("127.0.0.1")
        self.host.setMinimumWidth(0)
        self.host.setFont(_mono_font(10))
        host_line = QHBoxLayout()
        host_line.addWidget(self.host, 1)
        self.local_ip = QPushButton("Local IPv4…")
        self.local_ip.clicked.connect(self._local_ip)
        host_line.addWidget(self.local_ip)
        self.copy_endpoint = QPushButton("Copy IP")
        self.copy_endpoint.clicked.connect(
            lambda: self._copy_with_feedback(self.copy_endpoint, "Copy IP", self.host.text().strip())
        )
        host_line.addWidget(self.copy_endpoint)
        self._host_row = host_line
        form.addRow("Listen IPv4", host_line)

        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(DEFAULT_PORT)
        form.addRow("TCP port", self.port)

        self.token = QLineEdit(new_key())
        self.token.setMinimumWidth(0)
        self.token.setFont(_mono_font(13, bold=True))
        key_line = QHBoxLayout()
        key_line.addWidget(self.token, 1)
        self.copy_key_button = QPushButton("Copy key")
        self.copy_key_button.clicked.connect(
            lambda: self._copy_with_feedback(self.copy_key_button, "Copy key", self.token.text().strip())
        )
        key_line.addWidget(self.copy_key_button)
        shared_box = QVBoxLayout()
        shared_box.setContentsMargins(0, 0, 0, 0)
        shared_box.setSpacing(2)
        shared_box.addLayout(key_line)
        shared_hint = QLabel("Type this 4-digit key into the flow-controller app")
        shared_hint.setStyleSheet("color: #667085; font-size: 9pt;")
        shared_box.addWidget(shared_hint)
        form.addRow("Shared key", shared_box)

        self.key_warning = QLabel("")
        self.key_warning.setTextFormat(Qt.TextFormat.PlainText)
        self.key_warning.setWordWrap(True)
        self.key_warning.setStyleSheet("color: #b42318; font-weight: 600;")
        self.key_warning.setVisible(False)
        form.addRow("", self.key_warning)

        self.save_logs = QCheckBox("Save CSV + raw logs on this PC")
        self.save_logs.setToolTip("Off: stream only. The receiving PC can save its own logs independently.")
        form.addRow("", self.save_logs)

        self.directory = QLineEdit(str(default_log_dir()))
        self.directory.setMinimumWidth(0)
        folder_line = QHBoxLayout()
        folder_line.addWidget(self.directory, 1)
        browse = QPushButton("Browse…")
        self.log_browse = browse
        browse.clicked.connect(self._folder)
        folder_line.addWidget(browse)
        form.addRow("Local log folder", folder_line)
        layout.addLayout(form)

        self.simulated = QCheckBox("Simulation only (no serial port opened; excluded from optimisation)")
        self.dry = QCheckBox("Sampling system verified: these are uncorrected dry NO/O₂ readings")
        self.validated = QCheckBox("Serial values and alarm behaviour validated against this instrument")
        for box in (self.simulated, self.dry, self.validated):
            layout.addWidget(box)
        self.simulated.toggled.connect(self._simulation)

        warning = QLabel(
            "First use: leave validation unchecked and compare this display with the instrument. "
            "One receiver at a time. Direct LAN is authenticated but unencrypted; never expose "
            "its TCP port to the internet. Wormhole connects outward to the flow app's relay; "
            "no inbound port is opened on this PC. Both PCs need the same analyser shared key."
        )
        warning.setWordWrap(True)
        layout.addWidget(warning)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start reader and stream")
        self.stop_button = QPushButton("Stop")
        self.start_button.clicked.connect(self._start)
        self.stop_button.clicked.connect(self._stop)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        layout.addLayout(buttons)

        self.status_frame = QFrame()
        self.status_frame.setFrameShape(QFrame.Shape.StyledPanel)
        status_layout = QVBoxLayout(self.status_frame)
        status_layout.setContentsMargins(10, 8, 10, 8)
        status_layout.setSpacing(4)
        self.status = QLabel("Stopped. No serial port or network listener is open.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-weight: 600;")
        status_layout.addWidget(self.status)
        self.listener_label = QLabel()
        self.listener_label.setTextFormat(Qt.TextFormat.PlainText)
        self.listener_label.setWordWrap(True)
        self.listener_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_layout.addWidget(self.listener_label)
        layout.addWidget(self.status_frame)

        self.enable_controls = QCheckBox("Enable local analyser mode controls (not burner controls)")
        layout.addWidget(self.enable_controls)
        mode_buttons = QHBoxLayout()
        self.meas_button = QPushButton("MEAS…")
        self.standby_button = QPushButton("STANDBY…")
        self.meas_button.clicked.connect(lambda: self._mode("meas"))
        self.standby_button.clicked.connect(lambda: self._mode("standby"))
        mode_buttons.addWidget(self.meas_button)
        mode_buttons.addWidget(self.standby_button)
        layout.addLayout(mode_buttons)

        self.control_label = QLabel("No mode command requested. Start/Stop only controls the reader.")
        self.control_label.setTextFormat(Qt.TextFormat.PlainText)
        self.control_label.setWordWrap(True)
        layout.addWidget(self.control_label)

        self.readings = QLabel("NO — ppm     O₂ — %")
        self.readings.setWordWrap(True)
        self.readings.setStyleSheet("font-size: 28px; font-weight: 600")
        layout.addWidget(self.readings)

        self.additional_readings = QLabel(additional_reading_text(None))
        self.additional_readings.setTextFormat(Qt.TextFormat.PlainText)
        self.additional_readings.setWordWrap(True)
        self.additional_readings.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.additional_readings)

        self.quality = QLabel("No samples")
        self.quality.setTextFormat(Qt.TextFormat.PlainText)
        self.quality.setWordWrap(True)
        layout.addWidget(self.quality)

        self.log_label = QLabel("")
        self.log_label.setTextFormat(Qt.TextFormat.PlainText)
        self.log_label.setWordWrap(True)
        layout.addWidget(self.log_label)
        layout.addStretch()

        self._config_widgets = [
            self.com, refresh, self.host, self.local_ip, self.copy_endpoint, self.port,
            self.directory, browse, self.save_logs, self.simulated, self.dry, self.validated,
            self.transport, self.relay_url, self.paste_pairing, self.relay_key,
        ]
        self.transport.currentIndexChanged.connect(self._tick)
        self.save_logs.toggled.connect(self._tick)
        self.enable_controls.toggled.connect(self._tick)
        self.host.textChanged.connect(self._tick)
        self.port.valueChanged.connect(self._tick)
        self.relay_url.editingFinished.connect(self._normalize_relay_fields)
        self.relay_key.textChanged.connect(self._check_key_conflict)
        self.token.textChanged.connect(self._check_key_conflict)

        # Populate serial ports on launch without opening or probing any instrument.
        self._ports()

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._tick()

    def _copy_with_feedback(self, button, default_label, text):
        if not text:
            return
        QApplication.clipboard().setText(text)
        button.setText("Copied ✓")
        timer = self._copy_timers.get(button)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda b=button, lbl=default_label: b.setText(lbl))
            self._copy_timers[button] = timer
        timer.start(1500)

    def _selected_com_port(self):
        text = self.com.currentText().strip()
        index = self.com.currentIndex()
        if index >= 0 and self.com.itemText(index).strip() == text:
            data = self.com.itemData(index)
            if isinstance(data, str) and data:
                return data
        if " — " in text:
            return text.split(" — ", 1)[0].strip()
        return text

    def _ports(self):
        try:
            from serial.tools.list_ports import comports
            ports = list(comports())
        except Exception:
            return
        current_device = self._selected_com_port()
        self.com.clear()
        matched_index = -1
        for idx, port in enumerate(ports):
            desc = (getattr(port, "description", "") or "").strip()
            if desc and desc.lower() != port.device.lower() and desc.lower() != "n/a":
                display = f"{port.device} — {desc}"
            else:
                display = port.device
            self.com.addItem(display, port.device)
            if current_device and port.device.lower() == current_device.lower():
                matched_index = idx
        if matched_index >= 0:
            self.com.setCurrentIndex(matched_index)
        elif current_device:
            self.com.setCurrentText(current_device)
        elif len(ports) == 1:
            self.com.setCurrentIndex(0)

    def _paste_pairing(self):
        raw = QApplication.clipboard().text()
        if not raw.strip():
            return
        url, key = parse_relay_input(raw, self.relay_key.text())
        if url:
            self.relay_url.setText(url)
        if key:
            self.relay_key.setText(key)
        self._check_key_conflict()

    def _normalize_relay_fields(self):
        if self.transport.currentData() != "relay":
            return
        url, key = parse_relay_input(self.relay_url.text(), self.relay_key.text())
        if url and url != self.relay_url.text():
            self.relay_url.setText(url)
        if key and key != self.relay_key.text():
            self.relay_key.setText(key)
        self._check_key_conflict()

    def _check_key_conflict(self):
        relay = self.transport.currentData() == "relay"
        pub = self.relay_key.text().strip()
        shared = self.token.text().strip()
        if relay and pub and shared and pub == shared:
            self.key_warning.setText(
                "Relay publisher key and Shared key must be different: enter the flow app's "
                "publisher key above, and type this PC's Shared key into the flow app."
            )
            self.key_warning.setVisible(True)
        else:
            self.key_warning.setVisible(False)

    def _folder(self):
        path = QFileDialog.getExistingDirectory(self, "Local analyser logs", self.directory.text())
        if path:
            self.directory.setText(path)

    def _local_ip(self):
        choices = {}
        for adapter in QNetworkInterface.allInterfaces():
            if not adapter.flags() & QNetworkInterface.InterfaceFlag.IsUp:
                continue
            for entry in adapter.addressEntries():
                if entry.ip().protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                    address = entry.ip().toString()
                    choices[f"{adapter.humanReadableName()} · {address}"] = address
        if not choices:
            QMessageBox.information(self, "Local IPv4", "No active IPv4 adapters found")
            return
        selected, ok = QInputDialog.getItem(
            self, "Choose the lab-network adapter",
            "For eduroam, choose the connected Wi-Fi adapter:", list(choices), editable=False,
        )
        if ok:
            self.host.setText(choices[selected])

    def _simulation(self, checked):
        if checked:
            self.validated.setChecked(False)
        self.validated.setEnabled(not checked)

    _STATUS_PALETTES = {
        ("idle", True): ("#23272e", "#3d4450", "#e6edf3", "#9da7b3"),
        ("idle", False): ("#f4f5f7", "#d0d5dd", "#1d2939", "#475467"),
        ("ok", True): ("#102a20", "#1f8854", "#6ee7b7", "#c6f6d5"),
        ("ok", False): ("#ecfdf3", "#12b76a", "#027a48", "#344054"),
        ("bad", True): ("#2d1618", "#c93b37", "#fca5a5", "#f3d0d0"),
        ("bad", False): ("#fef3f2", "#f04438", "#b42318", "#475467"),
        ("busy", True): ("#2b2313", "#b87a14", "#fcd34d", "#e5d5b5"),
        ("busy", False): ("#fffaeb", "#f79009", "#b54708", "#475467"),
    }

    def _apply_status_style(self, text):
        running = bool(self.bridge and self.bridge.running)
        lower = text.lower()
        dark = self.palette().color(self.backgroundRole()).lightness() < 128
        if not running:
            kind = "idle"
        elif any(w in lower for w in ("streaming new", "client connected")):
            kind = "ok"
        elif any(w in lower for w in (
            "denied", "failed", "stopped", "too many", "cannot reach",
            "already connected", "rejected", "timed out", "interrupted",
        )):
            kind = "bad"
        else:
            kind = "busy"
        key = (kind, dark)
        if key == self._status_style_key:
            return
        self._status_style_key = key
        bg, border, fg, sub = self._STATUS_PALETTES[key]
        self.status_frame.setStyleSheet(
            f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 6px; }}"
        )
        self.status.setStyleSheet(f"font-weight: 600; color: {fg}; border: none; background: transparent;")
        self.listener_label.setStyleSheet(f"color: {sub}; border: none; background: transparent;")

    def _start(self):
        try:
            serial_port = self._selected_com_port()
            if not self.simulated.isChecked() and not serial_port:
                raise ValueError("Select the analyser's COM port")
            if self.save_logs.isChecked() and not self.directory.text().strip():
                raise ValueError("Choose a local log directory")
            if self.bridge:
                if not self.bridge.stop():
                    raise ValueError("Previous reader is still stopping")
            relay_url = self.relay_url.text().strip()
            relay_key = self.relay_key.text().strip()
            if self.transport.currentData() == "relay":
                relay_url, relay_key = parse_relay_input(relay_url, relay_key)
                if relay_url != self.relay_url.text():
                    self.relay_url.setText(relay_url)
                if relay_key != self.relay_key.text():
                    self.relay_key.setText(relay_key)
            token = self.token.text().strip()
            self.last_sample = None
            self.bridge = Bridge(
                host=self.host.text().strip(), port=self.port.value(),
                token=token, serial_port=serial_port,
                directory=self.directory.text().strip(), save_logs=self.save_logs.isChecked(),
                simulated=self.simulated.isChecked(),
                validated=self.validated.isChecked(), dry=self.dry.isChecked(),
                on_sample=self.signals.sample.emit, on_status=self.signals.status.emit,
                on_control=self.signals.control.emit,
                transport=self.transport.currentData(), relay_url=relay_url,
                relay_key=relay_key,
            )
            self.control_label.setText("No mode command requested in this reader run.")
            self.status.setText("Reader started. Waiting for samples/client.")
            self.log_label.setText(
                f"Audit log: {self.bridge.log.path}" if self.bridge.log else
                "Stream only: no files saved on this PC. The receiver can log independently."
            )
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Cannot start MEXA reader", str(exc))
        self._tick()

    def _stop(self):
        if self.bridge and not self.bridge.stop():
            self.status.setText("Reader is stopping; wait before closing")
            return
        self.bridge = None
        self.last_sample = None
        self.status.setText("Stopped. Instrument mode unchanged.")
        self._tick()

    def _status(self, text):
        self.status.setText(text)
        self._apply_status_style(text)

    def _control_status(self, text):
        self.control_label.setText(text)
        self.validated.setChecked(False)
        self._tick()

    def _mode(self, mode):
        if not self.enable_controls.isChecked() or not self.bridge or not self.bridge.can_request_mode(mode):
            return
        answer = QMessageBox.question(
            self, f"Request {mode.upper()}?",
            f"Request {mode.upper()} on the analyser? Follow the instrument procedure and check the front panel. "
            "This interrupts live optimiser capture. Recheck and restart the reader before using live optimisation. "
            "A failed or timed-out command is not retried automatically.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.bridge.request_mode(mode)
            self.validated.setChecked(False)
            self.control_label.setText(f"{mode.upper()} queued. Awaiting acknowledgement and reported state.")
        except ValueError as exc:
            self.control_label.setText(str(exc))
        self._tick()

    def _sample(self, packet):
        self.last_sample = ReceivedSample(packet, utc_now(), time.monotonic(), "")
        self._tick()

    def _tick(self):
        running = bool(self.bridge and self.bridge.running)
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        for widget in self._config_widgets:
            widget.setEnabled(not running)
        for widget in (self.directory, self.log_browse):
            widget.setEnabled(not running and self.save_logs.isChecked())
        self.token.setReadOnly(running)
        relay = self.transport.currentData() == "relay"
        for widget in (self.host, self.local_ip, self.copy_endpoint, self.port):
            widget.setEnabled(not running and not relay)
        for widget in (self.relay_url, self.paste_pairing, self.relay_key):
            widget.setEnabled(not running and relay)
        self.connection_form.setRowVisible(self._relay_url_row, relay)
        self.connection_form.setRowVisible(self.relay_key, relay)
        self.connection_form.setRowVisible(self._host_row, not relay)
        self.connection_form.setRowVisible(self.port, not relay)
        self._check_key_conflict()

        host = self.host.text().strip()
        endpoint = f"{host}:{self.port.value()}"
        local_only = host.startswith("127.")
        if relay:
            listener_text = (
                "Wormhole mode: outbound connection only; no local TCP listener. "
                "Start the built-in Wormhole relay in the flow app, then click Paste pairing "
                "(or enter its tunnel code and 4-digit publisher key) here. "
                "Older readers call this Internet relay mode; the connection is compatible. "
                "ws:// numeric loopback URLs are for local testing only."
            )
        else:
            listener_text = (
                (f"Listening on {endpoint}. " if running else f"Not listening. Selected endpoint: {endpoint}. ")
                + ("LOCAL PC ONLY: use Local IPv4 to select Wi-Fi for another PC." if local_only else
                   "Enter this analyser PC address and port on the receiver; a listener alone does not prove network reachability.")
            )
        if self.listener_label.text() != listener_text:
            self.listener_label.setText(listener_text)
        self._apply_status_style(self.status.text())

        for mode, button in (("meas", self.meas_button), ("standby", self.standby_button)):
            button.setEnabled(bool(
                running and self.enable_controls.isChecked() and self.bridge.can_request_mode(mode)
            ))
        if not running:
            self.validated.setEnabled(not self.simulated.isChecked())
        sample = self.last_sample
        readings = reading_text(sample if running else None)
        if self.readings.text() != readings:
            self.readings.setText(readings)
        additional = additional_reading_text(sample if running else None)
        if self.additional_readings.text() != additional:
            self.additional_readings.setText(additional)
        if not sample or not running:
            if self.quality.text() != "No live acquisition":
                self.quality.setText("No live acquisition")
            return
        p = sample.packet
        quality_text = (
            f"Sample {p['seq']} · {p['acquired_at']}\n"
            + (sample.problem(experimental=True) or "Validated dry readings; operator checks still required")
            + ("\n" + ", ".join(p["warnings"]) if p["warnings"] else "")
        )
        if self.quality.text() != quality_text:
            self.quality.setText(quality_text)

    def closeEvent(self, event):
        if self.bridge and not self.bridge.stop():
            event.ignore()
            return
        event.accept()


def main():
    app = QApplication(sys.argv)
    window = BridgeWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
