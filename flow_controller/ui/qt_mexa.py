"""Network analyser connection and acquisition status, independent of burner I/O."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
    QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from mexa_bridge.records import (
    RECEIVER_LOG_REQUIRED, additional_reading_text, default_log_dir,
    reading_text,
)
from mexa_bridge.relay import format_pairing_text, wormhole_code
from mexa_bridge.transport import validate_key
from . import qt_theme as theme
from .qt_widgets import Card, StatusDot, divider, label, mono


def note(text, *, muted=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if muted:
        widget.setStyleSheet(f"color: {theme.TEXT_MUTED}; background: transparent;")
    return widget


def _scrolled(widget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.viewport().setAutoFillBackground(False)
    widget.setAutoFillBackground(False)
    area.setWidget(widget)
    return area


def _set_variant(button, variant):
    if button.property("variant") == variant:
        return
    button.setProperty("variant", variant)
    button.style().unpolish(button)
    button.style().polish(button)


class _StepRow(QWidget):
    """One step in the visual connection pipeline."""

    def __init__(self, title, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(theme.PAD_SM)
        self.dot = StatusDot(theme.TEXT_DIM, diameter=8)
        row.addWidget(self.dot)
        self.title_label = label(title, color=theme.TEXT, size=9, bold=True)
        row.addWidget(self.title_label)
        row.addStretch(1)
        self.detail_label = label("—", color=theme.TEXT_MUTED, size=8, monospace=True)
        row.addWidget(self.detail_label)

    def set_state(self, kind, detail):
        color = {
            "ok": theme.OK,
            "busy": theme.WARN,
            "bad": theme.DANGER_HOVER,
            "idle": theme.TEXT_DIM,
        }.get(kind, theme.TEXT_DIM)
        self.dot.set_color(color)
        if self.detail_label.text() != detail:
            self.detail_label.setText(detail)
        text_color = {
            "ok": theme.OK,
            "busy": theme.WARN,
            "bad": theme.DANGER_TEXT,
            "idle": theme.TEXT_MUTED,
        }.get(kind, theme.TEXT_MUTED)
        self.detail_label.setStyleSheet(f"color: {text_color}; background: transparent;")


class MexaTab(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._copy_timers = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.PAD_MD, theme.PAD_MD, theme.PAD_MD, theme.PAD_MD)
        outer.setSpacing(theme.PAD_MD)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter)

        # ---- Left column: Guided connection setup ---- #
        left_content = QWidget()
        left_layout = QVBoxLayout(left_content)
        left_layout.setContentsMargins(0, 0, theme.PAD_SM, 0)
        left_layout.setSpacing(theme.PAD_MD)

        setup_card = Card(
            "Connection & analyser key",
            index=1,
            collapsible=False,
            help_text=(
                "Run the standalone MEXA-584L reader on the analyser PC, then connect here. "
                "Wormhole uses outbound HTTPS/WSS (port 443) with no firewall rules; "
                "Direct LAN is the backup on an approved local network. Receive-only: no burner commands."
            ),
        )
        left_layout.addWidget(setup_card)

        form = QFormLayout()
        form.setSpacing(theme.PAD_SM)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.connection_form = form
        config = controller.settings

        self.transport = QComboBox()
        self.transport.setMinimumWidth(0)
        self.transport.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.transport.addItem("Wormhole (temporary hosting on this PC)", "host")
        self.transport.addItem("Direct LAN (TCP)", "lan")
        mode = "lan" if controller.temporary_host is None and config.get("transport") == "lan" else "host"
        self.transport.setCurrentIndex(self.transport.findData(mode))
        form.addRow("Mode", self.transport)

        self.host = QLineEdit(config["host"])
        self.host.setMinimumWidth(0)
        self.host.setPlaceholderText("Analyser PC IPv4 (e.g. 10.x.x.x)")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(config["port"])

        self.token = QLineEdit(config["token"])
        self.token.setMinimumWidth(0)
        self.token.setFont(mono(10, bold=True))
        self.token.setPlaceholderText("4 digits shown in the analyser bridge")
        self.token_hint = label("", color=theme.TEXT_MUTED, size=8)
        self.token_hint.setWordWrap(True)
        token_box = QVBoxLayout()
        token_box.setContentsMargins(0, 0, 0, 0)
        token_box.setSpacing(3)
        token_box.addWidget(self.token)
        token_box.addWidget(self.token_hint)

        form.addRow("Analyser IPv4", self.host)
        form.addRow("TCP port", self.port)
        form.addRow("Shared key", token_box)

        self.save_logs = QCheckBox("Save received MEXA logs on this PC")
        self.save_logs.setChecked(config.get("save_logs", True))
        self.save_logs.setToolTip(
            "CSV + raw JSONL. Required for live optimiser capture; optional for display and the normal flow log."
        )
        form.addRow("", self.save_logs)

        self.directory = QLineEdit(config["directory"] or str(default_log_dir()))
        self.directory.setMinimumWidth(0)
        self.browse = QPushButton("Log folder…")
        dir_row = QHBoxLayout()
        dir_row.setSpacing(theme.PAD_SM)
        dir_row.addWidget(self.directory, 1)
        dir_row.addWidget(self.browse)
        form.addRow("Log folder", dir_row)
        setup_card.add_layout(form)

        # Direct LAN / receiver reconnect actions
        self.actions_widget = QWidget()
        actions = QHBoxLayout(self.actions_widget)
        actions.setContentsMargins(0, theme.PAD_XS, 0, 0)
        actions.setSpacing(theme.PAD_SM)
        self.connect_button = QPushButton("Connect MEXA")
        self.disconnect_button = QPushButton("Disconnect")
        self.change_key_button = QPushButton("Change key / logging")
        self.change_key_button.setToolTip(
            "Disconnect the receiver so you can fix the Shared key or logging without restarting Wormhole."
        )
        self.connect_button.clicked.connect(self._connect)
        self.disconnect_button.clicked.connect(controller.disconnect_bridge)
        self.change_key_button.clicked.connect(self._prepare_key_change)
        self.browse.clicked.connect(self._folder)
        actions.addWidget(self.connect_button)
        actions.addWidget(self.disconnect_button)
        actions.addWidget(self.change_key_button)
        actions.addStretch(1)
        setup_card.add(self.actions_widget)

        # ---- Step 2: Wormhole temporary relay card ---- #
        self.host_panel = Card(
            "Temporary Wormhole relay & pairing",
            index=2,
            collapsible=False,
            help_text=(
                "Hosts a private loopback relay and publishes it via Wormhole. "
                "Wormhole can see forwarded measurements. Temporary tunnels have no guaranteed uptime; "
                "keep this PC awake. Each start creates a new URL and publisher key."
            ),
        )
        self.host_consent = QCheckBox("Allow temporary publishing through Wormhole")
        self.host_panel.add(self.host_consent)
        self.host_panel.add(note(
            "Use only where UCL permits Wormhole and data transfer. Enter the analyser PC's 4-digit "
            "Shared key above, then start the relay and copy the pairing details to the analyser PC.",
            muted=True,
        ))

        host_actions = QHBoxLayout()
        host_actions.setSpacing(theme.PAD_SM)
        self.start_host = QPushButton("Start temporary relay")
        self.stop_host = self.start_host
        host_actions.addWidget(self.start_host)
        host_actions.addStretch(1)
        self.host_panel.add_layout(host_actions)

        self.host_status = note("")
        self.host_panel.add(self.host_status)

        # Prominent pairing box for cross-lab readability and 1-click copy
        self.pairing_frame = QFrame()
        self.pairing_frame.setObjectName("MexaPairingBox")
        self.pairing_frame.setStyleSheet(
            f"#MexaPairingBox {{ background-color: {theme.ACCENT_SOFT}; "
            f"border: 1px solid {theme.ACCENT_LINE}; border-radius: {theme.RADIUS_TILE}px; }}"
        )
        pairing_layout = QVBoxLayout(self.pairing_frame)
        pairing_layout.setContentsMargins(theme.PAD_MD, theme.PAD_SM, theme.PAD_MD, theme.PAD_SM)
        pairing_layout.setSpacing(theme.PAD_SM)

        banner_row = QHBoxLayout()
        banner_row.setSpacing(theme.PAD_MD)
        code_col = QVBoxLayout()
        code_col.setSpacing(1)
        code_col.addWidget(label("TUNNEL CODE", color=theme.TEXT_MUTED, size=7, bold=True))
        self.tunnel_code_label = label("—", color=theme.TEXT_BRIGHT, size=13, bold=True, monospace=True)
        self.tunnel_code_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        code_col.addWidget(self.tunnel_code_label)
        banner_row.addLayout(code_col, 1)

        key_col = QVBoxLayout()
        key_col.setSpacing(1)
        key_col.addWidget(label("PUBLISHER KEY", color=theme.TEXT_MUTED, size=7, bold=True))
        self.publisher_code_label = label("—", color=theme.TEXT_BRIGHT, size=13, bold=True, monospace=True)
        self.publisher_code_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        key_col.addWidget(self.publisher_code_label)
        banner_row.addLayout(key_col)
        pairing_layout.addLayout(banner_row)

        pairing_actions = QHBoxLayout()
        pairing_actions.setSpacing(theme.PAD_SM)
        self.copy_pairing = QPushButton("Copy pairing (URL + key)")
        self.copy_pairing.setToolTip(
            "Copy both the Wormhole URL and 4-digit publisher key together for one-click Paste pairing on the analyser PC."
        )
        pairing_actions.addWidget(self.copy_pairing)
        pairing_actions.addStretch(1)
        pairing_layout.addLayout(pairing_actions)

        pairing_layout.addWidget(divider())

        host_form = QFormLayout()
        host_form.setSpacing(theme.PAD_XS + 2)
        host_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.public_url = QLineEdit()
        self.public_url.setMinimumWidth(0)
        self.public_url.setReadOnly(True)
        self.public_url.setFont(mono(9))
        self.public_url.setPlaceholderText("Created when the tunnel registers")
        self.copy_url = QPushButton("Copy URL")
        url_row = QHBoxLayout()
        url_row.setSpacing(theme.PAD_SM)
        url_row.addWidget(self.public_url, 1)
        url_row.addWidget(self.copy_url)
        host_form.addRow("Relay URL", url_row)

        self.publisher_key = QLineEdit()
        self.publisher_key.setMinimumWidth(0)
        self.publisher_key.setReadOnly(True)
        self.publisher_key.setFont(mono(10, bold=True))
        self.copy_publisher = QPushButton("Copy key")
        key_row = QHBoxLayout()
        key_row.setSpacing(theme.PAD_SM)
        key_row.addWidget(self.publisher_key, 1)
        key_row.addWidget(self.copy_publisher)
        host_form.addRow("Publisher key", key_row)
        pairing_layout.addLayout(host_form)

        pairing_layout.addWidget(note(
            "On the analyser PC choose Wormhole, click Paste pairing (or type the tunnel code + publisher key), "
            "and test with Simulation only first. Five wrong publisher keys pause relay access for a minute.",
            muted=True,
        ))
        self.host_panel.add(self.pairing_frame)

        # Collapsible advanced helper section (keeps helper widgets out of the main path)
        self.helper_card = Card("Advanced · Tunnel helper", collapsible=True, collapsed=True)
        self.helper_help = note(
            "Leave blank for automatic Windows x64 download (official Wormhole 0.2.1, 3.6 MB ZIP; "
            "ZIP and executable SHA-256 checked). Manually selected helpers are not hash-checked. "
            "No admin rights or inbound firewall rule is required.",
            muted=True,
        )
        self.helper_card.add(self.helper_help)
        helper_form = QFormLayout()
        self.helper_path = QLineEdit()
        self.helper_path.setMinimumWidth(0)
        self.helper_path.setPlaceholderText("Automatic verified download, or select official wormhole.exe")
        self.helper_browse = QPushButton("Select helper…")
        helper_row = QHBoxLayout()
        helper_row.setSpacing(theme.PAD_SM)
        helper_row.addWidget(self.helper_path, 1)
        helper_row.addWidget(self.helper_browse)
        helper_form.addRow("Helper", helper_row)
        self.helper_card.add_layout(helper_form)
        self.host_panel.add(self.helper_card)

        left_layout.addWidget(self.host_panel)
        left_layout.addStretch(1)

        # ---- Right column: Link status pipeline & live readings ---- #
        right_content = QWidget()
        right_layout = QVBoxLayout(right_content)
        right_layout.setContentsMargins(theme.PAD_SM, 0, 0, 0)
        right_layout.setSpacing(theme.PAD_MD)

        status_card = Card("Link status & diagnostics", collapsible=False)
        self._header_dot = StatusDot(theme.TEXT_DIM, diameter=8)
        self._header_state = label("Disconnected", color=theme.TEXT_MUTED, size=8, bold=True)
        status_card.add_header_widget(self._header_dot)
        status_card.add_header_widget(self._header_state)

        self._step_transport = _StepRow("Wormhole tunnel")
        self._step_peer = _StepRow("Analyser PC paired")
        self._step_auth = _StepRow("Shared key verified")
        self._step_data = _StepRow("Fresh measurements")
        for step in (self._step_transport, self._step_peer, self._step_auth, self._step_data):
            status_card.add(step)

        status_card.add(divider())
        self.network = note(controller.link_status)
        self.network.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_card.add(self.network)
        self.action_hint = label("", color=theme.WARN, size=8)
        self.action_hint.setWordWrap(True)
        self.action_hint.setVisible(False)
        status_card.add(self.action_hint)
        self.connection_help = note("", muted=True)
        status_card.add(self.connection_help)
        right_layout.addWidget(status_card)

        self.lan_help = (
            "For Direct LAN, both address fields must use the analyser PC's active adapter IP, not 127.0.0.1. "
            "A TCP connection timeout occurs before the key is checked. Verify the bridge is started and "
            "the analyser PC firewall/network permits this port; do not disable the firewall."
        )

        readings_card = Card("Live analyser readings", collapsible=False)
        self.readings = note("NO — ppm   ·   O₂ — %")
        self.readings.setObjectName("SectionTitle")
        self.readings.setFont(mono(18, bold=True))
        self.readings.setStyleSheet(f"font-size: {theme.font_pt(18)}pt; background: transparent;")
        readings_card.add(self.readings)

        self.quality = note("")
        readings_card.add(self.quality)
        readings_card.add(divider())

        self.additional_readings = note(additional_reading_text(None))
        self.additional_readings.setFont(mono(9))
        self.additional_readings.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        readings_card.add(self.additional_readings)

        readings_card.add(divider())
        self.status = note(controller.status)
        readings_card.add(self.status)
        self.log_label = note("", muted=True)
        self.log_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        readings_card.add(self.log_label)

        readings_card.add(note(
            "Fresh out-of-range readings remain visible with INVALID flags for diagnostics, not optimisation. "
            "Keep both PC clocks synchronised. NO is not total NOx; verify dry basis and NH3/H2 sampling "
            "before using results. Direct LAN is unencrypted; Wormhole uses WSS (the provider can see forwarded data).",
            muted=True,
        ))
        right_layout.addWidget(readings_card)
        right_layout.addStretch(1)

        splitter.addWidget(_scrolled(left_content))
        splitter.addWidget(_scrolled(right_content))
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)

        # ---- Signal wiring ---- #
        self._dirty = False
        self.host_consent.toggled.connect(self.refresh)
        self.start_host.clicked.connect(self._toggle_host)
        self.helper_browse.clicked.connect(self._helper_folder)
        self.copy_url.clicked.connect(lambda: self._copy_with_feedback(self.copy_url, "Copy URL", self.public_url.text()))
        self.copy_publisher.clicked.connect(
            lambda: self._copy_with_feedback(self.copy_publisher, "Copy key", self.publisher_key.text())
        )
        self.copy_pairing.clicked.connect(
            lambda: self._copy_with_feedback(
                self.copy_pairing,
                "Copy pairing (URL + key)",
                format_pairing_text(self.public_url.text(), self.publisher_key.text()),
            )
        )
        self.token.textChanged.connect(self._update_token_hint)
        self.token.returnPressed.connect(self._submit_primary)
        self.host.returnPressed.connect(self._submit_primary)
        controller.changed.connect(self.refresh)
        self.save_logs.toggled.connect(self._logging_choice)
        self.transport.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if self._dirty:
            self._dirty = False
            self.refresh()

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

    def _submit_primary(self):
        if self.connect_button.isEnabled() and self.connect_button.isVisible():
            self._connect()
        elif self.transport.currentData() == "host" and self.controller.temporary_host is None and self.start_host.isEnabled():
            self._start_host()

    def _prepare_key_change(self):
        if self.controller.client is not None:
            self.controller.disconnect_bridge()
        self.token.setFocus()
        self.token.selectAll()

    def _update_token_hint(self):
        raw = self.token.text().strip()
        pub = self.controller.host_status.publisher_key
        if not raw:
            self.token_hint.setText("Read the 4-digit Shared key shown on the analyser PC")
            self.token_hint.setStyleSheet(f"color: {theme.TEXT_MUTED}; background: transparent;")
            return
        if pub and raw == pub:
            self.token_hint.setText("Matches this PC's publisher key — enter the analyser PC's Shared key instead")
            self.token_hint.setStyleSheet(f"color: {theme.DANGER_TEXT}; background: transparent;")
            return
        try:
            validate_key(raw)
        except ValueError as exc:
            self.token_hint.setText(str(exc))
            self.token_hint.setStyleSheet(f"color: {theme.WARN}; background: transparent;")
        else:
            self.token_hint.setText("✓ Key format valid")
            self.token_hint.setStyleSheet(f"color: {theme.OK}; background: transparent;")

    def _connect(self):
        try:
            if self.save_logs.isChecked() and not self.directory.text().strip():
                raise ValueError("Choose a local received-data log directory")
            key = self.token.text().strip()
            if self.transport.currentData() == "host":
                self.controller.connect_temporary_host(
                    key, self.directory.text().strip(), save_logs=self.save_logs.isChecked()
                )
                return
            self.controller.connect_bridge(
                self.host.text().strip(), self.port.value(), key,
                self.directory.text().strip(), save_logs=self.save_logs.isChecked(),
                transport="lan",
            )
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def _toggle_host(self):
        if self.controller.temporary_host is not None:
            self.controller.stop_temporary_host()
        else:
            self._start_host()

    def _start_host(self):
        if not self.host_consent.isChecked():
            self.host_status.setText("Confirm that publishing through Wormhole is permitted before starting.")
            return
        try:
            self.controller.start_temporary_host(
                self.token.text().strip(), self.directory.text().strip(),
                save_logs=self.save_logs.isChecked(),
                executable=self.helper_path.text().strip(),
            )
        except (ValueError, OSError) as exc:
            self.host_status.setText(str(exc))

    def _helper_folder(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select official Wormhole executable", self.helper_path.text())
        if path:
            self.helper_path.setText(path)

    def _folder(self):
        path = QFileDialog.getExistingDirectory(self, "Received analyser logs", self.directory.text())
        if path:
            self.directory.setText(path)

    def _logging_choice(self, checked):
        self.controller.settings["save_logs"] = checked
        self.refresh()

    def _refresh_pipeline(self, host_mode):
        c = self.controller
        state = c.connection_state
        connected = c.client is not None
        hosting = c.temporary_host is not None
        link_lower = c.link_status.lower()
        sample = c.latest

        header_map = {
            "live": ("ok", "Live"),
            "simulated": ("ok", "Simulation"),
            "warning": ("busy", "Analyser not ready"),
            "authenticated": ("busy", "Waiting for sample…"),
            "waiting_peer": ("busy", "Waiting for analyser PC"),
            "connecting": ("busy", "Connecting…"),
            "starting_host": ("busy", "Starting relay…"),
            "host_ready": ("busy", "Tunnel ready (paused)"),
            "error": ("bad", "Link issue"),
            "disconnected": ("idle", "Disconnected"),
        }
        badge_kind, badge_text = header_map.get(state, ("idle", "Disconnected"))
        self._header_dot.set_color({
            "ok": theme.OK, "busy": theme.WARN, "bad": theme.DANGER_HOVER, "idle": theme.TEXT_DIM,
        }[badge_kind])
        self._header_state.setText(badge_text)
        self._header_state.setStyleSheet(
            f"color: { {'ok': theme.OK, 'busy': theme.WARN, 'bad': theme.DANGER_TEXT, 'idle': theme.TEXT_MUTED}[badge_kind] }; "
            "background: transparent;"
        )

        self._step_peer.setVisible(host_mode)
        if host_mode:
            self._step_transport.title_label.setText("Wormhole tunnel")
            hs = c.host_status.state
            if hosting and hs == "ready":
                code = wormhole_code(c.host_status.public_url) or "registered"
                self._step_transport.set_state("ok", code)
            elif hosting and hs in ("starting", "reconnecting"):
                self._step_transport.set_state("busy", "starting…" if hs == "starting" else "reconnecting…")
            elif hosting and hs == "stopping":
                self._step_transport.set_state("busy", "stopping…")
            elif hs == "failed":
                self._step_transport.set_state("bad", "failed")
            else:
                self._step_transport.set_state("idle", "stopped")

            if not connected:
                self._step_peer.set_state("idle", "waiting" if hosting and hs == "ready" else "—")
            elif state in ("live", "simulated", "warning", "authenticated"):
                self._step_peer.set_state("ok", "paired")
            elif "shared key" in link_lower or "analyser authentication failed" in link_lower:
                self._step_peer.set_state("ok", "paired")
            elif "waiting for analyser" in link_lower or "other pc disconnected" in link_lower:
                self._step_peer.set_state("busy", "waiting for bridge")
            elif state == "error":
                self._step_peer.set_state("bad", "error")
            else:
                self._step_peer.set_state("busy", "joining…")
        else:
            self._step_transport.title_label.setText("TCP connection")
            if not connected:
                self._step_transport.set_state("idle", "disconnected")
            elif state in ("live", "simulated", "warning", "authenticated") or "tcp reached" in link_lower:
                self._step_transport.set_state("ok", f"{c.settings['host']}:{c.settings['port']}")
            elif "before authentication" in link_lower or state == "error":
                self._step_transport.set_state("bad", "unreachable")
            else:
                self._step_transport.set_state("busy", "connecting…")

        # Shared key authentication step
        if not connected:
            self._step_auth.set_state("idle", "—")
        elif state in ("live", "simulated", "warning", "authenticated"):
            self._step_auth.set_state("ok", "verified")
        elif "shared key" in link_lower or "authentication failed" in link_lower or "tcp reached" in link_lower:
            self._step_auth.set_state("bad", "key mismatch")
        elif state == "waiting_peer":
            self._step_auth.set_state("idle", "pending peer")
        else:
            self._step_auth.set_state("busy", "pending")

        # Fresh data step
        if not connected:
            self._step_data.set_state("idle", "—")
        elif sample is None:
            self._step_data.set_state("busy" if state == "authenticated" else "idle",
                                      "waiting…" if state == "authenticated" else "—")
        elif sample.freshness_problem():
            self._step_data.set_state("bad", "stale / clock")
        elif sample.problem():
            self._step_data.set_state("busy", sample.packet["state"])
        elif sample.packet["simulated"]:
            self._step_data.set_state("ok", "simulation")
        else:
            self._step_data.set_state("ok", "live")

        # Actionable recovery hint
        hint = ""
        if host_mode and hosting and c.host_status.state == "ready":
            if "shared key" in link_lower or "analyser authentication failed" in link_lower:
                hint = ("Shared key did not match the analyser PC. Click 'Change key / logging' on the left "
                        "to fix the 4-digit key without restarting the Wormhole tunnel.")
            elif not connected:
                hint = ("Temporary relay is still running with the same URL and publisher key. "
                        "Update Shared key or logging above, then click 'Reconnect MEXA'.")
        if hint:
            self.action_hint.setText(hint)
            self.action_hint.setVisible(True)
        else:
            self.action_hint.setVisible(False)

    def refresh(self):
        win = self.window()
        if win is not self and win.isVisible() and not self.isVisible():
            self._dirty = True
            return
        self._dirty = False
        c = self.controller
        connected = c.client is not None
        hosting = c.temporary_host is not None
        host_mode = self.transport.currentData() == "host"
        host_ready = hosting and c.host_status.state == "ready"
        pending = hosting and c.host_status.state in ("starting", "stopping")

        self.connect_button.setEnabled(not connected and (not host_mode or host_ready))
        self.connect_button.setText("Reconnect MEXA" if (host_mode and host_ready) else "Connect MEXA")
        self.disconnect_button.setEnabled(connected)

        # In Wormhole mode, hide Connect/Disconnect until the tunnel is actually ready
        # so the operator isn't confused by permanently disabled buttons before starting.
        self.connect_button.setVisible(not host_mode or (host_ready and not connected))
        self.disconnect_button.setVisible(not host_mode)
        self.change_key_button.setVisible(host_mode and host_ready and connected)
        self.change_key_button.setEnabled(host_mode and host_ready and connected)
        self.actions_widget.setVisible(not host_mode or host_ready)
        _set_variant(self.connect_button, "accent" if self.connect_button.isEnabled() else "")

        self.transport.setEnabled(not connected and not hosting)
        for widget in (self.token, self.save_logs):
            widget.setEnabled(not connected and not pending)
        for widget in (self.host, self.port):
            widget.setEnabled(not connected and not host_mode)
            self.connection_form.setRowVisible(widget, not host_mode)

        self.host_panel.setVisible(host_mode)
        self.start_host.setText("Stop temporary relay" if hosting else "Start temporary relay")
        self.start_host.setEnabled(
            (c.host_status.state != "stopping") if hosting else
            (host_mode and not connected and self.host_consent.isChecked())
        )
        _set_variant(self.start_host, "danger" if hosting else ("accent" if self.start_host.isEnabled() else ""))

        for widget in (self.host_consent, self.helper_path, self.helper_browse):
            widget.setEnabled(not hosting and not connected)

        url = c.host_status.public_url
        pub_key = c.host_status.publisher_key
        if self.public_url.text() != url:
            self.public_url.setText(url)
            self.public_url.setCursorPosition(0)
        if self.publisher_key.text() != pub_key:
            self.publisher_key.setText(pub_key)
        self.tunnel_code_label.setText(wormhole_code(url) or ("ready" if url else "—"))
        self.publisher_code_label.setText(pub_key or "—")
        has_url = bool(url)
        has_key = bool(pub_key)
        self.copy_url.setEnabled(has_url)
        self.copy_publisher.setEnabled(has_key)
        self.copy_pairing.setEnabled(has_url and has_key)
        _set_variant(self.copy_pairing, "accent" if (has_url and has_key) else "")
        self.host_status.setText(c.host_status.message)

        help_text = (
            ("Wormhole: the flow receiver connects to its own private relay. The analyser uses the public WSS URL. "
             "Both PCs need approved outbound HTTPS/WSS 443 to Wormhole. "
             "Stopping the host disconnects MEXA and invalidates live capture, but does not change burner settings.")
            if host_mode else self.lan_help
        )
        if self.connection_help.text() != help_text:
            self.connection_help.setText(help_text)

        for widget in (self.directory, self.browse):
            widget.setEnabled(not connected and not pending and self.save_logs.isChecked())

        self._update_token_hint()
        self._refresh_pipeline(host_mode)

        if self.status.text() != c.status:
            self.status.setText(c.status)
        if self.network.text() != c.link_status:
            self.network.setText(c.link_status)
        log_text = (
            f"Receiving audit log: {c.log.path}" if c.log else
            ("Live display only: receiver CSV/JSONL logging is off. The normal flow logger is independent."
             if connected else "No receiver log open")
        )
        if self.log_label.text() != log_text:
            self.log_label.setText(log_text)

        sample = c.latest
        readings = reading_text(sample)
        if self.readings.text() != readings:
            self.readings.setText(readings)
        reading_color = theme.TEXT_BRIGHT
        if sample is not None and not sample.freshness_problem():
            if sample.problem():
                reading_color = theme.WARN
            elif sample.packet["simulated"]:
                reading_color = theme.SKY
            else:
                reading_color = theme.OK
        self.readings.setStyleSheet(
            f"font-size: {theme.font_pt(18)}pt; color: {reading_color}; background: transparent;"
        )

        additional = additional_reading_text(sample)
        if self.additional_readings.text() != additional:
            self.additional_readings.setText(additional)
        if sample is None:
            if self.quality.text() != "No fresh analyser reading":
                self.quality.setText("No fresh analyser reading")
            return
        p = sample.packet
        quality_text = (
            f"Sample {p['seq']} · {p['acquired_at']}\n"
            + (sample.problem(experimental=True) or
               ("Eligible for operator-confirmed live capture" if sample.log_path else RECEIVER_LOG_REQUIRED))
            + ("\n" + ", ".join(p["warnings"]) if p["warnings"] else "")
        )
        if self.quality.text() != quality_text:
            self.quality.setText(quality_text)
