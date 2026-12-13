"""Simulated EZPP device.

Speaks exactly the protocol in docs/spec.md, so the app (and the tests) can be
developed without hardware. The waveform matches the firmware's on-device
simulator (firmware/lib/ezpp_core/simwave.cpp): a 4-second LoRa-mesh-node cycle
of sleep, BLE spikes, a 122 mA transmit and a 6.1 mA receive window. The
INA3221 model matches sim_ina() there too, including range switching, shunt
overflow and the bypass FETs.

Like the firmware it also does auto-ranging (fast ACS724 trips and precise
INA3221 decisions, with the same logic: ezpp.core.autorange), the DUT power
switch and the overcurrent cut-off. SIM:LOAD adds a constant load.

Milestone 5: the simulated node also drives the marker inputs (M0 while
transmitting, M1 while receiving, M2 for BLE spikes), prints a Meshtastic-style
log on its "UART" and makes the LTC4150 tick, from the same script as the
firmware (sim_activity / sim_log_line in simwave.cpp).

Milestone 6: the simulated hardware can be a little off nominal (SimErrors:
INA3221 gains and offsets, ACS724 zero and sensitivity, bus voltage), so the
calibration wizard has something to correct; SIM:WAVE OFF leaves only the
constant SIM:LOAD, like a reference resistor; CAL:… keeps a calibration in a
simulated EEPROM.

Faults can be injected to exercise the app's error handling.
"""

from __future__ import annotations

import collections
import json
import threading
import time
from dataclasses import dataclass

import numpy as np

