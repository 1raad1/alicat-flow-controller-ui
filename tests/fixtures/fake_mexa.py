"""Byte-level stand-in for a MEXA-584L on an RS-232 port.

The bridge's "Simulation only" mode never opens a serial port, so it cannot
show whether the reader works against an instrument. This emulator answers the
commands the way HORIBA's own v1.00 program expects them answered: the frame
layout, the two's-complement checksum and the reply latency come from that
program's CommandFactory and ResponseParsers, independently of
``mexa_bridge.protocol``. Replies arrive in real time, a byte at a time at
9600 baud, so partial reads and timeouts behave as they do on a cable.

It is not a recording of an instrument. Anything the real analyser does that
HORIBA's program does not account for is not reproduced here.
"""

from __future__ import annotations

import struct
import threading
import time

# HORIBA CommandFactory.GetCommand: command bytes -> (ID, ACK length, execution time in ms).
COMMANDS = {
    bytes.fromhex("020101FC"): ("status", 0x01, 16, 150),
    bytes.fromhex("0203180000E3"): ("pef", 0x18, 6, 230),
    bytes.fromhex("020140BD"): ("channels", 0x40, 28, 290),
    bytes.fromhex("0201A657"): ("meas", 0xA6, 4, 240),
    bytes.fromhex("0201A756"): ("standby", 0xA7, 4, 240),
    bytes.fromhex("0201AA53"): ("subsystem", 0xAA, 10, 240),
}
READ_ONLY = {"status", "pef", "channels", "subsystem"}
BYTE_S = 10 / 9600  # one start bit, eight data bits, one stop bit


def checksum(body):
    """ResponseParsers.CalcCheckSum: two's complement of the low byte of the sum."""
    return (-sum(body)) & 255


class PortBusy(OSError):
    pass


