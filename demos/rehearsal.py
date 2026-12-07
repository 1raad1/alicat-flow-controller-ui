"""Rehearse a Bayesian campaign in the real application against a dummy rig.

    python demos/rehearsal.py

This starts the normal Flow Controller window. Every screen, check, message and
calculation is the application's own, so the steps are the ones used at the
rig. Only the hardware is replaced:

* the flow controllers are simulated meters that follow their setpoints;
* the MEXA analyser feed is a synthetic NO/O2 stream calculated from those
  flows through a hidden dummy burner surface.

No serial port is opened, and the normal application never loads this file.
Rehearsal campaign files carry their own schema tag, so the normal application
refuses to open or import them, and a rehearsal refuses real campaign files.
Everything is saved under ``Documents/Flow Controller rehearsal (dummy data)``;
set ``FLOW_CONTROLLER_REHEARSAL_DIR`` to use another folder.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import shutil
import socket
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REHEARSAL_DIR = Path(os.environ.get("FLOW_CONTROLLER_REHEARSAL_DIR") or
                     Path.home() / "Documents" / "Flow Controller rehearsal (dummy data)")
SCHEMA_TAG = "dummy-rig-rehearsal"
PORT = "DUMMY"

#: The dummy rig's meters: unit -> (gas, zone, full scale and command ceiling in SLPM).
UNITS = {
    "A": ("NH3", "Zone 1", 100.0),
    "B": ("H2", "Zone 1", 100.0),
    "C": ("Air", "Zone 1", 500.0),
    "D": ("Air", "Zone 2", 500.0),
    "E": ("NH3", "Zone 2", 50.0),
    "F": ("H2", "Zone 2", 50.0),
    "P": ("CH4", "Pilot", 20.0),
}
FLOW_TIME_CONSTANT_S = 1.5
#: Time one serial exchange takes, so a polling pass lasts as long as on the rig.
SERIAL_EXCHANGE_S = .02
ANALYSER_DELAY_SAMPLES = 3
ANALYSER_TIME_CONSTANT_S = 4.0


def _isolate_preferences():
    """Keep rehearsal settings and data away from the rig's own files."""
    REHEARSAL_DIR.mkdir(parents=True, exist_ok=True)
    stores = {"FLOW_CONTROLLER_UNIT_PREFS": "unit_prefs.json",
              "FLOW_CONTROLLER_COMBUSTION_PREFS": "combustion_prefs.json",
              "FLOW_CONTROLLER_CONNECTION_PREFS": "connection_prefs.json"}
    for variable, name in stores.items():
        os.environ[variable] = str(REHEARSAL_DIR / name)
    combustion = REHEARSAL_DIR / "combustion_prefs.json"
    if not combustion.exists() and (ROOT / "combustion_prefs.json").exists():
        # Start from the declared inlet geometry so bulk velocity matches the rig.
        shutil.copyfile(ROOT / "combustion_prefs.json", combustion)
    units = REHEARSAL_DIR / "unit_prefs.json"
    if not units.exists():
        units.write_text(json.dumps({
            unit: {"full_scale": scale, "max_flow": scale}
            for unit, (_gas, _zone, scale) in UNITS.items()}, indent=2), encoding="utf-8")


from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton,  # noqa: E402
                               QVBoxLayout, QWidget)

from flow_controller.core import optimisation, session as session_module  # noqa: E402
from flow_controller.core.session import FlowSession, MODE_STAGED  # noqa: E402
from flow_controller.core.simulated_rig import SimulatedRig  # noqa: E402
from flow_controller.domain.gas_properties import (AIR_O2_FRACTION, LHV_MJ_PER_M3,  # noqa: E402
                                                   O2_CORRECTION_AIR_PERCENT)
from flow_controller.domain.roles import ROLE_MAP  # noqa: E402
from flow_controller.ui import qt_logging_tab, qt_operation_tab, qt_optimiser  # noqa: E402
from flow_controller.ui import qt_theme as theme  # noqa: E402
from flow_controller.ui.qt_main_window import APP_VERSION, MainWindow  # noqa: E402
from mexa_bridge.protocol import simulated_cycle  # noqa: E402
from mexa_bridge.records import AuditLog, make_packet  # noqa: E402


# --------------------------------------------------------------------------- #
#  Dummy flow controllers                                                     #
# --------------------------------------------------------------------------- #

