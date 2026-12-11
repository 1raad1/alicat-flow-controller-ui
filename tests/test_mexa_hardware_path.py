"""The analyser path with a serial port in it, from instrument bytes to the flow app.

Every other MEXA test either ticks "Simulation only", which never opens a
port, or hands SerialReader a reply that is already complete. These tests run
the reader and the bridge the way they run beside the analyser: against
``fixtures.fake_mexa``, an emulator built from HORIBA's own program that
answers in real time, with the 4-digit keys the apps issue, through the real
relay or TCP transport into the flow app's controller.

They take real seconds, because the reader's waits are part of what is tested.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from fixtures.fake_mexa import COMMANDS, READ_ONLY, FakeMexa
from flow_controller.core.mexa_controller import MexaController
from flow_controller.ui.qt_mexa import MexaTab
from mexa_bridge.bridge import Bridge
from mexa_bridge.protocol import NoReply, ProtocolError, SerialReader, serial_fault
from mexa_bridge.quick_tunnel import QuickTunnelHost
from mexa_bridge.records import LiveWindow, ReceivedSample, clock_problem, make_packet, utc_now
from mexa_bridge.relay import RelayReceiver
from mexa_bridge.relay_server import RelayService
from mexa_bridge.transport import new_key

ROOT = Path(__file__).resolve().parents[1]
EXECUTION_S = {name: milliseconds / 1000 for name, _id, _length, milliseconds in COMMANDS.values()}


def wait_for(predicate, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(.01)
    QApplication.processEvents()
    return bool(predicate())


def read_once(mexa, *, real_time=False):
    reader = SerialReader("COM7", serial_factory=mexa.serial_factory,
                          **({} if real_time else {"sleep": lambda _seconds: None}))
    try:
        return reader.read()
    finally:
        reader.close()


class LoopbackRelay:
    """The flow app's relay with the keys its host issues: 4 digits and 64 hex."""

    def __init__(self, avoid, older_publisher_key=""):
        self.publisher_key, self.receiver_key = new_key(avoid), "r" * 64
        self.service = RelayService(self.publisher_key, self.receiver_key, older_publisher_key)
        self.ready = threading.Event()
        self.thread = threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise RuntimeError("Test relay failed to start")

    async def _serve(self):
        self.loop, self.stopping = asyncio.get_running_loop(), asyncio.Event()
        async with await self.service.start(port=0) as server:
            self.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/mexa"
            self.ready.set()
            await self.stopping.wait()

    def stop(self):
        self.loop.call_soon_threadsafe(self.stopping.set)
        self.thread.join(4)


