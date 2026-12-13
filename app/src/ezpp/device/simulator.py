"""Simulated EZPP device.

Speaks exactly the protocol in docs/spec.md, so the app (and the tests) can be
developed without hardware. The waveform matches the firmware's on-device
simulator (firmware/lib/ezpp_core/simwave.cpp): a 4-second LoRa-mesh-node cycle
of sleep, BLE spikes, a 122 mA transmit and a 6.1 mA receive window.

Faults can be injected to exercise the app's error handling.
"""

from __future__ import annotations

import collections
import threading
import time

import numpy as np

from ezpp import __version__
from ezpp.protocol import (
    EventKind, PacketType, Status, encode_acs_block, encode_event, encode_hello,
    encode_packet, encode_status, PROTO_VERSION,
)

BLOCK = 256
CYCLE_S = 4.0
RATE_MIN, RATE_MAX = 1000, 250_000
SUPPLY_RAW_5V = 3102  # 5.00 V × ½ on a 3.3 V, 12-bit ADC


def sim_current_A(pos_permille: np.ndarray) -> np.ndarray:
    """Current at each position in the 4 s cycle (0…999 permille)."""
    p = pos_permille
    out = np.full(p.shape, 12e-6, dtype=np.float64)
    out[(p >= 180) & (p < 200)] = 3e-3
    out[(p >= 200) & (p < 216)] = 9e-3
    out[(p >= 216) & (p < 446)] = 122e-3
    out[(p >= 446) & (p < 470)] = 9e-3
    out[(p >= 470) & (p < 700)] = 6.1e-3
    for a in (119, 821, 951):
        out[(p >= a) & (p < a + 3)] = 8.5e-3
    return out


def sim_acs_raw(first_index: int, n: int, rate_hz: int, rng: np.random.Generator,
                noise_A: float = 0.007) -> np.ndarray:
    idx = first_index + np.arange(n, dtype=np.int64)
    cycle = int(rate_hz * CYCLE_S)
    pos = (idx % cycle) * 1000 // cycle
    amps = sim_current_A(pos) + (rng.random(n) + rng.random(n) - 1.0) * noise_A
    volts = (2.5 + 0.4 * amps) * (2 / 3)
    return np.clip(volts * 4095 / 3.3 + 0.5, 0, 4095).astype(np.uint16)


