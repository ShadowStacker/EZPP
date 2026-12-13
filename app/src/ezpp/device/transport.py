"""Transports: how the app talks to a device.

A transport has a text command channel and a binary data channel
(docs/spec.md §2). The real one is two USB serial ports; the simulator
provides the same interface in memory.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

TEENSY_VID = 0x16C0
TEENSY_DUAL_SERIAL_PID = 0x048B


class Transport(Protocol):
    name: str

    def send_line(self, line: str) -> None: ...
    def read_line(self, timeout: float) -> str | None: ...
    def read_data(self, max_bytes: int, timeout: float) -> bytes: ...
    def flush_input(self) -> None: ...
    def close(self) -> None: ...


@dataclass
class DeviceInfo:
    name: str          # shown in the UI
    kind: str          # "serial" or "sim"
    cmd_port: str = ""
    data_port: str = ""
    idn: str = ""


class SerialTransport:
    """Two USB serial ports: commands (text) and data (binary)."""

    def __init__(self, cmd_port: str, data_port: str) -> None:
        import serial  # pyserial; imported here so the simulator works without it

        self.name = f"{cmd_port} + {data_port}"
        # Baud rate is ignored by USB serial; timeouts are set per read.
        self._cmd = serial.Serial(cmd_port, 115200, timeout=0.05, write_timeout=1.0)
        self._data = serial.Serial(data_port, 115200, timeout=0.05)
        self._line = bytearray()

    def send_line(self, line: str) -> None:
        self._cmd.write(line.encode("ascii") + b"\n")
        self._cmd.flush()

    def read_line(self, timeout: float) -> str | None:
        deadline = time.monotonic() + timeout
        while True:
            nl = self._line.find(b"\n")
            if nl >= 0:
                raw = bytes(self._line[:nl])
                del self._line[: nl + 1]
                return raw.decode("utf-8", errors="replace").rstrip("\r")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._cmd.timeout = min(remaining, 0.05)
            chunk = self._cmd.read(max(1, self._cmd.in_waiting))
            if chunk:
                self._line += chunk

    def read_data(self, max_bytes: int, timeout: float) -> bytes:
        """Return whatever data has arrived, waiting up to `timeout` for the first byte."""
        waiting = self._data.in_waiting
        if waiting:
            return self._data.read(min(waiting, max_bytes))
        self._data.timeout = timeout
        first = self._data.read(1)
        if not first:
            return b""
        more = self._data.in_waiting
        return first + (self._data.read(min(more, max_bytes - 1)) if more else b"")

    def flush_input(self) -> None:
        self._cmd.reset_input_buffer()
        self._data.reset_input_buffer()
        self._line.clear()

    def close(self) -> None:
        for p in (self._cmd, self._data):
            try:
                p.close()
            except Exception:
                pass


def _probe_idn(port: str, timeout: float = 0.4) -> str | None:
    """Send *IDN? and return the reply, or None if this port does not answer."""
    import serial

    try:
        with serial.Serial(port, 115200, timeout=0.05, write_timeout=0.5) as s:
            s.reset_input_buffer()
            s.write(b"\n*IDN?\n")
            deadline = time.monotonic() + timeout
            buf = b""
            while time.monotonic() < deadline:
                buf += s.read(256)
                for line in buf.split(b"\n"):
                    if line.startswith(b"OK EZPP"):
                        return line.decode(errors="replace").strip()
    except Exception:
        return None
    return None


def find_devices() -> list[DeviceInfo]:
    """Find EZPP devices: Teensy Dual Serial ports, paired by USB serial number.

    Windows does not promise which COM port is which, so each pair is probed:
    the port that answers *IDN? is the command port (spec §2).
    """
    try:
        from serial.tools import list_ports
    except ImportError:
        return []

    groups: dict[str, list[str]] = {}
    for p in list_ports.comports():
        if p.vid == TEENSY_VID and p.pid == TEENSY_DUAL_SERIAL_PID:
            groups.setdefault(p.serial_number or p.location or "?", []).append(p.device)

    found: list[DeviceInfo] = []
    for serial_no, ports in groups.items():
        if len(ports) != 2:
            continue
        for cmd in ports:
            idn = _probe_idn(cmd)
            if idn:
                data = ports[1] if cmd == ports[0] else ports[0]
                found.append(DeviceInfo(f"EZPP {serial_no} ({cmd})", "serial", cmd, data, idn))
                break
    return found