class SerialContractTests(unittest.TestCase):
    """SerialReader against the instrument's side of HORIBA's protocol."""

    def test_port_is_opened_as_horibas_program_opens_it(self):
        mexa = FakeMexa()
        mexa.latency = .02
        read_once(mexa)
        opened = mexa.settings[0]
        self.assertEqual((opened["baudrate"], opened["bytesize"], opened["parity"], opened["stopbits"]),
                         (9600, 8, "N", 1))
        self.assertEqual((opened["xonxoff"], opened["rtscts"], opened["dsrdtr"]), (False, False, False))
        # .NET SerialPort leaves DTR and RTS low; pyserial raises both unless told first.
        self.assertEqual((opened["dtr"], opened["rts"]), (False, False))
        self.assertEqual(opened["port"], "COM7")

    def test_a_cycle_reads_what_the_instrument_holds_using_read_only_commands(self):
        mexa = FakeMexa()
        mexa.latency = .02
        mexa.set(no=237, o2=4.81, co=0.02, co2=0.11, hc=14, pef=0.512)
        cycle = read_once(mexa)
        self.assertEqual((cycle["no_ppm"], cycle["o2_percent"], cycle["co_percent"], cycle["co2_percent"],
                          cycle["hc_ppm"], cycle["pef"]), (237, 4.81, 0.02, 0.11, 14, 0.512))
        self.assertEqual((cycle["state"], cycle["valid"], cycle["alarms"]), ("measuring", True, []))
        self.assertEqual(mexa.commands(), ["status", "subsystem", "channels", "pef"])
        self.assertLessEqual(set(mexa.commands()), READ_ONLY)

    def test_each_command_is_given_its_execution_time_before_the_next(self):
        mexa = FakeMexa()
        started = time.monotonic()
        cycle = read_once(mexa, real_time=True)
        finished = time.monotonic()
        self.assertTrue(cycle["valid"])
        stamps = [stamp for stamp, _name in mexa.log] + [finished]
        names = mexa.commands()
        for name, sent, following in zip(names, stamps, stamps[1:]):
            # Sending the next command early cuts the instrument off mid-reply.
            self.assertGreaterEqual(following - sent, EXECUTION_S[name] - .02, name)
        self.assertLess(finished - started, 1.6)

    def test_reply_later_than_horibas_wait_is_still_read(self):
        mexa = FakeMexa()
        mexa.latency = 1.4  # the first byte arrives after the execution time has passed
        cycle = read_once(mexa, real_time=True)
        self.assertTrue(cycle["valid"])
        self.assertEqual(cycle["no_ppm"], 148)

    def test_states_and_faults_are_reported_and_never_valid(self):
        cases = (("standby", dict(mode="standby"), "standby"), ("warm-up", dict(mode="warm_up"), "warm_up"),
                 ("leak", dict(leak=True), "leak"), ("hang", dict(hang=True), "hang"),
                 ("filter", dict(filter=True), "filter"),
                 ("calibration error", dict(calibration_error=True), "calibration_error"),
                 ("no O2 sensor fitted", dict(options=0b0010), "missing_no_or_o2_option"),
                 ("no NO sensor fitted", dict(options=0b0001), "missing_no_or_o2_option"),
                 ("NO reads below zero", dict(no=-2), "no_out_of_range"),
                 ("NO over range", dict(no=5200), "no_out_of_range"),
                 ("O2 over range", dict(o2=25.4), "o2_out_of_range"))
        for title, changes, marker in cases:
            with self.subTest(title):
                mexa = FakeMexa()
                mexa.latency = .02
                mexa.set(**changes)
                cycle = read_once(mexa)
                self.assertFalse(cycle["valid"])
                self.assertIn(marker, [cycle["state"], *cycle["alarms"]])
        # A reading is reported as the instrument sent it, sign included.
        mexa = FakeMexa()
        mexa.latency = .02
        mexa.set(no=-2)
        self.assertEqual(read_once(mexa)["no_ppm"], -2)

    def test_a_bad_frame_fails_the_cycle_instead_of_supplying_a_value(self):
        for name in ("status", "subsystem", "channels"):
            for fault, expected in (("silent", NoReply), ("nak", ProtocolError), ("corrupt", ProtocolError)):
                with self.subTest(frame=name, fault=fault):
                    mexa = FakeMexa()
                    mexa.latency = .02
                    getattr(mexa, fault).add(name)
                    with self.assertRaises(expected):
                        read_once(mexa)
            with self.subTest(frame=name, fault="cut short"):
                mexa = FakeMexa()
                mexa.latency = .02
                mexa.truncate[name] = 7
                with self.assertRaisesRegex(ProtocolError, "got 7"):
                    read_once(mexa)

    def test_pef_fault_leaves_the_channel_readings_usable(self):
        for fault in ("silent", "nak", "corrupt"):
            with self.subTest(fault):
                mexa = FakeMexa()
                mexa.latency = .02
                getattr(mexa, fault).add("pef")
                cycle = read_once(mexa)
                self.assertTrue(cycle["valid"])
                self.assertIsNone(cycle["pef"])
                self.assertIn("pef_unavailable", cycle["warnings"])

    def test_serial_faults_say_what_to_check(self):
        cases = ((NoReply("status: expected 16 bytes, got 0"), "switched on"),
                 (ProtocolError("channels: checksum mismatch"), "Unreadable reply on COM7"),
                 (OSError("could not open port 'COM7': PermissionError(13, 'Access is denied.', None, 5)"),
                  "close the HORIBA"),
                 (OSError("could not open port 'COM7': FileNotFoundError(2, 'The system cannot find the file "
                          "specified.', None, 2)"), "Refresh ports"),
                 (OSError("ClearCommError failed"), "USB-serial adapter"))
        for error, phrase in cases:
            with self.subTest(phrase):
                text = serial_fault(error, "COM7")
                self.assertIn(phrase, text)
                self.assertIn(str(error)[:40], text)  # the original error stays in the record
                self.assertLessEqual(len(text), 300)
        self.assertLessEqual(len(serial_fault(OSError("could not open port " + "x" * 400), "COM7")), 300)


