"""Simulated EZPP device.

Speaks exactly the protocol in docs/spec.md, so the app (and the tests) can be
developed without hardware. The waveform matches the firmware's on-device
simulator (firmware/lib/ezpp_core/simwave.cpp): a 4-second LoRa-mesh-node cycle
of sleep, BLE spikes, a 122 mA transmit and a 6.1 mA receive window. The
INA3221 model matches sim_ina() there too, including range switching, shunt
overflow and the bypass FETs.

Faults can be injected to exercise the app's error handling.
"""

from __future__ import annotations

import collections
import threading
import time

import numpy as np

from ezpp import __version__
from ezpp.protocol import (
    RANGE_NAMES, EventKind, InaFlag, PacketType, Status, encode_acs_block, encode_event,
    encode_hello, encode_ina_block, encode_packet, encode_status, PROTO_VERSION,
)

BLOCK = 256
CYCLE_S = 4.0
RATE_MIN, RATE_MAX = 1000, 250_000
SUPPLY_RAW_5V = 3102  # 5.00 V × ½ on a 3.3 V, 12-bit ADC

INA_CT_US = (140, 204, 332, 588, 1100, 2116, 4156, 8244)
INA_CT_SHUNT_MIN_US = 332
INA_AVG = (1, 4, 16, 64, 128, 256, 512, 1024)
INA_BLOCK_CYCLES = 32
INA_BLOCK_MAX_AGE_S = 0.05
RANGE_SETTLE_NS = 100_000
# IN_CIRCUIT[ch - 1][range]: is the channel's shunt carrying the current?
IN_CIRCUIT = np.array([[1, 1, 1], [1, 1, 0], [1, 0, 0]], dtype=bool)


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