class DummyRig:
    """Simulated meters on the wall clock, shared by the serial and GUI threads."""

    def __init__(self):
        self._rig = SimulatedRig(tuple(UNITS), time_constant_s=FLOW_TIME_CONSTANT_S)
        self._lock = threading.Lock()
        self._clock = time.monotonic()

    def _advance(self):
        now = time.monotonic()
        self._rig.advance(max(0.0, now - self._clock))
        self._clock = now

    def set_setpoint(self, unit, value):
        with self._lock:
            self._advance()
            self._rig.set_setpoint(unit, value)

    def reading(self, unit):
        with self._lock:
            self._advance()
            return self._rig.reading(unit)

    def flows(self):
        with self._lock:
            self._advance()
            return {unit: self._rig.reading(unit)["mass_flow"] for unit in self._rig.units}


RIG = DummyRig()


class DummyFlowController:
    """Stands in for ``alicat.FlowController`` on the dummy rig. Opens no port."""

    def __init__(self, address=None, unit="A", **_options):
        if address != PORT:
            raise OSError("The rehearsal has no serial ports; only the dummy rig is available.")
        if unit not in UNITS:
            raise OSError(f"The dummy rig has no Unit {unit}.")
        self.unit = unit

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def set_flow_rate(self, value):
        await asyncio.sleep(SERIAL_EXCHANGE_S)
        RIG.set_setpoint(self.unit, value)

    async def get(self):
        await asyncio.sleep(SERIAL_EXCHANGE_S)
        reading = RIG.reading(self.unit)
        return dict(reading, volumetric_flow=reading["mass_flow"], gas=UNITS[self.unit][0])

    async def _write_and_read(self, command):
        # Combined live telemetry: pressure, temperature, flow, setpoint,
        # setpoint error and valve drive, as compatible firmware reports them.
        await asyncio.sleep(SERIAL_EXCHANGE_S)
        if " 173 13" not in command:
            return f"{self.unit} ?"
        reading = RIG.reading(self.unit)
        flow, setpoint = reading["mass_flow"], reading["setpoint"]
        drive = min(95.0, 100.0 * flow / UNITS[self.unit][2])
        return (f"{self.unit} {reading['pressure']:.2f} {reading['temperature']:.2f} "
                f"{flow:.4f} {setpoint:.4f} {flow - setpoint:.4f} {drive:.2f}")


# --------------------------------------------------------------------------- #
#  Dummy burner and analyser                                                  #
# --------------------------------------------------------------------------- #

def hidden_no(h2_fraction, phi_stage1, phi_overall, power_kw=8.0, split_rich=1.0):
    """Synthetic dry NO in ppm at 15% O2. Invented; not a model of any burner.

    One valley near 35% H2, stage-1 phi 1.4 and overall phi 0.65, and a
    shallower decoy near 52% H2, stage-1 phi 1.75 and overall phi 0.55, so a
    search can be judged on whether it settles in the right one.
    """
    no = (60 + 600 * math.exp(-(phi_stage1 - 1) / .08) + 250 * (phi_stage1 - 1.25) ** 2
          + 220 * (h2_fraction - .35) ** 2 + 300 * (phi_overall - .65) ** 2
          - 45 * math.exp(-((h2_fraction - .52) / .07) ** 2 - ((phi_stage1 - 1.75) / .1) ** 2
                          - ((phi_overall - .55) / .05) ** 2))
    no *= .85 + .15 * power_kw / 8
    no += 150 * (1 - split_rich) ** 2
    return max(1.0, no)


def burner(flows_by_role):
    """Raw dry NO (ppm) and dry O2 (%) the dummy burner gives at these flows in SLPM."""
    flow = lambda role: max(0.0, flows_by_role.get(role, 0.0))
    nh3_1, h2_1, nh3_2, h2_2 = (flow(role) for role in ("nh3_rich", "h2_rich", "nh3_lean", "h2_lean"))
    air_1, air_2 = flow("rich_air"), flow("lean_air")
    pilot = flow("ch4_pilot")
    nh3, h2, air = nh3_1 + nh3_2, h2_1 + h2_2, air_1 + air_2
    fuel = nh3 + h2
    air_percent = 100 * AIR_O2_FRACTION
    if fuel < .5 or air_1 < .5 or air < 1:
        return 0.0, air_percent, None
    demand_1 = .75 * nh3_1 + .5 * h2_1
    demand = .75 * nh3 + .5 * h2 + 2 * pilot
    condition = {
        "h2_fraction": h2 / fuel,
        "phi_stage1": demand_1 / (AIR_O2_FRACTION * air_1),
        "phi_overall": demand / (AIR_O2_FRACTION * air),
        "power_kw": (nh3 * LHV_MJ_PER_M3["NH3"] + h2 * LHV_MJ_PER_M3["H2"]) / 60,
        "split_rich": (nh3_1 + h2_1) / fuel,
    }
    excess = max(0.0, AIR_O2_FRACTION * air - demand)
    dry = excess + (1 - AIR_O2_FRACTION) * air + .5 * nh3 + pilot
    o2 = 100 * excess / dry
    corrected = hidden_no(**condition) + 25 * pilot
    raw = corrected * (O2_CORRECTION_AIR_PERCENT - o2) / (O2_CORRECTION_AIR_PERCENT - 15)
    return raw, o2, condition