class ClockMessageTests(unittest.TestCase):
    def test_limits_match_the_freshness_rule(self):
        for lag in (-1, 0, 5):
            self.assertEqual(clock_problem(lag), "")
        self.assertIn("2.4 s ahead", clock_problem(-2.4))
        self.assertIn("arrived 7.5 s after", clock_problem(7.5))

    def test_a_reading_outside_the_limits_on_arrival_names_the_clock_difference(self):
        mexa = FakeMexa()
        mexa.latency = .02
        packet = make_packet(read_once(mexa), "00000000-0000-4000-8000-000000000000", 1,
                             simulated=False, validated=True, dry=True, cycle_s=.9)
        for seconds, phrase in ((3, "3.0 s ahead"), (-9, "arrived 9.0 s after")):
            with self.subTest(seconds):
                shifted = dict(packet, acquired_at=(datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat())
                sample = ReceivedSample(shifted, utc_now(), time.monotonic(), "audit.jsonl")
                self.assertIn(phrase, sample.problem())
                self.assertIn("Sync now", sample.problem())
        # A link that has only gone quiet is not blamed on the clocks.
        quiet = ReceivedSample(dict(packet, acquired_at=utc_now()), utc_now(), time.monotonic(), "audit.jsonl")
        problem = quiet.problem(now=time.time() + 8, mono=time.monotonic() + 8)
        self.assertIn("nothing new from the analyser", problem)
        self.assertNotIn("Sync now", problem)


class BridgeToFlowAppTests(unittest.TestCase):
    """A bridge reading a serial port, into the flow app's controller."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.mexa = FakeMexa()
        serial_patch = patch("serial.Serial", self.mexa.serial_factory)
        serial_patch.start()
        self.addCleanup(serial_patch.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.shared_key = new_key()
        self.controller = MexaController()
        self.addCleanup(self.controller.shutdown)
        self.samples = []
        self.controller.sample_received.connect(self.samples.append)
        self.bridge_status = []

    def start(self, transport="relay", **bridge_options):
        options = dict(token=self.shared_key, serial_port="COM7", save_logs=False, validated=True, dry=True,
                       on_status=self.bridge_status.append)
        options.update(bridge_options)
        if transport == "relay":
            relay = LoopbackRelay(self.shared_key)
            self.addCleanup(relay.stop)
            bridge = Bridge(host="ignored", port=1, transport="relay", relay_url=relay.url,
                            relay_key=relay.publisher_key, **options)
            self.addCleanup(bridge.stop)
            self.controller.connect_bridge("ignored", 1, self.shared_key, self.directory.name, transport="relay",
                                           relay_url=relay.url, relay_key=relay.receiver_key)
        else:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            bridge = Bridge(host="127.0.0.1", port=port, transport="lan", **options)
            self.addCleanup(bridge.stop)
            self.controller.connect_bridge("127.0.0.1", port, self.shared_key, self.directory.name)
        return bridge

    def live(self):
        sample = self.controller.latest
        return sample is not None and sample.packet["valid"] and not sample.problem()

    def test_measuring_analyser_is_live_and_capturable_through_the_relay(self):
        self.mexa.set(no=212, o2=5.37)
        self.start()
        self.assertTrue(wait_for(lambda: len(self.samples) >= 4, 9), self.controller.status)
        first = self.samples[0]
        self.assertEqual((first.packet["no_ppm"], first.packet["o2_percent"]), (212, 5.37))
        self.assertFalse(first.packet["simulated"])
        self.assertEqual(self.controller.connection_state, "live")
        self.assertIs(self.controller.checked_sample(), self.controller.latest)
        # The optimiser's capture window takes consecutive readings as they arrive.
        window = LiveWindow(first)
        for sample in self.samples[1:4]:
            window.add(sample)
        self.assertEqual([sample.packet["no_ppm"] for sample in window.samples], [212, 212, 212])
        # Raw instrument frames reach the receiver's own audit log.
        saved = json.loads(self.controller.log.path.read_text().splitlines()[0])
        self.assertEqual(set(saved["raw"]), {"status", "subsystem", "channels"})
        self.assertLessEqual(set(self.mexa.commands()), READ_ONLY)
        self.assertEqual(self.mexa.opened, 1)

    def test_measuring_analyser_is_live_over_direct_lan(self):
        self.start("lan")
        self.assertTrue(wait_for(self.live), self.controller.status)
        self.assertEqual(self.controller.latest.packet["no_ppm"], 148)
        self.assertIs(self.controller.checked_sample(), self.controller.latest)

    def test_silent_port_is_explained_on_both_pcs_and_recovers_when_the_analyser_answers(self):
        self.mexa.set(power=False)  # switched off, cable out, or the wrong COM port chosen
        local = []
        self.start(on_sample=local.append)
        self.assertTrue(wait_for(lambda: self.samples))
        self.assertIn("No reply from the analyser on COM7", self.controller.status)
        self.assertIn("No reply from the analyser on COM7", local[-1]["alarms"][0])
        self.assertIsNone(self.samples[-1].packet["no_ppm"])
        self.assertEqual(self.controller.connection_state, "warning")
        source = self.samples[-1].packet["source_id"]
        self.mexa.set(power=True)
        self.assertTrue(wait_for(self.live), self.controller.status)
        self.assertEqual(self.controller.latest.packet["source_id"], source)  # same reader run, no restart

    def test_port_held_by_the_horiba_program_is_explained_and_recovers_when_released(self):
        self.mexa.set(busy=True)
        self.start()
        self.assertTrue(wait_for(lambda: self.samples))
        self.assertIn("COM7 is in use by another program: close the HORIBA", self.controller.status)
        self.assertEqual(self.mexa.commands(), [])
        self.mexa.set(busy=False)
        self.assertTrue(wait_for(self.live), self.controller.status)

    def test_adapter_unplugged_mid_run_is_explained_and_recovers_when_plugged_back(self):
        self.start()
        self.assertTrue(wait_for(self.live), self.controller.status)
        self.mexa.unplug()
        self.assertTrue(wait_for(lambda: "COM7 was not found" in self.controller.status), self.controller.status)
        self.assertFalse(self.live())
        self.mexa.replug()  # Windows gives the adapter a new handle; the old one never works again
        self.assertTrue(wait_for(self.live), self.controller.status)

    def test_clock_difference_is_reported_with_its_size_and_clears_once_synchronised(self):
        ahead = [3.0]  # the analyser PC's clock, relative to the flow PC's
        stamp = patch("mexa_bridge.records.utc_now",
                      lambda: (datetime.now(timezone.utc) + timedelta(seconds=ahead[0])).isoformat())
        stamp.start()
        self.addCleanup(stamp.stop)
        tab = MexaTab(self.controller)
        self.addCleanup(tab.close)
        self.start()
        self.assertTrue(wait_for(lambda: "Stale or future" in self.controller.status), self.controller.status)
        self.assertRegex(self.controller.status, r"analyser PC clock is [23]\.\d s ahead of this PC")
        self.assertIn("Sync now", self.controller.status)
        self.assertEqual(self.samples, [])
        tab.refresh()
        # The link and the key worked; only the last step is at fault.
        self.assertEqual(tab._step_auth.detail_label.text(), "verified")
        self.assertEqual(tab._step_data.detail_label.text(), "PC clocks differ")
        self.assertIn("two PC clocks differ", tab.action_hint.text())
        ahead[0] = 0.0
        self.assertTrue(wait_for(self.live, 20), self.controller.status)

    def test_meas_and_standby_requests_reach_the_instrument_once(self):
        bridge = self.start()
        self.assertTrue(wait_for(self.live), self.controller.status)
        self.assertTrue(wait_for(lambda: bridge.can_request_mode("standby")))
        bridge.request_mode("standby")
        self.assertTrue(wait_for(lambda: self.samples and self.samples[-1].packet["state"] == "standby"),
                        self.controller.status)
        self.assertEqual(self.mexa.mode, "standby")
        self.assertEqual(self.mexa.commands().count("standby"), 1)
        phases = [sample.packet["control"]["phase"] for sample in self.samples if "control" in sample.packet]
        self.assertEqual(phases, ["requested", "acknowledged"])
        # After any mode command the reader stops calling its readings validated.
        self.assertFalse(self.samples[-1].packet["validated"])


def older_bridge_accepts(key):
    """validate_key as shipped in the bridge builds of 28 August and 2 September 2026."""
    return isinstance(key, str) and 32 <= len(key) <= 128 and all(33 <= ord(c) <= 126 for c in key)


class OlderBridgeBuildTests(unittest.TestCase):
    """An analyser PC still running a bridge from before the 4-digit keys."""

    def test_host_issues_a_publisher_key_an_older_bridge_can_enter(self):
        statuses = []
        fake = [sys.executable, str(ROOT / "tests" / "fixtures" / "fake_wormhole.py"), "normal"]
        with patch("mexa_bridge.wormhole.prepare_helper", return_value=Path(sys.executable)), \
                patch("mexa_bridge.wormhole.helper_command", side_effect=lambda *args: fake):
            host = QuickTunnelHost(statuses.append, startup_timeout=10)
            self.addCleanup(lambda: host.stop(wait=True))
            host.start()
            self.assertTrue(wait_for(lambda: statuses and statuses[-1].state in ("ready", "failed"), 12))
        ready = statuses[-1]
        self.assertEqual(ready.state, "ready", ready.message)
        # The key the operator normally reads across is the one older builds refuse.
        self.assertFalse(older_bridge_accepts(ready.publisher_key))
        self.assertTrue(older_bridge_accepts(ready.older_publisher_key))
        self.assertNotIn(ready.older_publisher_key, repr(ready))

    def test_older_bridge_keys_pair_and_deliver_readings(self):
        shared = "5" * 48                     # older bridges generate a 48-character shared key
        older_publisher = "a1" * 32
        relay = LoopbackRelay(shared, older_publisher)
        self.addCleanup(relay.stop)
        self.assertTrue(older_bridge_accepts(shared) and older_bridge_accepts(older_publisher))
        mexa = FakeMexa()
        with patch("serial.Serial", mexa.serial_factory):
            bridge = Bridge(host="ignored", port=1, token=shared, serial_port="COM1", save_logs=False,
                            transport="relay", relay_url=relay.url, relay_key=older_publisher)
            self.addCleanup(bridge.stop)
            received = []
            receiver = RelayReceiver(relay.url, relay.receiver_key, shared, received.append, lambda ready, text: None)
            self.addCleanup(receiver.stop)
            receiver.start()
            self.assertTrue(wait_for(lambda: received, 8))
        self.assertEqual(received[0]["no_ppm"], 148)

    def test_long_key_is_validated_and_never_shared_with_the_receiver_role(self):
        with self.assertRaises(ValueError):
            RelayService("1234", "r" * 64, "short-key")
        with self.assertRaises(ValueError):
            RelayService("1234", "r" * 64, "r" * 64)
        service = RelayService("1234", "r" * 64, "a1" * 32)
        self.assertEqual(service.accepted, {"publisher": ["1234", "a1" * 32], "receiver": ["r" * 64]})


if __name__ == "__main__":
    unittest.main()