class SimInaModel:
    """Same model as SimInaModel / sim_ina() in firmware/lib/ezpp_core/simwave."""

    shunt_ohm = np.array([0.1, 1.0, 10.0])
    clamp_V = np.array([0.0, 0.30, 0.35])  # Schottky across the shunt; 0 = none
    bypass_ohm = 0.06
    upstream_ohm = 0.05
    supply_V = 4.0

    def read(self, amps: np.ndarray, rng_idx: int, rand: np.random.Generator):
        """Shunt and bus counts, shape (n, 3), for currents `amps` in range rng_idx."""
        a = np.asarray(amps, dtype=np.float64)[:, None]
        r = self.shunt_ohm[None, :]
        v_in = a * r
        clamp = self.clamp_V[None, :]
        v_in = np.where((clamp > 0) & (v_in > clamp), clamp, v_in)
        v_byp = a * (r * self.bypass_ohm / (r + self.bypass_ohm))
        v = np.where(IN_CIRCUIT[:, rng_idx][None, :], v_in, v_byp)
        noise = 0.5 * (rand.uniform(-1, 1, v.shape) + rand.uniform(-1, 1, v.shape))
        shunt = np.clip(np.round(v / 40e-6 + noise), -4096, 4095).astype(np.int16)
        node = self.supply_V - a * self.upstream_ohm - np.cumsum(v, axis=1)
        bus = np.clip(np.round(node / 8e-3), 0, 4095).astype(np.int16)
        return shunt, bus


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
        self.range = 2  # HIGH, like the firmware after power-up
        self.ina_ct = (588, 140)
        self.ina_avg = 1
        self.ina_bus = True
        self.ina_present = True
        self.ina_model = SimInaModel()
        self._range_switch_ns = -(1 << 62)
        self._ina_cycles = 0
        self._ina_pending: list[tuple] = []
        self._ina_last_flush = 0.0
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

    # INA3221 conversion schedule (see ina3221::Timing in the firmware)
    def ina_slot_ns(self) -> int:
        return (self.ina_ct[0] + (self.ina_ct[1] if self.ina_bus else 0)) * 1000

    def ina_cycle_ns(self) -> int:
        return self.ina_slot_ns() * 3 * self.ina_avg

    def ina_center_ns(self, ch: int) -> int:
        return (self.ina_avg - 1) * self.ina_slot_ns() * 3 // 2 + (ch - 1) * self.ina_slot_ns() \
            + self.ina_ct[0] * 500

    def ina_window_ns(self) -> int:
        return (self.ina_avg - 1) * self.ina_slot_ns() * 3 + self.ina_ct[0] * 1000

    def descriptor(self) -> dict:
        sensors = [{
            "id": "acs724", "kind": "fast_current", "pin": "A0", "adc_bits": 12,
            "vref_V": 3.3, "divider": 0.6667, "sens_V_per_A": 0.4, "zero_V": 2.5,
            "ratiometric": True, "supply_pin": "A1", "supply_divider": 0.5,
            "rate_hz": self.rate, "avg": self.avg,
        }, {
            "id": "ina3221", "kind": "precise_current", "present": self.ina_present,
            "addr": 64, "shunt_lsb_V": 4e-05, "bus_lsb_V": 0.008, "shunt_raw_max": 4095,
            "ct_shunt_us": self.ina_ct[0], "ct_bus_us": self.ina_ct[1], "avg": self.ina_avg,
            "bus_on": self.ina_bus, "cycle_us": self.ina_cycle_ns() // 1000,
            "window_us": self.ina_window_ns() // 1000, "vdut_ch": 3,
            "channels": [
                {"ch": 1, "shunt_ohm": 0.1, "ranges": [0, 1, 2]},
                {"ch": 2, "shunt_ohm": 1.0, "ranges": [0, 1]},
                {"ch": 3, "shunt_ohm": 10.0, "ranges": [0]},
            ],
        }]
        return {
            "proto": PROTO_VERSION, "fw": f"sim-{__version__}", "board": "simulator",
            "serial": "SIM0001", "ranges": list(RANGE_NAMES), "sensors": sensors, "sim": True,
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
            return f"OK {self._sent},{self._dropped},0,0,25.0,0"
        if k == "RANGE":
            if not args:
                return "ERR 100 missing argument"
            a = args[0].upper()
            if a == "AUTO":
                return "ERR 105 auto-ranging arrives in milestone 4"
            if a not in RANGE_NAMES:
                return "ERR 102 expected LOW, MID or HIGH"
            self._set_range(RANGE_NAMES.index(a))
            return "OK"
        if k == "RANGE?":
            return f"OK {RANGE_NAMES[self.range]}"
        if k == "INA?":
            return f"OK {int(self.ina_present)},0,0"
        if k == "INA:READ?":
            if not self.ina_present:
                return "ERR 104 INA3221 not found or not answering"
            amps = sim_current_A(np.array([self._cycle_pos(self.now_ns())]))
            sh, bus = self.ina_model.read(amps, self.range, self._rng)
            vals = [f"{x * 0.04:.3f}" for x in sh[0]] + [f"{x * 0.008:.3f}" for x in bus[0]]
            return "OK " + ",".join(vals)
        if k in ("INA:CT", "INA:AVG", "INA:BUS"):
            if not args:
                return "ERR 100 missing argument"
            if self.streaming:
                return "ERR 103 stop the stream first"
            if k == "INA:CT":
                if not args[0].isdigit() or int(args[0]) not in INA_CT_US:
                    return "ERR 102 conversion time must be 140, 204, 332, 588, 1100, 2116, 4156 or 8244"
                if int(args[0]) < INA_CT_SHUNT_MIN_US:
                    return "ERR 102 shunt conversion time must be at least 332"
                bus = self.ina_ct[1]
                if len(args) > 1:
                    if not args[1].isdigit() or int(args[1]) not in INA_CT_US:
                        return "ERR 102 bus conversion time must be 140, 204, 332, 588, 1100, 2116, 4156 or 8244"
                    bus = int(args[1])
                self.ina_ct = (int(args[0]), bus)
                return "OK"
            if k == "INA:AVG":
                if not args[0].isdigit() or int(args[0]) not in INA_AVG:
                    return "ERR 102 averaging must be 1, 4, 16, 64, 128, 256, 512 or 1024"
                self.ina_avg = int(args[0])
                return "OK"
            if args[0].upper() not in ("ON", "OFF", "1", "0"):
                return "ERR 102 expected ON or OFF"
            self.ina_bus = args[0].upper() in ("ON", "1")
            return "OK"
        if k == "INA:CT?":
            return f"OK {self.ina_ct[0]},{self.ina_ct[1]}"
        if k == "INA:AVG?":
            return f"OK {self.ina_avg}"
        if k == "INA:BUS?":
            return f"OK {int(self.ina_bus)}"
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
        if k in ("DUT:PWR", "CAL:ZERO", "UART:BAUD"):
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

    def _set_range(self, r: int) -> None:
        if r == self.range:
            return
        old, self.range = self.range, r
        self._range_switch_ns = self.now_ns()
        if self.streaming:
            self._emit(PacketType.EVENT, encode_event(self.now_ns(), EventKind.RANGE, r, old),
                       must_send=True)

    def _cycle_pos(self, t_ns) -> np.ndarray:
        """Position in the 4 s waveform cycle (permille) at device time t_ns."""
        cycle = int(CYCLE_S * 1e9)
        return ((np.asarray(t_ns, dtype=np.int64) - self._start_ns) % cycle) * 1000 // cycle

    def _ina_cycles_until(self, now_ns: int) -> None:
        """Generate every INA3221 cycle that has completed by now_ns."""
        if not self.ina_present:
            return
        cyc = self.ina_cycle_ns()
        due = (now_ns - self._start_ns) // cyc
        n = int(due - self._ina_cycles)
        if n <= 0:
            return
        ready = self._start_ns + (self._ina_cycles + 1 + np.arange(n, dtype=np.int64)) * cyc
        start = ready - cyc
        win = self.ina_window_ns()
        offs = np.linspace(-win / 2, win / 2, 8).astype(np.int64)
        switched = self._range_switch_ns + RANGE_SETTLE_NS > start
        flags_base = InaFlag.SIMULATED | (InaFlag.BUS_VALID if self.ina_bus else 0)
        for ch in (1, 2, 3):
            mid = start + self.ina_center_ns(ch)
            amps = sim_current_A(self._cycle_pos(mid[:, None] + offs[None, :])).mean(axis=1)
            shunt, bus = self.ina_model.read(amps, self.range, self._rng)
            s, b = shunt[:, ch - 1], bus[:, ch - 1]
            over = (s >= 4095) | (s <= -4096)
            flags = np.full(n, flags_base, dtype=np.uint8)
            flags |= np.where(over, InaFlag.OVERFLOW, 0).astype(np.uint8)
            flags |= np.where(switched, InaFlag.RANGE_SWITCH, 0).astype(np.uint8)
            flags |= np.where(~over & ~switched, InaFlag.VALID, 0).astype(np.uint8)
            cycle_no = (self._ina_cycles + np.arange(n)) & 0xFF
            self._ina_pending.append((mid, ch, flags, cycle_no, s, b if self.ina_bus else 0 * b,
                                      self.range))
        self._ina_cycles += n

    def _ina_flush(self, force: bool = False) -> None:
        if not self._ina_pending:
            return
        cycles = len(self._ina_pending[0][0]) * len(self._ina_pending) // 3
        if not force and cycles < INA_BLOCK_CYCLES \
                and time.monotonic() - self._ina_last_flush < INA_BLOCK_MAX_AGE_S:
            return
        # Interleave the per-channel arrays back into cycle order (ch1, ch2, ch3, …).
        t = np.concatenate([p[0] for p in self._ina_pending])
        ch = np.concatenate([np.full(len(p[0]), p[1], np.uint8) for p in self._ina_pending])
        fl = np.concatenate([p[2] for p in self._ina_pending])
        cy = np.concatenate([p[3] for p in self._ina_pending])
        sh = np.concatenate([p[4] for p in self._ina_pending])
        bu = np.concatenate([p[5] for p in self._ina_pending])
        rg = np.concatenate([np.full(len(p[0]), p[6], np.uint8) for p in self._ina_pending])
        self._ina_pending.clear()
        self._ina_last_flush = time.monotonic()
        order = np.argsort(t, kind="stable")
        for i in range(0, len(order), INA_BLOCK_CYCLES * 3):
            o = order[i:i + INA_BLOCK_CYCLES * 3]
            self._emit(PacketType.INA_BLOCK,
                       encode_ina_block(t[o], ch[o], rg[o], fl[o], cy[o], sh[o], bu[o]))

    def _start_stream(self) -> None:
        if self.streaming:
            return
        self._sent = self._dropped = 0
        self._emit(PacketType.HELLO, encode_hello(self.descriptor()), must_send=True)
        self._produced = 0
        self._ina_cycles = 0
        self._ina_pending.clear()
        self._ina_last_flush = time.monotonic()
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
            self._ina_cycles_until(self.now_ns())
            self._ina_flush()
            if time.monotonic() - last_status >= 1.0:
                last_status = time.monotonic()
                t = self.now_ns()
                self._emit(PacketType.TIME_SYNC, t.to_bytes(8, "little", signed=True))
                self._emit(PacketType.STATUS, encode_status(Status(
                    t, self._sent, self._dropped, 0, 0, 25.0, self.rate)))
            self._stop.wait(0.005)