class _DummyLink:
    """What the analyser controller holds in place of a network client."""

    def start(self):
        pass

    def stop(self):
        pass


class DummyAnalyser:
    """Feeds one synthetic reading a second through the real MEXA receiver path."""

    def __init__(self, session):
        self.session = session
        self.mexa = session.mexa
        self.condition = None
        self._random = random.Random(584)
        self._line = deque(maxlen=ANALYSER_DELAY_SAMPLES + 1)
        self._no, self._o2 = 0.0, 100 * AIR_O2_FRACTION
        self._source = None
        self._seq = 0
        # Connect on the MEXA tab now attaches the dummy feed, whatever it was given.
        self.mexa.connect_bridge = self.attach
        self.timer = QTimer(session)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.attach()

    def attach(self, *_args, **_options):
        mexa = self.mexa
        if mexa.client is not None:
            raise ValueError("Disconnect the current MEXA link first")
        directory = REHEARSAL_DIR / "mexa-received"
        mexa.log = AuditLog(directory, "mexa-received")
        mexa.generation += 1
        mexa._receiving = True
        mexa.client = _DummyLink()
        mexa.settings.update(host="dummy-rig", port=0, directory=str(directory),
                             save_logs=True, transport="lan")
        self._source, self._seq = str(uuid.uuid4()), 0
        mexa.status = "Connecting to the dummy analyser…"
        mexa.changed.emit()

    def tick(self):
        flows = RIG.flows()
        by_role = {ROLE_MAP.get(tuple(self.session.selection.get(unit, ()))): value
                   for unit, value in flows.items()}
        raw, o2, self.condition = burner(by_role)
        self._line.append((raw, o2))
        delayed_no, delayed_o2 = self._line[0]
        gain = 1 - math.exp(-1 / ANALYSER_TIME_CONSTANT_S)
        self._no += (delayed_no - self._no) * gain
        self._o2 += (delayed_o2 - self._o2) * gain
        if not self.mexa._receiving:
            return
        self._seq += 1
        packet = make_packet(simulated_cycle(self._seq), self._source, self._seq,
                             simulated=False, validated=True, dry=True, cycle_s=1)
        noise = self._random.gauss
        packet.update(
            no_ppm=round(min(5000.0, max(0.0, self._no + noise(0, .6 + .004 * self._no))), 1),
            o2_percent=round(min(25.0, max(0.0, self._o2 + noise(0, .015))), 2))
        self.mexa._receive(self.mexa.generation, packet)


# --------------------------------------------------------------------------- #
#  The rehearsal window                                                       #
# --------------------------------------------------------------------------- #

class DummyRigPanel(QWidget):
    """A small companion window. The campaign itself runs in the main window."""

    def __init__(self, window, analyser):
        super().__init__(window, Qt.WindowType.Tool)
        self.window_, self.analyser = window, analyser
        self.setWindowTitle("Dummy rig")
        # A tool window does not get the main window's backdrop, so paint its own.
        self.setObjectName("DummyRigPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"#DummyRigPanel {{ background-color: {theme.BG}; }}")
        self.setMinimumWidth(theme.scale(540))
        layout = QVBoxLayout(self)
        title = QLabel("DUMMY RIG. No hardware is connected.")
        title.setObjectName("SectionLabel")
        layout.addWidget(title)
        layout.addWidget(qt_optimiser.note(
            "Flows follow their setpoints with a short lag. NO and O₂ come from a hidden "
            "synthetic burner and take about 20 s to settle after a flow change. They mean "
            "nothing about the real burner."))
        layout.addWidget(qt_optimiser.note(
            "Rehearsal files are saved in the folder below. The normal application will not "
            "open rehearsal campaign files."))
        folder = QLabel(str(REHEARSAL_DIR))
        folder.setWordWrap(True)
        folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(folder)
        self.state = qt_optimiser.note("")
        layout.addWidget(self.state)
        row = QHBoxLayout()
        for command in ("log", "stop"):
            button = QPushButton(f"Send LabVIEW '{command}'")
            button.setToolTip("Sends the same UDP text LabVIEW sends to the listener. "
                              "No TDMS pressure file is produced.")
            button.clicked.connect(lambda _checked=False, text=command: self._labview(text))
            row.addWidget(button)
        layout.addLayout(row)
        self.reveal_button = QPushButton("Reveal hidden minimum")
        self.reveal_button.setToolTip("Search the hidden surface inside the open campaign's limits. "
                                      "The optimiser never sees this.")
        self.reveal_button.clicked.connect(self._reveal)
        layout.addWidget(self.reveal_button)
        self.reveal = qt_optimiser.note("")
        self.reveal.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.reveal)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()
        self._refresh()

    def _refresh(self):
        condition = self.analyser.condition
        self.state.setText(
            "Burner: no flame (needs stage-1 fuel and air)." if condition is None else
            f"Burner lit · H2 {100 * condition['h2_fraction']:.3g}% · "
            f"φ1 {condition['phi_stage1']:.3g} · φ overall {condition['phi_overall']:.3g} · "
            f"{condition['power_kw']:.3g} kW · stage-1 split {100 * condition['split_rich']:.3g}%")

    def _labview(self, text):
        listener = self.window_.session._udp
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(text.encode(), (listener.host, listener.port))

    def _reveal(self):
        experiment = self.window_.optimiser.experiment
        if experiment is None:
            self.reveal.setText("Create or open a rehearsal campaign first.")
            return
        value, named = hidden_minimum(experiment.config)
        self.reveal.setText(
            f"Hidden minimum inside this campaign's limits: about {value:.1f} ppm at "
            f"{experiment.config.reference_o2:g}% O2\n"
            + " · ".join(
                f"{label} {number * scale:.4g} {unit}".strip()
                for name, number in named.items()
                for label, unit, scale in (qt_optimiser.MAP_VARIABLES[name],)))