class FakeMexa:
    """Instrument state shared by every port object opened on it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.mode = "measuring"          # measuring | standby | warm_up
        self.options = 0b0011            # bit0 O2, bit1 NO, bit2 RPM, bit3 oil temperature
        self.values = dict(co2=0.04, co=0.00, hc=3, o2=6.52, afr=0.0, lam=0.0, no=148, rpm=0, temp=0, pef=0.5)
        self.leak = self.hang = self.filter = False
        self.calibration_error = False
        # Fraction of each command's execution time the instrument takes to
        # start replying. HORIBA waits the whole execution time before reading.
        self.latency = 0.6
        self.silent = set()              # command names that get no reply at all
        self.nak = set()                 # command names answered with a 5-byte NAK
        self.corrupt = set()             # command names answered with a bad checksum
        self.truncate = {}               # command name -> bytes actually sent
        self.busy = False                # another program (the HORIBA one) owns the port
        self.power = True
        self.unplugged = False           # USB-serial adapter pulled out
        self.plugs = 0                   # a port opened before a replug stays dead
        self.log = []                    # (monotonic time, command name)
        self.settings = []               # constructor settings of every port opened
        self.opened = 0

    # ---- what the tests drive ---- #
    def set(self, **changes):
        with self.lock:
            for key, value in changes.items():
                if key in self.values:
                    self.values[key] = value
                elif hasattr(self, key):
                    setattr(self, key, value)
                else:
                    raise AttributeError(key)

    def unplug(self):
        self.set(unplugged=True)

    def replug(self):
        with self.lock:
            self.unplugged = False
            self.plugs += 1

    def commands(self):
        with self.lock:
            return [name for _stamp, name in self.log]

    def serial_factory(self, **settings):
        return FakeMexaPort(self, settings)

    # ---- frames ---- #
    def _status(self):
        frame = bytearray(16)
        frame[0], frame[1] = 0x06, 0x01
        if self.mode == "warm_up":
            frame[3] |= 8
        if self.calibration_error:
            frame[9] = 1
        return frame

    def _subsystem(self):
        frame = bytearray(10)
        frame[0], frame[1] = 0x06, 0xAA
        if self.filter:
            frame[3] |= 32
        if self.mode == "measuring":
            frame[4] |= 64
        frame[5] = (2 if self.leak else 0) | (8 if self.hang else 0)
        frame[6] = self.options
        return frame

    def _channels(self):
        v = self.values
        frame = bytearray(28)
        frame[0], frame[1] = 0x06, 0x40
        for offset, value in ((5, v["co2"] * 100), (7, v["co"] * 100), (9, v["hc"]), (11, v["o2"] * 100),
                              (13, v["afr"] * 10), (15, v["lam"] * 1000), (21, v["no"]), (23, v["rpm"]),
                              (25, v["temp"])):
            struct.pack_into(">h", frame, offset, int(round(value)))
        return frame

    def _pef(self):
        frame = bytearray(6)
        frame[0], frame[1] = 0x06, 0x18
        struct.pack_into(">h", frame, 3, int(round(self.values["pef"] * 1000)))
        return frame

    def reply(self, command):
        """(bytes, seconds until the first byte) for one command, or (b'', 0)."""
        with self.lock:
            known = COMMANDS.get(bytes(command))
            if not self.power or known is None:
                self.log.append((time.monotonic(), "unknown" if known is None else known[0]))
                return b"", 0
            name, ident, length, execution_ms = known
            self.log.append((time.monotonic(), name))
            if name in self.silent:
                return b"", 0
            if name in self.nak:
                frame = bytearray([0x15, ident, 0, 0, 0])
            elif name in ("meas", "standby"):
                if self.mode != "warm_up":
                    self.mode = "measuring" if name == "meas" else "standby"
                frame = bytearray([0x06, ident, 0, 0])
            else:
                frame = getattr(self, "_" + name)()
            frame[-1] = checksum(frame[:-1])
            if name in self.corrupt:
                frame[-1] ^= 0x5A
            if name in self.truncate:
                frame = frame[:self.truncate[name]]
            return bytes(frame), self.latency * execution_ms / 1000


class FakeMexaPort:
    """The part of ``serial.Serial`` that SerialReader uses."""

    def __init__(self, instrument, settings):
        self.instrument = instrument
        self.settings = dict(settings)
        self.port = settings.get("port")
        self.timeout = settings.get("timeout")
        self.dtr = self.rts = True       # pyserial asserts both unless told otherwise
        self.is_open = False
        self._arrivals = []              # (monotonic time the byte is on the wire, byte)

    def open(self):
        with self.instrument.lock:
            if self.instrument.unplugged:
                raise OSError(f"could not open port {self.port!r}: "
                              "FileNotFoundError(2, 'The system cannot find the file specified.', None, 2)")
            if self.instrument.busy:
                raise PortBusy(f"could not open port {self.port!r}: PermissionError(13, 'Access is denied.', None, 5)")
            self._plug = self.instrument.plugs
            self.instrument.opened += 1
            self.instrument.settings.append(dict(self.settings, port=self.port, dtr=self.dtr, rts=self.rts))
        self.is_open = True

    def close(self):
        self.is_open = False

    def _check_usable(self, action):
        if not self.is_open:
            raise OSError("Attempting to use a port that is not open")
        if self.instrument.unplugged or self.instrument.plugs != self._plug:
            # What pyserial raises on Windows once the adapter has gone.
            raise OSError(f"{action} failed (PermissionError(13, 'The device does not recognize the command.', None, 22))")

    def reset_input_buffer(self):
        self._arrivals = []

    def write(self, data):
        self._check_usable("WriteFile")
        frame, delay = self.instrument.reply(data)
        start = time.monotonic() + delay
        self._arrivals.extend((start + index * BYTE_S, byte) for index, byte in enumerate(frame))
        return len(data)

    def read(self, count):
        self._check_usable("ClearCommError")
        deadline = time.monotonic() + (self.timeout or 0)
        while True:
            now = time.monotonic()
            ready = sum(1 for stamp, _byte in self._arrivals if stamp <= now)
            if ready >= count or now >= deadline:
                taken, self._arrivals = self._arrivals[:min(ready, count)], self._arrivals[min(ready, count):]
                return bytes(byte for _stamp, byte in taken)
            time.sleep(.002)
