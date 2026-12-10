"""Low-level Alicat serial commands and response parsing.

The UI owns presentation; this class owns protocol formatting, serial
transactions, and parsing.
"""

from __future__ import annotations

from collections.abc import Callable
import math
import re
import time

import serial


LogCallback = Callable[[str], None]

_LABELLED_GAS_RE = re.compile(r"[A-Z]\s+G(\d+)\s+(\S+)", re.IGNORECASE)
_SINGLE_LETTER_RE = re.compile(r"\b[A-Z]\b")
_NUMERIC_DELIMS = str.maketrans({'%': ' ', ',': ' ', '=': ' ', ':': ' '})


class AlicatProtocol:
    """Synchronous protocol helpers executed by the serial-owner worker."""

    def __init__(self, logger: LogCallback | None = None):
        self._logger = logger

    def _log(self, message: str) -> None:
        if self._logger is not None:
            self._logger(message)

    def _query_gases_on(self, connection: serial.Serial, unit: str) -> dict[int, str]:
        command = f"{unit}??G*\r".encode()
        connection.reset_input_buffer()
        connection.write(command)
        chunks: list[bytes] = []
        for _ in range(40):
            time.sleep(0.05)
            waiting = connection.in_waiting
            if waiting:
                chunks.append(connection.read(waiting))
            elif chunks:
                break
        return self.parse_gas_table(b"".join(chunks).decode(errors="replace"))

    def query_gases(self, port: str, unit: str, baudrate: int) -> dict[int, str]:
        """Read the gas table supported by one controller."""
        try:
            with serial.Serial(port, baudrate=baudrate, timeout=3) as connection:
                return self._query_gases_on(connection, unit)
        except Exception as exc:
            self._log(f"Unit {unit} gas query error: {exc}")
            return {}

    def query_all_gases(
            self,
            port: str,
            units: list[str] | tuple[str, ...],
            baudrate: int,
            *,
            should_continue: Callable[[], bool] | None = None,
            on_progress: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, dict[int, str]]:
        """Read gas tables for several units through one shared serial handle."""
        results: dict[str, dict[int, str]] = {}
        total = len(units)
        if not total:
            return results
        try:
            with serial.Serial(port, baudrate=baudrate, timeout=3) as connection:
                for index, unit in enumerate(units, start=1):
                    if should_continue is not None and not should_continue():
                        break
                    if on_progress is not None:
                        on_progress(index, total, unit)
                    try:
                        results[unit] = self._query_gases_on(connection, unit)
                    except Exception as exc:
                        self._log(f"Unit {unit} gas query error: {exc}")
                        results[unit] = {}
        except Exception as exc:
            for unit in units:
                if unit not in results:
                    self._log(f"Unit {unit} gas query error: {exc}")
                    results[unit] = {}
        return results

    @staticmethod
    def parse_gas_table(response: str) -> dict[int, str]:
        """Parse both labelled and legacy whitespace gas-table responses."""
        gases: dict[int, str] = {}
        for match in _LABELLED_GAS_RE.finditer(response):
            gases[int(match.group(1))] = match.group(2).strip()
        if gases:
            return gases

        clean = _SINGLE_LETTER_RE.sub("", response)
        tokens = clean.split()
        index = 0
        while index + 1 < len(tokens):
            try:
                gases[int(tokens[index])] = tokens[index + 1]
                index += 2
            except ValueError:
                index += 1
        return gases

    @staticmethod
    def parse_numeric_response(raw: str | None, unit: str) -> list[float] | None:
        """Return finite numeric fields from an Alicat telemetry response."""
        if not raw:
            return None
        parts = raw.translate(_NUMERIC_DELIMS).split()
        if not parts or '?' in parts:
            return None
        if parts[0].upper() == str(unit).upper():
            parts = parts[1:]
        values: list[float] = []
        for part in parts:
            try:
                value = float(part)
                if math.isfinite(value):
                    values.append(value)
            except (TypeError, ValueError):
                continue
        return values or None

    def set_gas(self, port: str, unit: str, gas_index: int, baudrate: int) -> None:
        """Set a gas register and verify its readback."""
        command_write = f"{unit}$$W46={gas_index}\r".encode()
        command_read = f"{unit}$$R46\r".encode()
        with serial.Serial(port, baudrate=baudrate, timeout=2) as connection:
            connection.reset_input_buffer()
            connection.write(command_write)
            time.sleep(0.1)
            connection.read(connection.in_waiting or 64)
            connection.write(command_read)
            time.sleep(0.1)
            response = connection.read(
                connection.in_waiting or 64).decode(errors="replace")
        try:
            register_value = int(response.split()[-1]) & 0b111111111
        except (ValueError, IndexError) as exc:
            raise OSError(
                f"Could not parse gas register readback: {response!r}") from exc
        if register_value != (gas_index & 0b111111111):
            raise OSError(
                f"Register readback mismatch: wrote {gas_index}, got {register_value}")