def hidden_minimum(config, samples=40000, seed=1):
    """Lowest hidden NO inside a campaign's limits, at its reporting reference O2."""
    generator = random.Random(seed)
    best = None
    for _ in range(samples):
        point = [generator.uniform(low, high) for low, high in config.bounds]
        try:
            values = config.values(point)
        except ValueError:
            continue
        named = {name: values[name] for name in
                 ("h2_fraction", "phi_stage1", "phi_overall", "power_kw", "split_rich")}
        value = hidden_no(**named)
        if best is None or value < best[0]:
            best = (value, named)
    scale = ((O2_CORRECTION_AIR_PERCENT - config.reference_o2)
             / (O2_CORRECTION_AIR_PERCENT - 15))
    return best[0] * scale, best[1]


def _mark_title_bar(window):
    """Keep a DUMMY RIG tag in the title bar, including after a theme rebuild."""
    build = window._build_title_bar

    def tag(bar):
        label = bar.findChild(QLabel, "TitleSub")
        if label is not None:
            label.setText(f"v{APP_VERSION}  ·  DUMMY RIG")
        return bar

    window._build_title_bar = lambda: tag(build())
    tag(window.title_bar)


def _install_dummy_rig():
    """Swap the hardware layer and tag rehearsal files. Affects this process only."""
    _isolate_preferences()
    session_module.FlowController = DummyFlowController
    session_module.FlowMeter = DummyFlowController
    for module in (session_module, qt_optimiser, qt_operation_tab, qt_logging_tab):
        module.DEFAULT_LOG_DIR = REHEARSAL_DIR
    optimisation.SCHEMA = f"{SCHEMA_TAG}-{optimisation.SCHEMA}"
    optimisation.SUPPORTED_SCHEMAS = (optimisation.SCHEMA,)


def build():
    """Return the real main window running on the dummy rig (needs a QApplication)."""
    _install_dummy_rig()
    session = FlowSession()
    session.set_selection({unit: (gas, zone) for unit, (gas, zone, _scale) in UNITS.items()})
    session.set_operating_mode(MODE_STAGED)
    session.port = PORT

    async def nothing_to_flush():
        return None

    session._flush_serial_async = nothing_to_flush
    window = MainWindow(session)
    window.setWindowTitle(f"Alicat Flow Controller v{APP_VERSION}  ·  DUMMY RIG REHEARSAL")
    _mark_title_bar(window)
    # What a successful Connect establishes on the rig.
    config, problems = session.check_autocalc()
    session.autocalc_available, session.autocalc_config = not problems, config
    session.autocalc_changed.emit(session.autocalc_available, config)
    session.controllers_connected = True
    session._set_estop_armed(True)
    session.connection_changed.emit(True)
    session.start_monitoring(PORT)
    window.dummy_analyser = DummyAnalyser(session)
    window.dummy_panel = DummyRigPanel(window, window.dummy_analyser)
    return window


def main(argv=None):
    app = QApplication.instance() or QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName("Alicat Flow Controller (dummy rig rehearsal)")
    app.setApplicationVersion(APP_VERSION)
    window = build()
    window.show()
    window.dummy_panel.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
