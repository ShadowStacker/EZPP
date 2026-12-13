"""DeviceSession: one connected device.

Sends commands on the command channel and runs a reader thread that decodes
the data channel into the live buffer. The UI polls this object; it never
blocks on I/O.
"""

from __future__ import annotations

import collections
import json
import threading
import time
from dataclasses import dataclass

import numpy as np

from ezpp import PROTO_VERSION
from ezpp.core.acs import AcsConversion
from ezpp.core.livebuffer import LiveBuffer
from ezpp.protocol import (
    AcsBlock, ErrorMsg, Event, EventKind, Hello, PacketType, Status, StreamDecoder, parse,
)

from .transport import Transport

LIVE_SECONDS = 30.0
MAX_LIVE_SAMPLES = 8_000_000


class CommandError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"ERR {code} {message}")
        self.code = code
        self.message = message


@dataclass
class LogEntry:
    wall_time: float
    text: str


class DeviceSession:
    def __init__(self, transport: Transport) -> None:
        self.transport = transport
        self.decoder = StreamDecoder()
        self.conv = AcsConversion()
        self.buffer = LiveBuffer(1_000_000)
        self.descriptor: dict = {}
        self.idn = ""
        self.status: Status | None = None
        self.supply_V: float | None = None
        self.streaming = False
        self.log: collections.deque[LogEntry] = collections.deque(maxlen=500)
        self.acs_blocks = 0
        self.samples = 0

        self._cmd_lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._t_origin_ns: int | None = None
        self._rate_window: collections.deque[tuple[float, int]] = collections.deque(maxlen=50)

    # ------------------------------------------------------------- commands
    def command(self, line: str, timeout: float = 1.0) -> str:
        """Send one command and return the reply data (text after 'OK')."""
        with self._cmd_lock:
            self.transport.send_line(line)
            reply = self.transport.read_line(timeout)
        if reply is None:
            raise TimeoutError(f"no reply to {line!r}")
        if reply == "OK":
            return ""
        if reply.startswith("OK "):
            return reply[3:]
        if reply.startswith("ERR "):
            code, _, msg = reply[4:].partition(" ")
            raise CommandError(int(code) if code.isdigit() else 0, msg)
        raise ValueError(f"unexpected reply to {line!r}: {reply!r}")

    def connect(self) -> None:
        self.transport.flush_input()
        self.idn = self.command("*IDN?")
        proto = int(self.command("SYS:VER?").split(",")[0])
        if proto != PROTO_VERSION:
            raise RuntimeError(
                f"device speaks protocol v{proto}, this app speaks v{PROTO_VERSION}; "
                "update the firmware or the app")
        self._apply_descriptor(json.loads(self.command("SYS:DESC?")))
        self._log(f"Connected: {self.idn}")
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, name="ezpp-reader", daemon=True)
        self._reader.start()

    def close(self) -> None:
        try:
            if self.streaming:
                self.stop_stream()
        except Exception:
            pass
        self._stop.set()
        if self._reader:
            self._reader.join(timeout=2)
        self.transport.close()

    def start_stream(self) -> None:
        self.buffer.clear()
        self.decoder.reset_sequence()
        self._t_origin_ns = None
        self.acs_blocks = self.samples = 0
        self.command("STREAM START")
        self.streaming = True

    def stop_stream(self) -> None:
        self.command("STREAM STOP")
        self.streaming = False

    def set_rate(self, hz: int) -> None:
        self.command(f"ACS:RATE {hz}")
        self._apply_descriptor(json.loads(self.command("SYS:DESC?")))

    def set_device_sim(self, on: bool) -> None:
        self.command(f"SIM {'ON' if on else 'OFF'}")

    def zero(self, seconds: float = 1.0) -> float:
        """Treat the mean of the last `seconds` as zero current. Returns the offset."""
        _, v = self.buffer.latest(seconds)
        v = v[np.isfinite(v)]
        if len(v) == 0:
            raise RuntimeError("no data to zero on; start the stream first")
        self.conv.offset_A += float(np.mean(v))
        self._log(f"Zeroed: offset {self.conv.offset_A * 1e3:+.2f} mA")
        return self.conv.offset_A

    # ---------------------------------------------------------------- stats
    @property
    def rate_hz(self) -> int:
        s = self._acs_sensor()
        return int(s.get("rate_hz", 0)) if s else 0

    def data_rate_Bps(self) -> float:
        if len(self._rate_window) < 2:
            return 0.0
        (t0, b0), (t1, b1) = self._rate_window[0], self._rate_window[-1]
        return (b1 - b0) / (t1 - t0) if t1 > t0 else 0.0

    # --------------------------------------------------------------- reader
    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data = self.transport.read_data(65536, 0.05)
            except Exception as e:  # device unplugged etc.
                self._log(f"Data port error: {e}")
                self.streaming = False
                return
            if data:
                for pkt in self.decoder.feed(data):
                    try:
                        self._handle(pkt.type, parse(pkt))
                    except Exception as e:
                        self._log(f"Bad packet type 0x{pkt.type:02x}: {e}")
            self._rate_window.append((time.monotonic(), self.decoder.stats.bytes_in))

    def _handle(self, ptype: int, obj) -> None:
        if isinstance(obj, AcsBlock):
            if self._t_origin_ns is None:
                self._t_origin_ns = obj.t0_ns
            amps = self.conv.to_amps(obj.samples, obj.supply_raw)
            t0 = (obj.t0_ns - self._t_origin_ns) * 1e-9
            self.buffer.append_block(t0, obj.dt_ns * 1e-9, amps)
            if obj.supply_raw is not None:
                self.supply_V = self.conv.supply_volts(obj.supply_raw)
            self.acs_blocks += 1
            self.samples += len(amps)
        elif isinstance(obj, Status):
            self.status = obj
        elif isinstance(obj, Hello):
            self._apply_descriptor(obj.descriptor)
        elif isinstance(obj, Event):
            if obj.kind == EventKind.STREAM:
                self._log("Stream started" if obj.a else "Stream stopped")
            else:
                self._log(f"Event {obj.kind} a={obj.a} b={obj.b} value={obj.value}")
        elif isinstance(obj, ErrorMsg):
            self._log(f"Device error {obj.code}: {obj.message}")
        elif ptype == PacketType.TIME_SYNC:
            pass  # clock alignment arrives with recording (milestone 7)

    def _apply_descriptor(self, desc: dict) -> None:
        self.descriptor = desc
        sensor = self._acs_sensor()
        if sensor:
            offset = self.conv.offset_A
            self.conv = AcsConversion.from_descriptor(sensor)
            self.conv.offset_A = offset
            rate = int(sensor.get("rate_hz", 100_000))
            cap = int(min(MAX_LIVE_SAMPLES, max(100_000, rate * LIVE_SECONDS)))
            if cap != self.buffer.capacity:
                self.buffer = LiveBuffer(cap)

    def _acs_sensor(self) -> dict | None:
        for s in self.descriptor.get("sensors", []):
            if s.get("id") == "acs724":
                return s
        return None

    def _log(self, text: str) -> None:
        self.log.append(LogEntry(time.time(), text))
