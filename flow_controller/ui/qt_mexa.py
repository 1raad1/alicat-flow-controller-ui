"""Network analyser connection and acquisition status, independent of burner I/O."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from mexa_bridge.records import (
    RECEIVER_LOG_REQUIRED, additional_reading_text, default_log_dir,
    reading_text,
)
from mexa_bridge.relay import format_pairing_text, wormhole_code
from mexa_bridge.transport import validate_key
from mexa_bridge.wormhole import fixed_name
from ..core import mexa_prefs
from . import qt_theme as theme
from .qt_widgets import (
    Card, StatusDot, divider, label, mono, scrolled, set_text_color,
    set_variant,
)


def note(text, *, muted=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if muted:
        set_text_color(widget, theme.TEXT_MUTED)
    return widget


def _step_colors(kind):
    return {
        "ok": (theme.OK, theme.OK),
        "busy": (theme.WARN, theme.WARN),
        "bad": (theme.DANGER_HOVER, theme.DANGER_TEXT),
    }.get(kind, (theme.TEXT_DIM, theme.TEXT_MUTED))


def _set_text_if_changed(widget, text):
    if widget.text() != text:
        widget.setText(text)


class _StepRow(QWidget):
    """One step in the visual connection pipeline."""

    def __init__(self, title, parent=None):
        super().__init__(parent)
        self._state = None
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
        state = (kind, detail)
        if state == self._state:
            return
        self._state = state
        dot_color, text_color = _step_colors(kind)
        self.dot.set_color(dot_color)
        _set_text_if_changed(self.detail_label, detail)
        set_text_color(self.detail_label, text_color)


def _field_with_button(widget, button):
    box = QHBoxLayout()
    box.setSpacing(theme.PAD_SM)
    box.addWidget(widget, 1)
    box.addWidget(button)
    return box


def _banner_column(heading):
    col = QVBoxLayout()
    col.setSpacing(1)
    col.addWidget(label(heading, color=theme.TEXT_MUTED, size=7, bold=True))
    value = label("—", color=theme.TEXT_BRIGHT, size=13, bold=True, monospace=True)
    value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    col.addWidget(value)
    return col, value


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
        form.addRow("Log folder", _field_with_button(self.directory, self.browse))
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
                "keep this PC awake. Each start creates a new publisher key, and a new URL unless a "
                "fixed address is set."
            ),
        )
        self.host_consent = QCheckBox("Allow temporary publishing through Wormhole")
        self.host_panel.add(self.host_consent)
        self.host_panel.add(note(
            "Use only where UCL permits Wormhole and data transfer. Enter the analyser PC's 4-digit "
            "Shared key above, then start the relay and copy the pairing details to the analyser PC.",
            muted=True,
        ))

        # A fixed address: the same tunnel name after a dropped link and in the next session.
        self._prefs = mexa_prefs.load()
        self._account_checked = False
        fixed_form = QFormLayout()
        fixed_form.setSpacing(theme.PAD_XS + 2)
        fixed_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.fixed_name = QLineEdit(self._prefs.get("wormhole_fixed_name", ""))
        self.fixed_name.setMinimumWidth(0)
        self.fixed_name.setFont(mono(10))
        self.fixed_name.setMaxLength(32)
        self.fixed_name.setPlaceholderText("Optional name, e.g. rig-7k2m9x (blank: new random address)")
        self.fixed_name.setToolTip(
            "3–32 lowercase letters, digits or hyphens. The address becomes wss://<name>.wormhole.bar/mexa. "
            "Anyone who knows the address can try publisher keys, so use a name that is hard to guess."
        )
        self.sign_in = QPushButton("Sign in with GitHub…")
        self.sign_in.setToolTip(
            "Opens the browser for Wormhole's own GitHub sign-in (read-only profile access). "
            "Needed once on this PC before a fixed address can be used."
        )
        fixed_form.addRow("Fixed address", _field_with_button(self.fixed_name, self.sign_in))
        self.host_panel.add_layout(fixed_form)
        self.fixed_hint = note("", muted=True)
        self.host_panel.add(self.fixed_hint)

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
        code_col, self.tunnel_code_label = _banner_column("TUNNEL CODE")
        key_col, self.publisher_code_label = _banner_column("PUBLISHER KEY")
        banner_row.addLayout(code_col, 1)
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
        host_form.addRow("Relay URL", _field_with_button(self.public_url, self.copy_url))

        self.publisher_key = QLineEdit()
        self.publisher_key.setMinimumWidth(0)
        self.publisher_key.setReadOnly(True)
        self.publisher_key.setFont(mono(10, bold=True))
        self.copy_publisher = QPushButton("Copy key")
        host_form.addRow("Publisher key", _field_with_button(self.publisher_key, self.copy_publisher))
        self.copy_older_publisher = QPushButton("Copy long key")
        self.copy_older_publisher.setToolTip(
            "A bridge installed before 10 December 2026 refuses the 4-digit publisher key. "
            "Paste this long key into its Relay publisher key box instead."
        )
        host_form.addRow("Older bridge", _field_with_button(
            note("Bridge says the key must be 32–128 characters? It is an older build.", muted=True),
            self.copy_older_publisher,
        ))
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
        helper_form.addRow("Helper", _field_with_button(self.helper_path, self.helper_browse))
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

        splitter.addWidget(scrolled(left_content))
        splitter.addWidget(scrolled(right_content))
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)

        # ---- Signal wiring ---- #
        self._dirty = False
        self._reading_color = None
        self.host_consent.toggled.connect(self.refresh)
        self.start_host.clicked.connect(self._toggle_host)
        self.sign_in.clicked.connect(
            lambda: self.controller.sign_in_wormhole(self.helper_path.text().strip()))
        self.fixed_name.returnPressed.connect(self._submit_primary)
        self.helper_browse.clicked.connect(self._helper_folder)
        self.copy_url.clicked.connect(lambda: self._copy_with_feedback(self.copy_url, "Copy URL", self.public_url.text()))
        self.copy_publisher.clicked.connect(
            lambda: self._copy_with_feedback(self.copy_publisher, "Copy key", self.publisher_key.text())
        )
        self.copy_older_publisher.clicked.connect(
            lambda: self._copy_with_feedback(
                self.copy_older_publisher, "Copy long key", self.controller.host_status.older_publisher_key)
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
        if not self._account_checked:
            # Reads the helper's sign-in state once; contacts nothing and downloads nothing.
            self._account_checked = True
            self.controller.check_wormhole_account(self.helper_path.text().strip())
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
            text, color = "Read the 4-digit Shared key shown on the analyser PC", theme.TEXT_MUTED
        elif pub and raw == pub:
            text, color = "Matches this PC's publisher key — enter the analyser PC's Shared key instead", theme.DANGER_TEXT
        else:
            try:
                validate_key(raw)
            except ValueError as exc:
                text, color = str(exc), theme.WARN
            else:
                text, color = "✓ Key format valid", theme.OK
        _set_text_if_changed(self.token_hint, text)
        set_text_color(self.token_hint, color)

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
            # The helper itself says whether this PC is signed in; no guess is made here.
            name = fixed_name(self.fixed_name.text())
            self.controller.start_temporary_host(
                self.token.text().strip(), self.directory.text().strip(),
                save_logs=self.save_logs.isChecked(),
                executable=self.helper_path.text().strip(),
                fixed_name=name,
            )
        except (ValueError, OSError) as exc:
            self.host_status.setText(str(exc))
            return
        _set_text_if_changed(self.fixed_name, name)
        if name != self._prefs.get("wormhole_fixed_name", ""):
            self._prefs = {"wormhole_fixed_name": name} if name else {}
            mexa_prefs.save(self._prefs)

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

    _HEADER_STATES = {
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
    _PAIRED_STATES = frozenset({"live", "simulated", "warning", "authenticated"})

    def _transport_and_peer_steps(self, host_mode, state, connected, hosting, link_lower, clock_issue):
        c = self.controller
        self._step_peer.setVisible(host_mode)
        if not host_mode:
            _set_text_if_changed(self._step_transport.title_label, "TCP connection")
            if not connected:
                step = ("idle", "disconnected")
            elif state in self._PAIRED_STATES or "tcp reached" in link_lower:
                step = ("ok", f"{c.settings['host']}:{c.settings['port']}")
            elif "before authentication" in link_lower or state == "error":
                step = ("bad", "unreachable")
            else:
                step = ("busy", "connecting…")
            self._step_transport.set_state(*step)
            return

        _set_text_if_changed(self._step_transport.title_label, "Wormhole tunnel")
        hs = c.host_status.state
        if hosting and hs == "ready":
            t_step = ("ok", wormhole_code(c.host_status.public_url) or "registered")
        elif hosting and hs in ("starting", "reconnecting", "stopping"):
            t_step = ("busy", f"{hs}…")
        elif hs == "failed":
            t_step = ("bad", "failed")
        else:
            t_step = ("idle", "stopped")
        self._step_transport.set_state(*t_step)

        if not connected:
            p_step = ("idle", "waiting" if hosting and hs == "ready" else "—")
        elif (state in self._PAIRED_STATES or clock_issue
              or "shared key" in link_lower or "analyser authentication failed" in link_lower):
            p_step = ("ok", "paired")
        elif "waiting for analyser" in link_lower or "other pc disconnected" in link_lower:
            p_step = ("busy", "waiting for bridge")
        elif state == "error":
            p_step = ("bad", "error")
        else:
            p_step = ("busy", "joining…")
        self._step_peer.set_state(*p_step)

    def _auth_and_data_steps(self, state, connected, link_lower, clock_issue, sample, freshness):
        if not connected:
            auth_step, data_step = ("idle", "—"), ("idle", "—")
        else:
            if clock_issue or state in self._PAIRED_STATES:
                auth_step = ("ok", "verified")
            elif any(k in link_lower for k in ("shared key", "authentication failed", "tcp reached")):
                auth_step = ("bad", "key mismatch")
            elif state == "waiting_peer":
                auth_step = ("idle", "pending peer")
            else:
                auth_step = ("busy", "pending")

            if clock_issue:
                data_step = ("bad", "PC clocks differ")
            elif sample is None:
                data_step = ("busy", "waiting…") if state == "authenticated" else ("idle", "—")
            elif freshness:
                data_step = ("bad", "stale / clock")
            elif sample.problem(freshness=freshness):
                data_step = ("busy", sample.packet["state"])
            elif sample.packet["simulated"]:
                data_step = ("ok", "simulation")
            else:
                data_step = ("ok", "live")
        self._step_auth.set_state(*auth_step)
        self._step_data.set_state(*data_step)

    def _recovery_hint(self, host_mode, connected, hosting, link_lower, clock_issue, freshness):
        if clock_issue or "clocks disagree" in freshness:
            return ("The link and key are working, but the two PC clocks differ by more than the limit; "
                    "the status line says by how much. Sync the clock on both PCs in Windows "
                    "Settings > Time & language > Date & time > Sync now. The receiver retries by itself.")
        if host_mode and hosting and self.controller.host_status.state == "ready":
            if "shared key" in link_lower or "analyser authentication failed" in link_lower:
                return ("Shared key did not match the analyser PC. Click 'Change key / logging' on the left "
                        "to fix the 4-digit key without restarting the Wormhole tunnel.")
            if not connected:
                return ("Temporary relay is still running with the same URL and publisher key. "
                        "Update Shared key or logging above, then click 'Reconnect MEXA'.")
        return ""

    def _refresh_pipeline(self, host_mode, sample, freshness):
        c = self.controller
        state = c.connection_state
        connected = c.client is not None
        hosting = c.temporary_host is not None
        link_lower = c.link_status.lower()
        # The relay refuses readings whose timestamps are outside the limits. The
        # link and the key are then fine; it is the two PC clocks that differ.
        clock_issue = connected and "stale or future" in link_lower

        badge_kind, badge_text = self._HEADER_STATES.get(state, ("idle", "Disconnected"))
        dot_color, text_color = _step_colors(badge_kind)
        self._header_dot.set_color(dot_color)
        _set_text_if_changed(self._header_state, badge_text)
        set_text_color(self._header_state, text_color)

        self._transport_and_peer_steps(host_mode, state, connected, hosting, link_lower, clock_issue)
        self._auth_and_data_steps(state, connected, link_lower, clock_issue, sample, freshness)

        hint = self._recovery_hint(host_mode, connected, hosting, link_lower, clock_issue, freshness)
        if hint:
            _set_text_if_changed(self.action_hint, hint)
        self.action_hint.setVisible(bool(hint))

    def _refresh_controls(self, host_mode, connected, hosting, host_ready, pending):
        c = self.controller
        self.connect_button.setEnabled(not connected and (not host_mode or host_ready))
        _set_text_if_changed(self.connect_button, "Reconnect MEXA" if (host_mode and host_ready) else "Connect MEXA")
        self.disconnect_button.setEnabled(connected)

        # In Wormhole mode, hide Connect/Disconnect until the tunnel is actually ready
        # so the operator isn't confused by permanently disabled buttons before starting.
        self.connect_button.setVisible(not host_mode or (host_ready and not connected))
        self.disconnect_button.setVisible(not host_mode)
        show_change_key = host_mode and host_ready and connected
        self.change_key_button.setVisible(show_change_key)
        self.change_key_button.setEnabled(show_change_key)
        self.actions_widget.setVisible(not host_mode or host_ready)
        set_variant(self.connect_button, "accent" if self.connect_button.isEnabled() else "")

        self.transport.setEnabled(not connected and not hosting)
        for widget in (self.token, self.save_logs):
            widget.setEnabled(not connected and not pending)
        for widget in (self.host, self.port):
            widget.setEnabled(not connected and not host_mode)
            self.connection_form.setRowVisible(widget, not host_mode)
        for widget in (self.directory, self.browse):
            widget.setEnabled(not connected and not pending and self.save_logs.isChecked())

        self.host_panel.setVisible(host_mode)
        _set_text_if_changed(self.start_host, "Stop temporary relay" if hosting else "Start temporary relay")
        self.start_host.setEnabled(
            (c.host_status.state != "stopping") if hosting else
            (host_mode and not connected and self.host_consent.isChecked())
        )
        set_variant(self.start_host, "danger" if hosting else ("accent" if self.start_host.isEnabled() else ""))
        for widget in (self.host_consent, self.helper_path, self.helper_browse, self.fixed_name):
            widget.setEnabled(not hosting and not connected)
        self.sign_in.setEnabled(not hosting and not connected and not c.wormhole_account_busy)
        if c.wormhole_account_message:
            account = c.wormhole_account_message
        elif c.wormhole_account:
            account = f"Signed in to Wormhole as {c.wormhole_account}."
        else:
            account = "" if c.wormhole_account is None else "Not signed in to Wormhole on this PC yet."
        _set_text_if_changed(self.fixed_hint, (
            "With a name, the tunnel keeps one address after a dropped link and between sessions, so the "
            "analyser bridge reconnects by itself. It needs a one-time GitHub sign-in on this PC. "
            "A Wormhole account holds 3 names for good, so choose one and keep it. " + account).strip())

    def _refresh_pairing(self, host_mode):
        hs = self.controller.host_status
        url, pub_key = hs.public_url, hs.publisher_key
        if self.public_url.text() != url:
            self.public_url.setText(url)
            self.public_url.setCursorPosition(0)
        _set_text_if_changed(self.publisher_key, pub_key)
        _set_text_if_changed(self.tunnel_code_label, wormhole_code(url) or ("ready" if url else "—"))
        _set_text_if_changed(self.publisher_code_label, pub_key or "—")
        has_url, has_key = bool(url), bool(pub_key)
        self.copy_url.setEnabled(has_url)
        self.copy_publisher.setEnabled(has_key)
        self.copy_older_publisher.setEnabled(bool(hs.older_publisher_key))
        self.copy_pairing.setEnabled(has_url and has_key)
        set_variant(self.copy_pairing, "accent" if (has_url and has_key) else "")
        _set_text_if_changed(self.host_status, hs.message)

        help_text = (
            ("Wormhole: the flow receiver connects to its own private relay. The analyser uses the public WSS URL. "
             "Both PCs need approved outbound HTTPS/WSS 443 to Wormhole. "
             "Stopping the host disconnects MEXA and invalidates live capture, but does not change burner settings.")
            if host_mode else self.lan_help
        )
        _set_text_if_changed(self.connection_help, help_text)

    def _refresh_readings(self, connected, sample, freshness):
        c = self.controller
        _set_text_if_changed(self.status, c.status)
        _set_text_if_changed(self.network, c.link_status)
        log_text = (
            f"Receiving audit log: {c.log.path}" if c.log else
            ("Live display only: receiver CSV/JSONL logging is off. The normal flow logger is independent."
             if connected else "No receiver log open")
        )
        _set_text_if_changed(self.log_label, log_text)
        _set_text_if_changed(self.readings, reading_text(sample))
        reading_color = theme.TEXT_BRIGHT
        if sample is not None and not freshness:
            if sample.problem(freshness=freshness):
                reading_color = theme.WARN
            elif sample.packet["simulated"]:
                reading_color = theme.SKY
            else:
                reading_color = theme.OK
        if reading_color != self._reading_color:
            self._reading_color = reading_color
            self.readings.setStyleSheet(
                f"font-size: {theme.font_pt(18)}pt; color: {reading_color}; background: transparent;"
            )
        _set_text_if_changed(self.additional_readings, additional_reading_text(sample))
        if sample is None:
            _set_text_if_changed(self.quality, "No fresh analyser reading")
            return
        p = sample.packet
        quality_text = (
            f"Sample {p['seq']} · {p['acquired_at']}\n"
            + (sample.problem(experimental=True, freshness=freshness) or
               ("Eligible for operator-confirmed live capture" if sample.log_path else RECEIVER_LOG_REQUIRED))
            + ("\n" + ", ".join(p["warnings"]) if p["warnings"] else "")
        )
        _set_text_if_changed(self.quality, quality_text)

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
        sample = c.latest
        freshness = sample.freshness_problem() if sample is not None else ""

        self._refresh_controls(host_mode, connected, hosting, host_ready, pending)
        self._refresh_pairing(host_mode)
        self._update_token_hint()
        self._refresh_pipeline(host_mode, sample, freshness)
        self._refresh_readings(connected, sample, freshness)
