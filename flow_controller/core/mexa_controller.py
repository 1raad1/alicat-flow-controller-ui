"""Qt-facing analyser receiver, with a thread-safe snapshot for the flow log."""

import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal, Qt

from mexa_bridge.records import (AuditLog, CHANNEL_FIELDS, ReceivedSample, RECEIVER_LOG_REQUIRED,
                            csv_text, utc_now)
from mexa_bridge.transport import StreamClient
from mexa_bridge.relay import RelayReceiver
from mexa_bridge.relay import validate_key
from mexa_bridge.quick_tunnel import HostError, HostStatus, QuickTunnelHost
from mexa_bridge import wormhole


class MexaController(QObject):
    changed = Signal()
    sample_received = Signal(object)
    interrupted = Signal(str)
    _incoming = Signal(int, object)
    _status = Signal(int, bool, str)
    _host_update = Signal(int, object)
    _account_update = Signal(object, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.client = None
        self.log = None
        self.latest = None
        self.lock = threading.Lock()
        self.generation = 0
        self._receiving = False
        self._link_ready = False
        self.temporary_host = None
        self.host_status = HostStatus()
        self._host_generation = 0
        self._host_pending = None
        self._temporary_local_url = ""
        self.status = "MEXA disconnected"
        self.link_status = "Network: disconnected"
        self.settings = {"host": "127.0.0.1", "port": 61234, "token": "", "directory": "", "save_logs": True,
                         "transport": "host", "relay_url": "", "relay_key": ""}
        self._incoming.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self._status.connect(self._set_status, Qt.ConnectionType.QueuedConnection)
        self._host_update.connect(self._host_changed, Qt.ConnectionType.QueuedConnection)
        # Wormhole sign-in, needed only for a fixed tunnel name. The account is a
        # GitHub user name, '' when signed out, or None while it is not known.
        self.wormhole_account = None
        self.wormhole_account_message = ""
        self.wormhole_account_busy = False
        self._account_stop = threading.Event()
        self._account_update.connect(self._account_changed, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        self._csv_cache_sample = None
        self._csv_cache_fields = None

    def start_temporary_host(self, token, directory=None, *, save_logs=True, executable="", fixed_name=""):
        """Start the relay; ``fixed_name`` keeps one Wormhole address instead of a random one."""
        if self.client is not None or self.temporary_host is not None:
            raise ValueError("Disconnect MEXA and stop the current temporary relay first")
        validate_key(token)
        if save_logs and not str(directory or "").strip():
            raise ValueError("Choose a received-data log directory or turn off receiver logging")
        fixed_name = wormhole.fixed_name(fixed_name)  # refuse a bad name before anything starts
        self._host_generation += 1
        generation = self._host_generation
        self._host_pending = (token, directory, save_logs)
        self.host_status = HostStatus("starting", "Preparing temporary relay…")
        self.temporary_host = QuickTunnelHost(lambda status: self._host_update.emit(generation, status), executable,
                                              avoid=token, fixed_name=fixed_name)
        self.changed.emit()
        self.temporary_host.start()

    def check_wormhole_account(self, executable=""):
        """Ask the helper already on this PC who it is signed in as; downloads nothing."""
        self._account_task(executable, sign_in=False)

    def sign_in_wormhole(self, executable=""):
        """Run the helper's GitHub sign-in in the browser, fetching the helper first if needed."""
        self._account_task(executable, sign_in=True)

    def _account_task(self, executable, *, sign_in):
        if self.wormhole_account_busy:
            return
        self.wormhole_account_busy = True
        if sign_in:
            self.wormhole_account_message = "Approve access in the browser window that opens (within two minutes)…"
        stop, known = self._account_stop, self.wormhole_account

        def report(account, message, finished):
            if not stop.is_set():
                try:
                    self._account_update.emit(account, message, finished)
                except RuntimeError:  # the application closed while the browser was open
                    pass

        def work():
            account, message = known, ""
            try:
                if sign_in:
                    helper = wormhole.prepare_helper(executable, stop, lambda text: report(known, text, False))
                    account = wormhole.sign_in(helper, stop)
                else:
                    helper = wormhole.cached_helper(executable)
                    account = wormhole.account(helper) if helper else None
            except HostError as exc:
                message = str(exc)
            except Exception:
                message = "Wormhole sign-in could not be completed."
            report(account, message, True)

        threading.Thread(target=work, name="mexa-wormhole-account", daemon=True).start()
        self.changed.emit()

    def _account_changed(self, account, message, finished):
        self.wormhole_account, self.wormhole_account_message = account, message
        if finished:
            self.wormhole_account_busy = False
        self.changed.emit()

    def connect_temporary_host(self, token, directory=None, *, save_logs=True):
        if self.temporary_host is None or self.host_status.state != "ready":
            raise ValueError("Start the temporary relay and wait for its tunnel to register")
        if token and token in (self.host_status.publisher_key, self.host_status.older_publisher_key):
            raise ValueError("That is this PC's publisher key — enter the Shared key shown on the analyser PC instead")
        self._temporary_local_url = self.host_status.local_url
        self.connect_bridge("127.0.0.1", 61234, token, directory, save_logs=save_logs,
                            transport="relay", relay_url=self.host_status.local_url,
                            relay_key=self.host_status.receiver_key)

    def reconnect_temporary_host(self, token, directory=None, *, save_logs=True):
        """Reconnect the local receiver with an updated key or logging choice without restarting Wormhole."""
        if self.temporary_host is None or self.host_status.state != "ready":
            raise ValueError("Start the temporary relay and wait for its tunnel to register")
        validate_key(token)
        if token in (self.host_status.publisher_key, self.host_status.older_publisher_key):
            raise ValueError("That is this PC's publisher key — enter the Shared key shown on the analyser PC instead")
        if save_logs and not str(directory or "").strip():
            raise ValueError("Choose a received-data log directory or turn off receiver logging")
        if self.client is not None:
            self.disconnect_bridge()
        self.connect_temporary_host(token, directory, save_logs=save_logs)

    @property
    def connection_state(self):
        """High-level connection state for the NO Analyser view and sidebar."""
        sample = self.latest
        if self.client is not None:
            if sample is not None:
                if sample.freshness_problem() or sample.problem():
                    return "warning"
                return "simulated" if sample.packet["simulated"] else "live"
            if self._link_ready:
                return "authenticated"
            text = self.link_status.lower()
            if "waiting for analyser" in text or "other pc disconnected" in text:
                return "waiting_peer"
            if any(word in text for word in (
                "failed", "interrupted", "denied", "cannot reach",
                "timed out", "too many", "already connected", "rejected", "closed",
            )):
                return "error"
            return "connecting"
        if self.temporary_host is not None:
            if self.host_status.state == "ready":
                return "host_ready"
            return "starting_host"
        if self.host_status.state == "failed":
            return "error"
        return "disconnected"

    def _host_changed(self, generation, status):
        if generation != self._host_generation:
            return
        # Stop cancels auto-connect even if a ready event was already queued.
        if self.host_status.state == "stopping" and status.state not in ("stopped", "failed"):
            return
        self.host_status = status
        if status.state == "ready" and self._host_pending is not None:
            token, directory, save_logs = self._host_pending
            self._host_pending = None
            try:
                self.connect_temporary_host(token, directory, save_logs=save_logs)
            except (ValueError, OSError) as exc:
                self.status = f"Tunnel started, but receiver could not connect: {exc}"
        elif status.state == "reconnecting":
            self._set_status(self.generation, False, status.message)
        elif status.state in ("failed", "stopped"):
            self._host_pending = None
            self.temporary_host = None
            if self.client is not None and self.settings.get("relay_url") == self._temporary_local_url:
                self.disconnect_bridge()
            if self._temporary_local_url and self.settings.get("relay_url") == self._temporary_local_url:
                self.settings.update(relay_url="", relay_key="")
            self._temporary_local_url = ""
        self.changed.emit()

    def stop_temporary_host(self):
        self._host_pending = None
        if self.client is not None and self.settings.get("relay_url") == self._temporary_local_url:
            self.disconnect_bridge()
        if self.temporary_host is not None:
            self.host_status = HostStatus("stopping", "Stopping the tunnel and local relay…")
            self.temporary_host.stop()
            self.changed.emit()

    def connect_bridge(self, host, port, token, directory=None, *, save_logs=True,
                       transport="lan", relay_url="", relay_key=""):
        if self.client is not None:
            raise ValueError("Disconnect the current MEXA link first")
        generation = self.generation + 1
        if transport not in ("lan", "relay"):
            raise ValueError("Choose Direct LAN or the built-in Wormhole relay")
        callbacks = (lambda packet: self._incoming.emit(generation, packet),
                     lambda ready, text: self._status.emit(generation, ready, text))
        client = (RelayReceiver(relay_url, relay_key, token, *callbacks) if transport == "relay"
                  else StreamClient(host, port, token, *callbacks))
        if save_logs and not str(directory or "").strip():
            raise ValueError("Choose a received-data log directory or turn off receiver logging")
        log = AuditLog(directory, "mexa-received") if save_logs else None
        self.generation = generation
        self._receiving = True
        self._link_ready = False
        self.client, self.log = client, log
        self.settings = dict(host=host, port=port, token=token, directory=str(directory or ""), save_logs=bool(save_logs),
                             transport=transport, relay_url=relay_url, relay_key=relay_key)
        self.status = "Connecting to MEXA bridge…"
        self.link_status = "Network: connecting to " + self._endpoint_text()
        self.changed.emit()
        if not self.timer.isActive():
            self.timer.start()
        client.start()

    def _endpoint_text(self):
        if self.settings.get("transport") == "relay":
            return "relay " + self.settings["relay_url"]
        return f"{self.settings['host']}:{self.settings['port']}"

    def disconnect_bridge(self):
        self.generation += 1  # ignore queued callbacks from a previous connection
        self._receiving = False
        self._link_ready = False
        client, self.client = self.client, None
        if client:
            client.stop()
        close_error = None
        if self.log:
            try:
                self.log.close()
            except OSError as exc:
                close_error = exc
            finally:
                self.log = None
        with self.lock:
            self.latest = None
            self._csv_cache_sample = None
            self._csv_cache_fields = None
        self.timer.stop()
        self.status = "MEXA disconnected" + (f"; log close failed: {close_error}" if close_error else "")
        self.link_status = "Network: disconnected"
        self.interrupted.emit(self.status)
        self.changed.emit()

    def _receive(self, generation, packet):
        if generation != self.generation or not self._receiving:
            return
        stamp = utc_now()
        try:
            if self.log is not None:
                self.log.write(packet, stamp)
        except OSError as exc:
            self.disconnect_bridge()
            self.status = f"MEXA reception stopped: local log failed ({exc})"
            self.changed.emit()
            return
        # Packet comes freshly deserialised from the transport thread and is not mutated again.
        sample = ReceivedSample(packet, stamp, time.monotonic(), str(self.log.path) if self.log else "")
        with self.lock:
            self.latest = sample
            self._csv_cache_sample = None
            self._csv_cache_fields = None
        if not self.timer.isActive():
            self.timer.start()
        self._link_ready = True
        self.link_status = f"Network: connected to {self._endpoint_text()}; receiving records"
        self.status = sample.problem() or ("SIMULATED MEXA data" if packet["simulated"] else "MEXA live")
        self.sample_received.emit(sample)
        self.changed.emit()

    def _set_status(self, generation, ready, text):
        if generation != self.generation:
            return
        self._link_ready = bool(ready)
        self.status = text
        self.link_status = f"Network: {text}"
        if not ready:
            with self.lock:
                self.latest = None
                self._csv_cache_sample = None
                self._csv_cache_fields = None
            self.interrupted.emit(text)
        self.changed.emit()

    def _tick(self):
        sample = self.latest
        if not sample:
            return
        problem = sample.problem()
        if problem and problem != self.status:
            self.status = problem
            self.changed.emit()

    def checked_sample(self):
        sample = self.latest
        problem = sample.problem(experimental=True) if sample else "Fresh MEXA data is required"
        if problem:
            raise ValueError(problem)
        if not sample.log_path:
            raise ValueError(RECEIVER_LOG_REQUIRED)
        return sample

    @staticmethod
    def _static_csv_fields(sample):
        p = sample.packet
        base = {
            "mexa_source_id": p["source_id"], "mexa_seq": p["seq"],
            "mexa_acquired_at": p["acquired_at"], "mexa_received_at": sample.received_at,
            "mexa_state": p["state"], "mexa_simulated": p["simulated"],
            "mexa_basis": p["basis"], "mexa_validated": p["validated"],
            "mexa_cycle_s": p["cycle_s"],
            "mexa_alarms": csv_text("; ".join(p["alarms"])),
            "mexa_warnings": csv_text("; ".join(p["warnings"])),
            "mexa_pef_error": csv_text(p.get("pef_error", "")),
        }
        fresh_fields = {f"mexa_reported_{key}": p.get(key) for key in CHANNEL_FIELDS}
        fresh_fields.update({f"mexa_raw_{name}": p["raw"].get(name, "")
                             for name in ("status", "subsystem", "channels")})
        fresh_fields["mexa_options"] = p.get("options")
        fresh_fields["mexa_raw_pef"] = p.get("raw_pef", "")
        stale_fields = {f"mexa_reported_{key}": None for key in CHANNEL_FIELDS}
        stale_fields.update({f"mexa_raw_{name}": ""
                             for name in ("status", "subsystem", "channels")})
        stale_fields["mexa_options"] = None
        stale_fields["mexa_raw_pef"] = ""
        return base, fresh_fields, stale_fields

    def csv_snapshot(self, flow_timestamp):
        """Latest causal reading, explicitly marked held/new in CsvLogger."""
        with self.lock:
            sample = self.latest
            if sample is None:
                return {}
            if self._csv_cache_sample is not sample:
                self._csv_cache_fields = self._static_csv_fields(sample)
                self._csv_cache_sample = sample
            base, fresh_fields, stale_fields = self._csv_cache_fields
        p = sample.packet
        # The serial flow poll can run ahead of the GUI's timestamp or vice
        # versa. Never join a measurement from the future onto an earlier row.
        age = flow_timestamp.timestamp() - sample.acquired_epoch()
        freshness = sample.freshness_problem()
        problem = sample.problem(freshness=freshness)
        usable = not problem and 0 <= age <= 5
        fresh = not freshness and 0 <= age <= 5
        result = dict(base)
        result.update(fresh_fields if fresh else stale_fields)
        result["mexa_age_s"] = round(age, 3)
        result["mexa_valid"] = usable
        result["mexa_no_ppm"] = p["no_ppm"] if usable else None
        result["mexa_o2_percent"] = p["o2_percent"] if usable else None
        result["mexa_quality"] = problem or ("Future reading relative to flow row" if age < 0 else "")
        return result

    def shutdown(self):
        self._account_stop.set()  # ends a sign-in that is still waiting for the browser
        self.timer.stop()
        self.disconnect_bridge()
        self._host_pending = None
        self._host_generation += 1
        if self.temporary_host is not None:
            self.temporary_host.stop(wait=True)
            self.temporary_host = None
        self.host_status = HostStatus()
        if self._temporary_local_url and self.settings.get("relay_url") == self._temporary_local_url:
            self.settings.update(relay_url="", relay_key="")
        self._temporary_local_url = ""