class SimTransport:
    """In-memory stand-in for the two USB serial ports of a real device."""

    def __init__(self, *, drop_every: int = 0, corrupt_every: int = 0,
                 noise_A: float = 0.007, buffer_limit: int = 8 << 20, seed: int = 1) -> None:
        self.name = "Simulator"
        self._boot = time.monotonic_ns()
        self._replies: collections.deque[str] = collections.deque()
        self._data = bytearray()
        self._cv = threading.Condition()
        self._rng = np.random.default_rng(seed)
        self._noise = noise_A
        self._limit = buffer_limit
        self.drop_every = drop_every        # drop every Nth packet (tests)
        self.corrupt_every = corrupt_every  # flip a byte in every Nth packet (tests)

        self.rate = 100_000
        self.avg = 4
        self.streaming = False
        self._seq = 0
        self._sent = 0
        self._dropped = 0
        self._produced = 0   # samples generated since stream start
        self._start_ns = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._closed = False

    # ------------------------------------------------------------ transport API
    def send_line(self, line: str) -> None:
        reply = self._handle(line.strip())
        if reply is not None:
            with self._cv:
                self._replies.append(reply)
                self._cv.notify_all()

    def read_line(self, timeout: float) -> str | None:
        with self._cv:
            if not self._replies:
                self._cv.wait_for(lambda: bool(self._replies) or self._closed, timeout)
            return self._replies.popleft() if self._replies else None

    def read_data(self, max_bytes: int, timeout: float) -> bytes:
        with self._cv:
            if not self._data:
                self._cv.wait_for(lambda: bool(self._data) or self._closed, timeout)
            chunk = bytes(self._data[:max_bytes])
            del self._data[: len(chunk)]
            return chunk

    def flush_input(self) -> None:
        with self._cv:
            self._replies.clear()
            self._data.clear()

    def close(self) -> None:
        self._stop_stream()
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    # ---------------------------------------------------------------- device
    def now_ns(self) -> int:
        return time.monotonic_ns() - self._boot

    def descriptor(self) -> dict:
        return {
            "proto": PROTO_VERSION, "fw": f"sim-{__version__}", "board": "simulator",
            "serial": "SIM0001",
            "sensors": [{
                "id": "acs724", "kind": "fast_current", "pin": "A0", "adc_bits": 12,
                "vref_V": 3.3, "divider": 0.6667, "sens_V_per_A": 0.4, "zero_V": 2.5,
                "ratiometric": True, "supply_pin": "A1", "supply_divider": 0.5,
                "rate_hz": self.rate, "avg": self.avg,
            }],
            "sim": True,
        }

    def _handle(self, line: str) -> str | None:
        parts = line.split()
        if not parts:
            return None
        k = parts[0].upper()
        args = parts[1:]
        if k == "*IDN?":
            return f"OK EZPP,simulator,SIM0001,sim-{__version__}"
        if k == "SYS:VER?":
            return f"OK {PROTO_VERSION},sim-{__version__}"
        if k == "SYS:DESC?":
            import json
            return "OK " + json.dumps(self.descriptor(), separators=(",", ":"))
        if k == "SYS:STATUS?":
            return f"OK {self._sent},{self._dropped},0,0,25.0"
        if k == "STREAM":
            if not args:
                return "ERR 100 missing argument"
            a = args[0].upper()
            if a == "START":
                self._start_stream()
                return "OK"
            if a == "STOP":
                self._stop_stream()
                return "OK"
            return "ERR 102 expected START or STOP"
        if k == "STREAM?":
            return f"OK {int(self.streaming)}"
        if k in ("ACS:RATE", "ACS:AVG", "SIM"):
            if not args:
                return "ERR 100 missing argument"
            if self.streaming:
                return "ERR 103 stop the stream first"
            if k == "ACS:RATE":
                if not args[0].isdigit() or not RATE_MIN <= int(args[0]) <= RATE_MAX:
                    return "ERR 102 rate must be 1000..250000"
                self.rate = int(args[0])
                return "OK"
            if k == "ACS:AVG":
                if args[0] not in ("1", "4", "8", "16", "32"):
                    return "ERR 102 averaging must be 1, 4, 8, 16 or 32"
                self.avg = int(args[0])
                return "OK"
            if args[0].upper() in ("ON", "OFF", "1", "0"):
                return "OK"  # the simulator is always simulating
            return "ERR 102 expected ON or OFF"
        if k == "ACS:RATE?":
            return f"OK {self.rate}"
        if k == "ACS:AVG?":
            return f"OK {self.avg}"
        if k == "SIM?":
            return "OK 1"
        if k in ("RANGE", "RANGE?", "DUT:PWR", "INA:MODE", "CAL:ZERO", "UART:BAUD"):
            return "ERR 105 not implemented yet"
        return "ERR 101 unknown command"

    # ---------------------------------------------------------------- stream
    def _emit(self, ptype: int, payload: bytes, must_send: bool = False) -> None:
        self._seq = (self._seq + 1) & 0xFFFF
        if self.drop_every and self._seq % self.drop_every == 0 and not must_send:
            self._dropped += 1
            return
        pkt = bytearray(encode_packet(ptype, self._seq, payload))
        if self.corrupt_every and self._seq % self.corrupt_every == 0 and not must_send:
            pkt[len(pkt) // 2] ^= 0x40
        with self._cv:
            if len(self._data) + len(pkt) > self._limit and not must_send:
                self._dropped += 1  # the "USB buffer" is full: drop, like the firmware
                return
            self._data += pkt
            self._sent += 1
            self._cv.notify_all()

    def _start_stream(self) -> None:
        if self.streaming:
            return
        self._sent = self._dropped = 0
        self._emit(PacketType.HELLO, encode_hello(self.descriptor()), must_send=True)
        self._produced = 0
        self._start_ns = self.now_ns()
        self.streaming = True
        self._emit(PacketType.EVENT, encode_event(self.now_ns(), EventKind.STREAM, 1), must_send=True)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ezpp-sim", daemon=True)
        self._thread.start()

    def _stop_stream(self) -> None:
        if not self.streaming:
            return
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self.streaming = False
        self._emit(PacketType.EVENT, encode_event(self.now_ns(), EventKind.STREAM, 0), must_send=True)

    def _run(self) -> None:
        dt_ns = 1_000_000_000 // self.rate
        last_status = time.monotonic()
        while not self._stop.is_set():
            due = (self.now_ns() - self._start_ns) * self.rate // 1_000_000_000
            while self._produced + BLOCK <= due and not self._stop.is_set():
                raw = sim_acs_raw(self._produced, BLOCK, self.rate, self._rng, self._noise)
                t0 = self._start_ns + self._produced * 1_000_000_000 // self.rate
                self._emit(PacketType.ACS_BLOCK, encode_acs_block(t0, dt_ns, raw, SUPPLY_RAW_5V))
                self._produced += BLOCK
            if time.monotonic() - last_status >= 1.0:
                last_status = time.monotonic()
                t = self.now_ns()
                self._emit(PacketType.TIME_SYNC, t.to_bytes(8, "little", signed=True))
                self._emit(PacketType.STATUS, encode_status(Status(
                    t, self._sent, self._dropped, 0, 0, 25.0, self.rate)))
            self._stop.wait(0.005)