from ezpp import __version__
from ezpp.core import trigger as trg
from ezpp.core.autorange import HIGH, LOW, AutoRanger, fast_target, join_cycle
from ezpp.protocol import (
    RANGE_NAMES, EventKind, InaFlag, PacketType, Status, UartFlag, encode_acs_block,
    encode_event, encode_hello, encode_ina_block, encode_packet, encode_status,
    encode_uart_line, PROTO_VERSION,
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
INA_KEEP_RECORDS = 6    # last 2 cycles stay pending: a fast switch may still flag them
FAST_WINDOW = 16        # ACS724 samples averaged by the fast path
DUT_LIMIT_DEFAULT_MA = 1000
NEVER = 1 << 62
RANGE_SETTLE_NS = 100_000
LTC_SENSE_OHM = 0.05
LTC_C_PER_TICK = 1.0 / (32.55 * LTC_SENSE_OHM)   # 0.6144 C = 0.1707 mAh
MARKER_PINS = (20, 21, 22, 23)
UART_BAUD_DEFAULT = 115_200
UART_MAX_LINE = 480

# The simulated node's script for each 4 s cycle: (ms, kind, arg, level).
# Same table as sim_activity() in firmware/lib/ezpp_core/simwave.cpp.
MARKER, LINE = 0, 1
WAKE, SEND, START_TX, TX_DONE, RX, SLEEP = range(6)
SIM_ACTIVITY = (
    (476, MARKER, 2, 1), (488, MARKER, 2, 0),
    (720, LINE, WAKE, 0), (800, LINE, SEND, 0),
    (864, MARKER, 0, 1), (864, LINE, START_TX, 0),
    (1784, MARKER, 0, 0), (1784, LINE, TX_DONE, 0),
    (1880, MARKER, 1, 1), (2796, LINE, RX, 0),
    (2800, MARKER, 1, 0), (2804, LINE, SLEEP, 0),
    (3284, MARKER, 2, 1), (3296, MARKER, 2, 0),
    (3804, MARKER, 2, 1), (3816, MARKER, 2, 0),
)


def sim_log_line(which: int, cycle: int, uptime_ms: int) -> str:
    """Line `which` of cycle `cycle`; same text as sim_log_line() in the firmware."""
    ident = ((cycle * 2654435761) & 0xFFFFFFFF) ^ 0x3F2A9C11
    s = uptime_ms // 1000
    head = f"{(s // 3600) % 24:02d}:{(s // 60) % 60:02d}:{s % 60:02d} {s}"
    return {
        WAKE: f"DEBUG | {head} [Power] Wake from light sleep (timer)",
        SEND: f"DEBUG | {head} [Router] Sending packet id=0x{ident:08x} to=^all hop_lim=3",
        START_TX: f"DEBUG | {head} [RadioIf] Started Tx (id=0x{ident:08x} len=48)",
        TX_DONE: f"DEBUG | {head} [RadioIf] Completed sending (id=0x{ident:08x})",
        RX: f"INFO  | {head} [RadioIf] Lora RX (id=0x{ident ^ 0x5A5A5A5A:08x} from=!a3f2c1d0 "
            f"hop_lim=2 rssi=-{90 + cycle % 15})",
        SLEEP: f"DEBUG | {head} [Power] Entering light sleep for 1916 ms",
    }.get(which, "?")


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


@dataclass
class SimErrors:
    """How far the simulated hardware is from nominal. SimTransport() is
    ideal; the app's "Simulator" entry uses typical(), so that calibrating
    it makes a visible difference."""
    ina_gain: tuple = (1.0, 1.0, 1.0)        # what each channel reads ÷ the truth
    ina_offset_A: tuple = (0.0, 0.0, 0.0)    # added to each channel's reading
    acs_zero_V: float = 2.5
    acs_sens_V_per_A: float = 0.4
    vbus_gain: float = 1.0

    @classmethod
    def typical(cls) -> SimErrors:
        # Within the parts' specs: INA3221 gain ±0.25 %, offset ±40 µV (plus
        # shunt tolerance 1 %); ACS724 zero ±10 mV, sensitivity ±1 %.
        return cls((1.0034, 1.0070, 0.9955), (380e-6, -42e-6, 3.8e-6), 2.4973, 0.4028, 0.997)


CAL_DEFAULT = {
    "date": 0, "note": "",
    "ina": [{"ch": c, "gain": 1.0, "offset_A": 0.0} for c in (1, 2, 3)],
    "acs": {"zero_V": 2.5, "sens_V_per_A": 0.4}, "vbus_gain": 1.0,
}


class SimInaModel:
    """Same model as SimInaModel / sim_ina() in firmware/lib/ezpp_core/simwave."""

    shunt_ohm = np.array([0.1, 1.0, 10.0])
    clamp_V = np.array([0.0, 0.30, 0.35])  # Schottky across the shunt; 0 = none
    bypass_ohm = 0.06
    upstream_ohm = 0.05
    supply_V = 4.0
    gain = np.array([1.0, 1.0, 1.0])       # SimErrors
    offset_A = np.array([0.0, 0.0, 0.0])
    vbus_gain = 1.0

    def read(self, amps: np.ndarray, rng_idx: int, rand: np.random.Generator):
        """Shunt and bus counts, shape (n, 3), for currents `amps` in range rng_idx."""
        a = np.asarray(amps, dtype=np.float64)[:, None]
        r = self.shunt_ohm[None, :]
        v_in = a * r
        clamp = self.clamp_V[None, :]
        v_in = np.where((clamp > 0) & (v_in > clamp), clamp, v_in)
        v_byp = a * (r * self.bypass_ohm / (r + self.bypass_ohm))
        v = np.where(IN_CIRCUIT[:, rng_idx][None, :], v_in, v_byp)
        read = v * self.gain[None, :] + self.offset_A[None, :] * r   # what the ADC sees
        noise = 0.5 * (rand.uniform(-1, 1, v.shape) + rand.uniform(-1, 1, v.shape))
        shunt = np.clip(np.round(read / 40e-6 + noise), -4096, 4095).astype(np.int16)
        node = self.supply_V - a * self.upstream_ohm - np.cumsum(v, axis=1)
        bus = np.clip(np.round(node * self.vbus_gain / 8e-3), 0, 4095).astype(np.int16)
        return shunt, bus


class SimTransport:
    """In-memory stand-in for the two USB serial ports of a real device."""

    # The simulated EEPROM outlives a connection, like the real one.
    eeprom: dict[str, dict] = {}

    def __init__(self, *, drop_every: int = 0, corrupt_every: int = 0,
                 noise_A: float = 0.007, buffer_limit: int = 8 << 20, seed: int = 1,
                 errors: SimErrors | None = None, serial: str = "SIM0001") -> None:
        self.name = "Simulator"
        self._boot = time.monotonic_ns()
        self._replies: collections.deque[str] = collections.deque()
        self._data = bytearray()
        self._cv = threading.Condition()
        self._lock = threading.RLock()    # device state: commands vs. the generator thread
        self._rng = np.random.default_rng(seed)
        self._noise = noise_A
        self._limit = buffer_limit
        self.drop_every = drop_every        # drop every Nth packet (tests)
        self.corrupt_every = corrupt_every  # flip a byte in every Nth packet (tests)

        self.rate = 100_000
        self.avg = 4
        # Range: HIGH and manual, like the firmware after power-up
        self.range = HIGH
        self.range_auto = False
        self.ranger = AutoRanger()
        self._range_switch_ns = -NEVER
        self._seen_switch = -NEVER
        # INA3221
        self.ina_ct = (588, 140)
        self.ina_avg = 1
        self.ina_bus = True
        self.ina_present = True
        self.errors = errors or SimErrors()
        self.ina_model = SimInaModel()
        self.ina_model.gain = np.array(self.errors.ina_gain, dtype=np.float64)
        self.ina_model.offset_A = np.array(self.errors.ina_offset_A, dtype=np.float64)
        self.ina_model.vbus_gain = self.errors.vbus_gain
        self.serial = serial
        self.sim_wave = True
        # Milestone 8: the device trigger
        self.trig = {"source": "OFF", "marker": 0, "cond": "RISE", "level_mA": 50.0, "hyst_mA": 5.0,
                     "time_us": 1000, "holdoff_ms": 0, "mode": "NORMAL"}
        self.trig_det = trg.TriggerDetector()
        self.trig_armed = False
        stored = SimTransport.eeprom.get(serial)
        self.cal = json.loads(json.dumps(stored or CAL_DEFAULT))
        self.cal_source = "eeprom" if stored else "default"
        self._ina_cycles = 0
        self._ina_pending: list[list] = []
        self._ina_last_flush = 0.0
        # DUT power switch (on at power-up) and the extra simulated load
        self.dut_on = True
        self.dut_limit_mA = DUT_LIMIT_DEFAULT_MA
        self.dut_fault_mA: int | None = None
        self._load_hist_t = [-NEVER]
        self._load_hist_A = [0.0]
        self._dut_hist_t = [-NEVER]
        self._dut_hist_on = [True]
        self._dut_on_at_ns: int | None = None
        # Milestone 5: LTC4150, marker inputs, DUT serial log
        self.ltc_net = self.ltc_discharge = 0
        self._ltc_charge_C = 0.0
        self.marker_mask = 0
        self.marker_level = [0, 0, 0, 0]
        self.marker_edges = [0, 0, 0, 0]
        self.uart_on = False
        self.uart_baud = UART_BAUD_DEFAULT
        self.uart_lines = 0
        self.uart_bytes = 0
        self.uart_last = ""
        self._act_cycle = 0
        self._act_idx = 0
        # Stream
        self.streaming = False
        self._seq = 0
        self._sent = 0
        self._dropped = 0
        self._produced = 0   # ACS samples generated since stream start
        self._acs_tail = np.zeros(0)
        self._start_ns = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._closed = False

    # ------------------------------------------------------------ transport API
    def send_line(self, line: str) -> None:
        with self._lock:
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
        c = self.ranger.cfg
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
        }, {
            "id": "ltc4150", "kind": "coulomb_counter", "int_pin": 2, "pol_pin": 3,
            "sense_ohm": LTC_SENSE_OHM, "C_per_tick": round(LTC_C_PER_TICK, 6),
        }]
        mA = lambda pair: [round(x * 1e3, 3) for x in pair]  # noqa: E731
        return {
            "proto": PROTO_VERSION, "fw": f"sim-{__version__}", "board": "simulator",
            "serial": self.serial, "ranges": list(RANGE_NAMES), "sensors": sensors,
            "autorange": {"up_mA": mA(c.up_A), "down_mA": mA(c.down_A),
                          "fast_up_mA": mA(c.fast_up_A), "hold_ms": c.hold_ns / 1e6},
            "dut_power": {"limit_mA": self.dut_limit_mA},
            "markers": {"pins": list(MARKER_PINS), "enabled": self.marker_mask},
            "uart": {"rx_pin": 0, "on": self.uart_on, "baud": self.uart_baud,
                     "max_line": UART_MAX_LINE},
            "trigger": {"out_pin": 8, "in_pin": 9, "sources": ["CURRENT", "MARKER", "EXT"]},
            "sim": True,
        }

    # -------------------------------------------------------------- commands
    def _handle(self, line: str) -> str | None:
        parts = line.split()
        if not parts:
            return None
        k = parts[0].upper()
        args = parts[1:]
        if not self.streaming:
            self._service_dut_timer(self.now_ns())
        if k == "*IDN?":
            return f"OK EZPP,simulator,{self.serial},sim-{__version__}"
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
                if not self.ina_present:
                    return "ERR 103 auto-ranging needs the INA3221"
                self.range_auto = True
                return "OK"
            if a not in RANGE_NAMES:
                return "ERR 102 expected AUTO, LOW, MID or HIGH"
            self.range_auto = False
            self._switch(RANGE_NAMES.index(a), self.now_ns(), auto=False)
            return "OK"
        if k == "RANGE?":
            return f"OK {RANGE_NAMES[self.range]}"
        if k == "RANGE:AUTO?":
            return f"OK {int(self.range_auto)}"
        if k == "DUT:PWR":
            if not args:
                return "ERR 100 missing argument"
            a = args[0].upper()
            now = self.now_ns()
            if a == "CYCLE":
                ms = 1000
                if len(args) > 1:
                    if not args[1].isdigit() or not 10 <= int(args[1]) <= 60_000:
                        return "ERR 102 off time must be 10..60000 ms"
                    ms = int(args[1])
                self._set_dut(False, now)
                self._dut_on_at_ns = now + ms * 1_000_000
                return "OK"
            if a in ("ON", "1", "OFF", "0"):
                on = a in ("ON", "1")
                self._dut_on_at_ns = None
                if on:
                    self.dut_fault_mA = None
                self._set_dut(on, now)
                return "OK"
            return "ERR 102 expected ON, OFF or CYCLE"
        if k == "DUT:PWR?":
            return f"OK {int(self.dut_on)}"
        if k == "DUT:LIMIT":
            if not args:
                return "ERR 100 missing argument"
            if not args[0].isdigit() or not 50 <= int(args[0]) <= 3000:
                return "ERR 102 limit must be 50..3000 mA"
            self.dut_limit_mA = int(args[0])
            return "OK"
        if k == "DUT:LIMIT?":
            return f"OK {self.dut_limit_mA}"
        if k == "DUT:FAULT?":
            return "OK 0" if self.dut_fault_mA is None else f"OK 1,{self.dut_fault_mA}"
        if k == "SIM:LOAD":
            if not args:
                return "ERR 100 missing argument"
            try:
                ma = float(args[0])
            except ValueError:
                ma = -1.0
            if not 0 <= ma <= 3000:
                return "ERR 102 load must be 0..3000 mA"
            self.set_load(ma * 1e-3, self.now_ns())
            return "OK"
        if k == "SIM:LOAD?":
            return f"OK {self.sim_load_A * 1e3:g}"
        if k == "INA?":
            return f"OK {int(self.ina_present)},0,0"
        if k == "INA:READ?":
            if not self.ina_present:
                return "ERR 104 INA3221 not found or not answering"
            amps = self._amps_at(np.array([self.now_ns()]))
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
        if k == "LTC?":
            return f"OK {self.ltc_net},{self.ltc_discharge},0"
        if k == "MARK:EN":
            if not args:
                return "ERR 100 missing argument"
            if not args[0].isdigit() or int(args[0]) > 15:
                return "ERR 102 mask must be 0..15 (bit i = Mi)"
            self._set_markers(int(args[0]), self.now_ns())
            return "OK"
        if k == "MARK:EN?":
            return f"OK {self.marker_mask}"
        if k == "MARK?":
            return "OK " + ",".join(
                str(self.marker_level[i]) if self.marker_mask & (1 << i) else "-" for i in range(4))
        if k == "UART":
            if not args:
                return "ERR 100 missing argument"
            if args[0].upper() not in ("ON", "OFF", "1", "0"):
                return "ERR 102 expected ON or OFF"
            self.uart_on = args[0].upper() in ("ON", "1")
            return "OK"
        if k == "UART?":
            return f"OK {int(self.uart_on)},{self.uart_baud},{self.uart_lines},{self.uart_bytes}"
        if k == "UART:BAUD":
            if not args:
                return "ERR 100 missing argument"
            if not args[0].isdigit() or not 300 <= int(args[0]) <= 3_000_000:
                return "ERR 102 baud must be 300..3000000"
            self.uart_baud = int(args[0])
            return "OK"
        if k == "UART:BAUD?":
            return f"OK {self.uart_baud}"
        if k == "UART:LAST?":
            return f"OK {self.uart_last}" if self.uart_last else "OK"
        if k == "SIM:WAVE":
            if not args or args[0].upper() not in ("ON", "OFF", "1", "0"):
                return "ERR 102 expected ON or OFF"
            self.sim_wave = args[0].upper() in ("ON", "1")
            return "OK"
        if k == "SIM:WAVE?":
            return f"OK {int(self.sim_wave)}"
        if k.startswith("CAL:"):
            return self._cal_command(k, args, line)
        if k.startswith("TRIG"):
            return self._trig_command(k, args)
        return "ERR 101 unknown command"

    # ------------------------------------------------------------ device state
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

    def _event(self, t_ns: int, kind: int, a: int = 0, b: int = 0, value: int = 0) -> None:
        if self.streaming:
            self._emit(PacketType.EVENT, encode_event(int(t_ns), kind, a, b, value), must_send=True)

    def _switch(self, r: int, t_ns: int, auto: bool) -> None:
        """Change range at device time t_ns (like range::switch_to)."""
        if r == self.range:
            return
        old, self.range = self.range, r
        self._range_switch_ns = int(t_ns)
        # INA records still pending whose window reaches past the switch were
        # measured across it (the generator is up to one ACS block behind).
        half = self.ina_window_ns() // 2
        for rec in self._ina_pending:
            if rec[0] + half >= t_ns - RANGE_SETTLE_NS:
                rec[3] = (rec[3] | InaFlag.RANGE_SWITCH) & ~InaFlag.VALID
        self._event(t_ns, EventKind.RANGE, r, old, int(auto))

    def _set_dut(self, on: bool, t_ns: int) -> None:
        if on == self.dut_on:
            return
        self.dut_on = on
        self._dut_hist_t.append(int(t_ns))
        self._dut_hist_on.append(on)
        self._event(t_ns, EventKind.DUT_POWER, int(on))

    @property
    def sim_load_A(self) -> float:
        return self._load_hist_A[-1]

    def set_load(self, amps: float, t_ns: int) -> None:
        """Extra constant load from device time t_ns on (SIM:LOAD)."""
        with self._lock:
            self._load_hist_t.append(int(t_ns))
            self._load_hist_A.append(float(amps))

    def _service_dut_timer(self, now_ns: int) -> None:
        if self._dut_on_at_ns is not None and now_ns >= self._dut_on_at_ns:
            t, self._dut_on_at_ns = self._dut_on_at_ns, None
            self._set_dut(True, t)

    # -------------------------------------------------------- calibration
    def _cal_command(self, k: str, args: list[str], line: str) -> str:
        def num(s: str) -> float | None:
            try:
                v = float(s)
            except ValueError:
                return None
            return v if np.isfinite(v) else None

        c = self.cal
        if k == "CAL:GET?":
            out = {"version": 1, "source": self.cal_source,
                   "eeprom": "ok" if self.serial in SimTransport.eeprom else "blank", **c}
            return "OK " + json.dumps(out, separators=(",", ":"))
        if k == "CAL:SAVE":
            if self.streaming:
                return "ERR 103 stop the stream first"
            SimTransport.eeprom[self.serial] = json.loads(json.dumps(c))
            self.cal_source = "eeprom"
            return "OK"
        if k == "CAL:DEFAULTS":
            self.cal = json.loads(json.dumps(CAL_DEFAULT))
        elif k == "CAL:INA":
            if len(args) < 3:
                return "ERR 100 missing argument"
            g, o = num(args[1]), num(args[2])
            if args[0] not in ("1", "2", "3"):
                return "ERR 102 channel must be 1..3"
            if g is None or not 0.8 <= g <= 1.25:
                return "ERR 102 gain must be 0.8..1.25"
            if o is None or abs(o) > 0.05:
                return "ERR 102 offset must be within +-0.05 A"
            c["ina"][int(args[0]) - 1].update(gain=g, offset_A=o)
        elif k == "CAL:ACS":
            if len(args) < 2:
                return "ERR 100 missing argument"
            z, s = num(args[0]), num(args[1])
            if z is None or s is None or not (2.3 <= z <= 2.7 and 0.3 <= s <= 0.5):
                return "ERR 102 zero must be 2.3..2.7 V, sensitivity 0.3..0.5 V/A"
            c["acs"] = {"zero_V": z, "sens_V_per_A": s}
        elif k == "CAL:VBUS":
            g = num(args[0]) if args else None
            if g is None or not 0.9 <= g <= 1.1:
                return "ERR 102 gain must be 0.9..1.1"
            c["vbus_gain"] = g
        elif k == "CAL:DATE":
            if not args or not args[0].isdigit():
                return "ERR 102 expected seconds since 1970"
            c["date"] = int(args[0])
        elif k == "CAL:NOTE":
            text = line.split(None, 1)[1] if len(line.split(None, 1)) > 1 else ""
            c["note"] = "".join(ch for ch in text if 0x20 <= ord(ch) < 0x7F
                                and ch not in '"\\')[:31]
        else:
            return "ERR 101 unknown command"
        self.cal_source = "unsaved"
        return "OK"

    # -------------------------------------------------- milestone 5 inputs
    def _set_markers(self, mask: int, t_ns: int) -> None:
        for i in range(4):
            bit = 1 << i
            if mask & bit and not self.marker_mask & bit:
                self.marker_level[i] = 0
                self._event(t_ns, EventKind.MARKER, i, 0, self.marker_edges[i])
        self.marker_mask = mask

    def _marker_edge(self, i: int, level: int, t_ns: int) -> None:
        if not self.marker_mask & (1 << i) or self.marker_level[i] == level:
            return
        self.marker_level[i] = level
        self.marker_edges[i] += 1
        self._event(t_ns, EventKind.MARKER, i, level, self.marker_edges[i])
        if self.trig["source"] == "MARKER" and self.trig["marker"] == i:
            self._trig_fires(self.trig_det.feed([t_ns], [level]), None)

    # ---------------------------------------------------------- triggers (M8)
    def _trig_command(self, k: str, args: list[str]) -> str:
        c = self.trig
        def num(s):
            try:
                return float(s)
            except ValueError:
                return None
        if k == "TRIG:SRC":
            a = args[0].upper() if args else ""
            if a == "MARKER":
                if len(args) < 2 or args[1] not in ("0", "1", "2", "3"):
                    return "ERR 102 MARKER needs an input 0..3"
                c["marker"] = int(args[1])
            elif a not in ("OFF", "CURRENT", "EXT"):
                return "ERR 102 expected OFF, CURRENT, MARKER <0..3> or EXT"
            c["source"] = a
        elif k == "TRIG:COND":
            a = args[0].upper() if args else ""
            if a not in trg.COND_NAMES:
                return "ERR 102 expected RISE, FALL, LONGER or SHORTER"
            c["cond"] = a
        elif k in ("TRIG:LEVEL", "TRIG:HYST"):
            v = num(args[0]) if args else None
            lo, hi = (-3000, 3000) if k == "TRIG:LEVEL" else (0, 1000)
            if v is None or not lo <= v <= hi:
                return f"ERR 102 {'level' if k == 'TRIG:LEVEL' else 'hysteresis'} out of range"
            c["level_mA" if k == "TRIG:LEVEL" else "hyst_mA"] = v
        elif k in ("TRIG:TIME", "TRIG:HOLDOFF"):
            if not args or not args[0].isdigit():
                return "ERR 102 expected a whole number"
            v = int(args[0])
            if (k == "TRIG:TIME" and not 1 <= v <= 60_000_000) or (k == "TRIG:HOLDOFF" and v > 3_600_000):
                return "ERR 102 out of range"
            c["time_us" if k == "TRIG:TIME" else "holdoff_ms"] = v
        elif k == "TRIG:MODE":
            a = args[0].upper() if args else ""
            if a not in ("NORMAL", "SINGLE"):
                return "ERR 102 expected NORMAL or SINGLE"
            c["mode"] = a
        elif k in ("TRIG:ARM", "TRIG:DISARM"):
            self.trig_armed = k == "TRIG:ARM"
            self.trig_det.armed = self.trig_armed
            return "OK"
        elif k == "TRIG:FORCE":
            if not self.streaming:
                return "ERR 103 only while streaming"
            self._event(self.now_ns(), EventKind.TRIGGER, 4, self.trig_det.count & 0xFFFF, 0)
            return "OK"
        elif k == "TRIG?":
            return f"OK {int(self.trig_armed)},{self.trig_det.count}"
        elif k == "TRIG:CONF?":
            return "OK " + json.dumps({**c, "armed": self.trig_armed, "count": self.trig_det.count},
                                      separators=(",", ":"))
        else:
            return "ERR 101 unknown command"
        self._trig_configure()
        return "OK"

    def _trig_configure(self) -> None:
        """Like trigger::apply(): CURRENT works in samples, digital sources in ns."""
        c = self.trig
        cond = trg.COND_NAMES.index(c["cond"])
        mode = trg.SINGLE if c["mode"] == "SINGLE" else trg.NORMAL
        if c["source"] == "CURRENT":
            self.trig_det.configure(cond, c["level_mA"] * 1e-3, c["hyst_mA"] * 1e-3,
                                    c["time_us"] * self.rate // 1_000_000,
                                    c["holdoff_ms"] * self.rate // 1000, mode)
        else:
            self.trig_det.configure(cond, 0.5, 0.0, c["time_us"] * 1000,
                                    c["holdoff_ms"] * 1_000_000, mode)
        self.trig_det.armed = self.trig_armed

    def _trig_fires(self, fires, avg) -> None:
        c = self.trig
        pulse = c["cond"] in ("LONGER", "SHORTER")
        source = {"CURRENT": 1, "MARKER": 2, "EXT": 3}.get(c["source"], 0)
        for f in fires:
            if source == 1:
                t = self._start_ns + f.t * 1_000_000_000 // self.rate
                value = f.width * 1_000_000 // self.rate if pulse else \
                    int(round(float(avg[f.index]) * 1e6))
            else:
                t = f.t
                value = f.width // 1000 if pulse else 0
            self._event(t, EventKind.TRIGGER, source, self.trig_det.count & 0xFFFF, value)
        self.trig_armed = self.trig_det.armed

    def _uart_line(self, text: str, t_ns: int) -> None:
        if not self.uart_on:
            return
        self.uart_lines += 1
        self.uart_bytes += len(text) + 2
        self.uart_last = text
        self._emit(PacketType.UART_LINE, encode_uart_line(int(t_ns), text, UartFlag.SIMULATED))

    def _act_ns(self) -> int:
        ms = SIM_ACTIVITY[self._act_idx][0]
        return self._start_ns + self._act_cycle * int(CYCLE_S * 1e9) + ms * 1_000_000

    def _activity(self) -> None:
        """Play the next step of the node's script (like simact::service)."""
        t = self._act_ns()
        _, kind, arg, level = SIM_ACTIVITY[self._act_idx]
        powered = self.dut_on and self.sim_wave   # a switched-off node does nothing
        if kind == MARKER:
            self._marker_edge(arg, level if powered else 0, t)
        elif powered:
            self._uart_line(sim_log_line(arg, self._act_cycle, t // 1_000_000), t)
        self._act_idx += 1
        if self._act_idx == len(SIM_ACTIVITY):
            self._act_idx = 0
            self._act_cycle += 1

    def _ltc(self, t: np.ndarray, amps: np.ndarray) -> None:
        """LTC4150 ticks from the (noise-free) current of one ACS block."""
        cum = self._ltc_charge_C + np.cumsum(amps) / self.rate
        n_before = int(self._ltc_charge_C // LTC_C_PER_TICK)
        n_after = np.floor(cum / LTC_C_PER_TICK).astype(np.int64)
        for k in np.flatnonzero(np.diff(n_after, prepend=n_before) > 0):
            self.ltc_net += 1
            self.ltc_discharge += 1
            self._event(int(t[k]), EventKind.LTC_TICK, 1, 1, self.ltc_net)
        self._ltc_charge_C = float(cum[-1])

    def _cycle_pos(self, t_ns) -> np.ndarray:
        """Position in the 4 s waveform cycle (permille) at device time t_ns."""
        cycle = int(CYCLE_S * 1e9)
        return ((np.asarray(t_ns, dtype=np.int64) - self._start_ns) % cycle) * 1000 // cycle

    def _amps_at(self, t_ns) -> np.ndarray:
        """True DUT current at device times t_ns: waveform + load, 0 while off."""
        t = np.asarray(t_ns, dtype=np.int64)
        on = np.asarray(self._dut_hist_on)[np.searchsorted(self._dut_hist_t, t, side="right") - 1]
        load = np.asarray(self._load_hist_A)[np.searchsorted(self._load_hist_t, t, side="right") - 1]
        wave = sim_current_A(self._cycle_pos(t)) if self.sim_wave else 0.0
        return np.where(on, wave + load, 0.0)

    # ---------------------------------------------------------------- stream
    def _advance_to(self, now_ns: int) -> None:
        """Generate everything up to now_ns, in time order: ACS724 blocks,
        INA3221 cycles and the power-cycle timer can all change the state
        the others see (range, DUT power)."""
        with self._lock:
            acs_ns = 1_000_000_000 / self.rate
            cyc = self.ina_cycle_ns()
            while True:
                # Each item has a key (the earliest time it can affect) and is
                # ready once complete. Work strictly in key order and stop at
                # the first item that is not complete yet; an ACS block is keyed
                # by its first sample, so a fast-path trip inside it is seen
                # before an INA3221 cycle that ends later in the same block.
                acs_key = self._start_ns + int(self._produced * acs_ns)
                acs_end = self._start_ns + int((self._produced + BLOCK - 1) * acs_ns)
                ina_key = self._start_ns + (self._ina_cycles + 1) * cyc if self.ina_present else NEVER
                dut_key = self._dut_on_at_ns if self._dut_on_at_ns is not None else NEVER
                act_key = self._act_ns()
                key = min(acs_key, ina_key, dut_key, act_key)
                if key == act_key:
                    if act_key > now_ns:
                        break
                    self._activity()
                elif key == dut_key:
                    if dut_key > now_ns:
                        break
                    self._service_dut_timer(dut_key)
                elif key == acs_key:
                    if acs_end > now_ns:
                        break
                    self._acs_block()
                else:
                    if ina_key > now_ns:
                        break
                    self._ina_cycle()

    def _acs_block(self) -> None:
        idx = self._produced + np.arange(BLOCK, dtype=np.int64)
        t = self._start_ns + idx * 1_000_000_000 // self.rate
        noise = (self._rng.random(BLOCK) + self._rng.random(BLOCK) - 1.0) * self._noise

        def fast_average(a: np.ndarray) -> np.ndarray:
            """16-sample moving average ending at each sample (NaN until filled)."""
            hist = np.concatenate([self._acs_tail, a])
            cs = np.concatenate([[0.0], np.cumsum(hist)])
            m = (cs[FAST_WINDOW:] - cs[:-FAST_WINDOW]) / FAST_WINDOW  # ends at hist[15:]
            out = np.full(BLOCK, np.nan)
            first = max(0, FAST_WINDOW - 1 - len(self._acs_tail))
            out[first:] = m[first + len(self._acs_tail) - (FAST_WINDOW - 1):]
            return out

        amps = self._amps_at(t) + noise
        avg = fast_average(amps)
        # Overcurrent cut-off
        if self.dut_on:
            over = np.flatnonzero(avg >= self.dut_limit_mA * 1e-3)
            if len(over):
                k = int(over[0])
                self.dut_fault_mA = int(round(avg[k] * 1e3))
                self._dut_on_at_ns = None
                self._event(t[k], EventKind.FAULT, 1, 0, self.dut_fault_mA)
                self._set_dut(False, int(t[k]) + 1)
                amps = self._amps_at(t) + noise
                avg = fast_average(amps)
        # Device trigger on the current (16-sample average, like the firmware)
        if self.trig["source"] == "CURRENT":
            ok = np.isfinite(avg)
            if ok.any():
                k0 = int(np.argmax(ok))
                self._trig_fires(self.trig_det.feed(idx[k0:], avg[k0:]), avg[k0:])
        elif self.trig["source"] == "MARKER" and self.trig["cond"] == "LONGER":
            self._trig_fires(self.trig_det.poll(int(t[-1])), None)
        # Fast up-ranging
        if self.range_auto and self.ina_present:
            j0 = 0
            while self.range < HIGH:
                thr = self.ranger.cfg.fast_up_A[0 if self.range == LOW else 1]
                hits = np.flatnonzero(avg[j0:] >= thr)
                if not len(hits):
                    break
                k = j0 + int(hits[0])
                self._switch(fast_target(self.ranger.cfg, self.range, avg[k]), int(t[k]), auto=True)
                j0 = k + 1
        self._ltc(t, amps - noise)
        e = self.errors
        volts = (e.acs_zero_V + e.acs_sens_V_per_A * amps) * (2 / 3)
        raw = np.clip(volts * 4095 / 3.3 + 0.5, 0, 4095).astype(np.uint16)
        self._emit(PacketType.ACS_BLOCK,
                   encode_acs_block(int(t[0]), 1_000_000_000 // self.rate, raw, SUPPLY_RAW_5V))
        self._acs_tail = amps[-(FAST_WINDOW - 1):]
        self._produced += BLOCK

    def _ina_cycle(self) -> None:
        k = self._ina_cycles
        cyc = self.ina_cycle_ns()
        ready = self._start_ns + (k + 1) * cyc
        start = ready - cyc
        win = self.ina_window_ns()
        offs = np.linspace(-win / 2, win / 2, 8).astype(np.int64)
        switched = self._range_switch_ns + RANGE_SETTLE_NS > start
        rng = self.range
        recs = []
        for ch in (1, 2, 3):
            mid = start + self.ina_center_ns(ch)
            amps = self._amps_at(mid + offs).mean()
            shunt, bus = self.ina_model.read(np.array([amps]), rng, self._rng)
            s, b = int(shunt[0, ch - 1]), int(bus[0, ch - 1])
            over = s >= 4095 or s <= -4096
            flags = InaFlag.SIMULATED | (InaFlag.BUS_VALID if self.ina_bus else 0)
            flags |= InaFlag.OVERFLOW if over else 0
            flags |= InaFlag.RANGE_SWITCH if switched else 0
            flags |= InaFlag.VALID if not (over or switched) else 0
            self._ina_pending.append([mid, ch, rng, flags, k & 0xFF, s, b if self.ina_bus else 0])
            recs.append((ch, rng, flags, s))
        self._ina_cycles += 1
        if self.range_auto:  # the precise path, as in ranging::on_ina_cycle
            if self._range_switch_ns != self._seen_switch:
                self.ranger.note_switch(self._range_switch_ns)
                self._seen_switch = self._range_switch_ns
            nxt = self.ranger.on_cycle(rng, join_cycle(recs), ready)
            if nxt != rng:
                self._switch(nxt, ready, auto=True)
                self._seen_switch = ready
                self.ranger.note_switch(ready)

    def _ina_flush(self, force: bool = False) -> None:
        with self._lock:
            keep = 0 if force else INA_KEEP_RECORDS
            n = len(self._ina_pending) - keep
            if n <= 0:
                return
            if not force and n < INA_BLOCK_CYCLES * 3 \
                    and time.monotonic() - self._ina_last_flush < INA_BLOCK_MAX_AGE_S:
                return
            out, self._ina_pending = self._ina_pending[:n], self._ina_pending[n:]
            self._ina_last_flush = time.monotonic()
        a = np.array(out, dtype=np.int64)
        for i in range(0, len(a), INA_BLOCK_CYCLES * 3):
            c = a[i:i + INA_BLOCK_CYCLES * 3]
            self._emit(PacketType.INA_BLOCK,
                       encode_ina_block(c[:, 0], c[:, 1], c[:, 2], c[:, 3], c[:, 4], c[:, 5], c[:, 6]))

    def _start_stream(self) -> None:
        if self.streaming:
            return
        self._sent = self._dropped = 0
        self._emit(PacketType.HELLO, encode_hello(self.descriptor()), must_send=True)
        self._produced = 0
        self._ina_cycles = 0
        self._ina_pending.clear()
        self._ina_last_flush = time.monotonic()
        self._acs_tail = np.zeros(0)
        self.ranger.reset()
        self._seen_switch = self._range_switch_ns
        self._start_ns = self.now_ns()
        self.ltc_net = self.ltc_discharge = 0
        self._ltc_charge_C = 0.0
        self._act_cycle = self._act_idx = 0
        self.marker_level = [0, 0, 0, 0]
        self.marker_edges = [0, 0, 0, 0]
        self.trig_det.count = 0
        self._trig_configure()          # samples vs ns depend on the rate
        self.streaming = True
        self._event(self.now_ns(), EventKind.STREAM, 1)
        for i in range(4):   # level of each enabled marker input
            if self.marker_mask & (1 << i):
                self._event(self.now_ns(), EventKind.MARKER, i, 0, 0)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ezpp-sim", daemon=True)
        self._thread.start()

    def _stop_stream(self) -> None:
        if not self.streaming:
            return
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self._event(self.now_ns(), EventKind.STREAM, 0)
        self.streaming = False

    def _run(self) -> None:
        last_status = time.monotonic()
        while not self._stop.is_set():
            self._advance_to(self.now_ns())
            self._ina_flush()
            if time.monotonic() - last_status >= 1.0:
                last_status = time.monotonic()
                t = self.now_ns()
                self._emit(PacketType.TIME_SYNC, t.to_bytes(8, "little", signed=True))
                self._emit(PacketType.STATUS, encode_status(Status(
                    t, self._sent, self._dropped, 0, 0, 25.0, self.rate)))
            self._stop.wait(0.005)
