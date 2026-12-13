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
from ezpp.core.autorange import AutoRangeConfig
from ezpp.core.ina import InaConversion
from ezpp.core.livebuffer import LiveBuffer
from ezpp.protocol import (
    RANGE_NAMES, AcsBlock, ErrorMsg, Event, EventKind, FaultCode, Hello, InaBlock, PacketType,
    Status, StreamDecoder, parse,
)

from .transport import Transport

LIVE_SECONDS = 30.0
MAX_LIVE_SAMPLES = 8_000_000
INA_LIVE_POINTS = 200_000  # ~7 min at the default 458 cycles/s
HISTORY = 20_000           # range switches, marks and invalid cycles kept for the lane


@dataclass
class Mark:
    """Something to show on the timeline: DUT power changes and faults."""
    t: float      # seconds since stream start
    kind: int     # EventKind
    a: int
    value: int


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
        self.buffer = LiveBuffer(1_000_000)          # ACS724, amps
        self.ina = InaConversion()
        self.ina_buffer = LiveBuffer(INA_LIVE_POINTS)  # joined INA3221 current, amps
        self.vdut_buffer = LiveBuffer(INA_LIVE_POINTS)  # DUT voltage, volts
        self.range: str | None = None
        self.range_auto = False
        self.autorange = AutoRangeConfig()
        self.ina_cycles = 0
        self.ina_invalid = 0
        # Timeline, in seconds since stream start
        self.range_history: collections.deque[tuple[float, int]] = collections.deque(maxlen=HISTORY)
        self.invalid_marks: collections.deque[float] = collections.deque(maxlen=HISTORY)
        self.marks: collections.deque[Mark] = collections.deque(maxlen=HISTORY)
        # DUT power switch
        self.dut_on: bool | None = None
        self.dut_fault_mA: int | None = None
        self.dut_limit_mA: int | None = None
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
        self._query_state()
        self._log(f"Connected: {self.idn}")
        if self.ina_present:
            self._log(f"INA3221 found · range {self.range}")
        elif self._ina_sensor() is not None:
            self._log("No INA3221 answered: only the ACS724 path is available")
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

    def _query_state(self) -> None:
        """Range and DUT power state; each part is skipped on older firmware."""
        def ask(cmd: str) -> str | None:
            try:
                return self.command(cmd)
            except CommandError:
                return None
        self.range = ask("RANGE?")
        self.range_auto = ask("RANGE:AUTO?") == "1"
        pwr = ask("DUT:PWR?")
        self.dut_on = None if pwr is None else pwr == "1"
        fault = ask("DUT:FAULT?")
        self.dut_fault_mA = int(fault.split(",")[1]) if fault and fault.startswith("1,") else None
        limit = ask("DUT:LIMIT?")
        self.dut_limit_mA = int(limit) if limit and limit.isdigit() else None

    def start_stream(self) -> None:
        for b in (self.buffer, self.ina_buffer, self.vdut_buffer):
            b.clear()
        self.decoder.reset_sequence()
        self._t_origin_ns = None
        self.acs_blocks = self.samples = self.ina_cycles = self.ina_invalid = 0
        self.range_history.clear()
        self.invalid_marks.clear()
        self.marks.clear()
        if self.range in RANGE_NAMES:  # the range in force when the stream starts
            self.range_history.append((float("-inf"), RANGE_NAMES.index(self.range)))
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
        self._apply_descriptor(json.loads(self.command("SYS:DESC?")))

    def set_range(self, name: str) -> None:
        """LOW, MID, HIGH (manual) or AUTO."""
        name = name.upper()
        self.command(f"RANGE {name}")
        if name == "AUTO":
            self.range_auto = True
        else:
            self.range_auto = False
            self.range = name

    def set_dut_power(self, on: bool) -> None:
        self.command(f"DUT:PWR {'ON' if on else 'OFF'}")
        self.dut_on = on
        if on:
            self.dut_fault_mA = None

    def power_cycle(self, off_ms: int = 1000) -> None:
        self.command(f"DUT:PWR CYCLE {off_ms}")
        self.dut_on = False

    def set_dut_limit(self, milliamps: int) -> None:
        self.command(f"DUT:LIMIT {milliamps}")
        self.dut_limit_mA = milliamps

    @property
    def ina_present(self) -> bool:
        return self.ina.present

    def zero(self, seconds: float = 1.0) -> float:
        """Remove the ACS724's zero offset. Returns the new offset in amps.

        With the INA3221 streaming, the ACS724 is lined up with the INA's mean
        over the last `seconds`, so the DUT can stay on. Otherwise the DUT
        must be off: the ACS724's mean is taken as 0 A.
        """
        t_acs, v_acs = self.buffer.latest(seconds + 0.5)
        t_ina, v_ina = self.ina_buffer.latest(seconds)
        ok_acs, ok_ina = np.isfinite(v_acs), np.isfinite(v_ina)
        if not ok_acs.any():
            raise RuntimeError("no data to zero on; start the stream first")
        use_ina = ok_ina.sum() >= 10
        if use_ina:
            # Compare over exactly the span both paths cover: INA data arrives
            # in blocks, so its newest sample lags the ACS724's.
            lo = max(t_ina[ok_ina][0], t_acs[ok_acs][0])
            hi = min(t_ina[ok_ina][-1], t_acs[ok_acs][-1])
            in_acs = ok_acs & (t_acs >= lo) & (t_acs <= hi)
            in_ina = ok_ina & (t_ina >= lo) & (t_ina <= hi)
            use_ina = hi - lo >= 0.5 * seconds and in_ina.sum() >= 10
        if use_ina:
            acs_mean = float(np.mean(v_acs[in_acs]))
            target = float(np.mean(v_ina[in_ina]))
        else:
            t_end = t_acs[ok_acs][-1]
            acs_mean = float(np.mean(v_acs[ok_acs & (t_acs >= t_end - seconds)]))
            target = 0.0
        self.conv.offset_A += acs_mean - target
        how = "against the INA3221" if use_ina else "assuming 0 A (DUT off)"
        self._log(f"Zeroed {how}: ACS724 offset {self.conv.offset_A * 1e3:+.2f} mA")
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

    def _seconds(self, t_ns):
        """Device time → seconds since the first data of this stream."""
        if self._t_origin_ns is None:
            self._t_origin_ns = int(np.min(t_ns))
        return (np.asarray(t_ns, dtype=np.int64) - self._t_origin_ns) * 1e-9

    def _handle(self, ptype: int, obj) -> None:
        if isinstance(obj, AcsBlock):
            amps = self.conv.to_amps(obj.samples, obj.supply_raw)
            t0 = float(self._seconds(obj.t0_ns))
            self.buffer.append_block(t0, obj.dt_ns * 1e-9, amps)
            if obj.supply_raw is not None:
                self.supply_V = self.conv.supply_volts(obj.supply_raw)
            self.acs_blocks += 1
            self.samples += len(amps)
        elif isinstance(obj, InaBlock):
            j = self.ina.join(obj.times_ns(), obj.records)
            if len(j):
                t = self._seconds(j.t_ns)
                gap = 2.5 * self.ina.cycle_s
                self.ina_buffer.append_points(t, j.amps, gap)
                bad = ~np.isfinite(j.amps)
                if bad.any():
                    self.ina_invalid += int(bad.sum())
                    self.invalid_marks.extend(t[bad].tolist())
                if np.isfinite(j.vdut).any():
                    self.vdut_buffer.append_points(t, j.vdut, gap)
                self.ina_cycles += len(j)
        elif isinstance(obj, Status):
            self.status = obj
        elif isinstance(obj, Hello):
            self._apply_descriptor(obj.descriptor)
        elif isinstance(obj, Event):
            if obj.kind == EventKind.STREAM:
                self._log("Stream started" if obj.a else "Stream stopped")
            elif obj.kind == EventKind.RANGE and obj.a < len(RANGE_NAMES):
                self.range = RANGE_NAMES[obj.a]
                self.range_history.append((float(self._seconds(obj.t_ns)), obj.a))
                if not obj.value:  # auto switches are many; they show in the lane
                    old = RANGE_NAMES[obj.b] if obj.b < len(RANGE_NAMES) else "?"
                    self._log(f"Range {old} → {self.range}")
            elif obj.kind == EventKind.DUT_POWER:
                self.dut_on = bool(obj.a)
                self.marks.append(Mark(float(self._seconds(obj.t_ns)), obj.kind, obj.a, obj.value))
                self._log(f"DUT power {'on' if obj.a else 'off'}")
            elif obj.kind == EventKind.FAULT:
                self.marks.append(Mark(float(self._seconds(obj.t_ns)), obj.kind, obj.a, obj.value))
                if obj.a == FaultCode.OVERCURRENT:
                    self.dut_fault_mA = obj.value
                    self._log(f"OVERCURRENT: {obj.value} mA, past the {self.dut_limit_mA} mA "
                              "limit. DUT switched off; switch it on again when ready.")
                else:
                    self._log(f"Fault {obj.a}: {obj.value}")
            else:
                self._log(f"Event {obj.kind} a={obj.a} b={obj.b} value={obj.value}")
        elif isinstance(obj, ErrorMsg):
            self._log(f"Device error {obj.code}: {obj.message}")
        elif ptype == PacketType.TIME_SYNC:
            pass  # clock alignment arrives with recording (milestone 7)

    def _apply_descriptor(self, desc: dict) -> None:
        self.descriptor = desc
        self.autorange = AutoRangeConfig.from_descriptor(desc.get("autorange"))
        ina = self._ina_sensor()
        self.ina = InaConversion.from_descriptor(ina) if ina else InaConversion()
        sensor = self._acs_sensor()
        if sensor:
            offset = self.conv.offset_A
            self.conv = AcsConversion.from_descriptor(sensor)
            self.conv.offset_A = offset
            rate = int(sensor.get("rate_hz", 100_000))
            cap = int(min(MAX_LIVE_SAMPLES, max(100_000, rate * LIVE_SECONDS)))
            if cap != self.buffer.capacity:
                self.buffer = LiveBuffer(cap)

    def _sensor(self, sensor_id: str) -> dict | None:
        for s in self.descriptor.get("sensors", []):
            if s.get("id") == sensor_id:
                return s
        return None

    def _acs_sensor(self) -> dict | None:
        return self._sensor("acs724")

    def _ina_sensor(self) -> dict | None:
        return self._sensor("ina3221")

    def _log(self, text: str) -> None:
        self.log.append(LogEntry(time.time(), text))
