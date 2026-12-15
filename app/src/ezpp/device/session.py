"""DeviceSession: one connected device.

Sends commands on the command channel and runs a reader thread that decodes
the data channel into the live buffer. The UI polls this object; it never
blocks on I/O.
"""

from __future__ import annotations

import bisect
import collections
import json
import os
import threading
import time
from dataclasses import dataclass

import numpy as np

from ezpp import PROTO_VERSION
from ezpp.core.acs import AcsConversion
from ezpp.core.autorange import AutoRangeConfig
from ezpp.core.calibration import Calibration, Probe
from ezpp.core.fusion import FusionEngine
from ezpp.core.ina import InaConversion
from ezpp.core.livebuffer import LiveBuffer
from ezpp.core.uartlog import DEFAULT_PRESET, RuleSet, UartEntry, clean, split_level
from ezpp.record.capture import CaptureConfig, CaptureController
from ezpp.record.writer import Recorder, RecordingInfo
from ezpp.protocol import (
    RANGE_NAMES, AcsBlock, ErrorMsg, Event, EventKind, FaultCode, Hello, InaBlock, PacketType,
    Status, StreamDecoder, UartFlag, UartLine, parse,
)

from .transport import Transport

LIVE_SECONDS = 30.0
MAX_LIVE_SAMPLES = 8_000_000
INA_LIVE_POINTS = 200_000  # ~7 min at the default 458 cycles/s
HISTORY = 20_000           # range switches, marks and invalid cycles kept for the lane
UART_HISTORY = 50_000      # DUT log lines kept
EVENT_HISTORY = 20_000     # entries of the Events list
MARKERS = 4


class History:
    """A bounded, thread-safe list that the reader thread appends to and the
    UI reads from. `total` counts every item ever added, so a reader can ask
    for what is new since its last look even after old items fell off."""

    def __init__(self, maxlen: int) -> None:
        self._d: collections.deque = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self.total = 0
        self.generation = 0   # +1 on every clear()

    def append(self, item) -> None:
        with self._lock:
            self._d.append(item)
            self.total += 1

    def clear(self) -> None:
        with self._lock:
            self._d.clear()
            self.total = 0
            self.generation += 1

    def snapshot(self) -> list:
        with self._lock:
            return list(self._d)

    def since(self, seen: int) -> tuple[list, int]:
        """Items added after the first `seen` ones, and the new total."""
        with self._lock:
            n = min(self.total - seen, len(self._d))
            items = list(self._d)[len(self._d) - n:] if n > 0 else []
            return items, self.total

    def __len__(self) -> int:
        return len(self._d)


@dataclass
class EventEntry:
    """One row of the Events list."""
    t: float      # seconds since stream start
    kind: str     # Range, Power, Fault, Marker, LTC4150, Rule, Stream, Device
    text: str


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
        self.fused_buffer = LiveBuffer(1_000_000)    # both paths fused (core/fusion.py)
        self.fusion: FusionEngine | None = None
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
        # Milestone 5: the DUT's serial log and UART rules, markers, LTC4150
        self.rules = RuleSet.preset(DEFAULT_PRESET)
        self.uart = History(UART_HISTORY)          # UartEntry
        self.events = History(EVENT_HISTORY)       # EventEntry
        self.rule_hits: collections.deque[tuple[float, str, str]] = collections.deque(maxlen=HISTORY)
        self.uart_on: bool | None = None
        self.uart_baud: int | None = None
        self.marker_mask = 0
        self.marker_names = [f"M{i}" for i in range(MARKERS)]
        self.marker_history: list[collections.deque[tuple[float, int]]] = [
            collections.deque(maxlen=HISTORY) for _ in range(MARKERS)]
        self.marker_lost = 0
        self._marker_count = [0] * MARKERS
        self.ltc_ticks: collections.deque[tuple[float, int]] = collections.deque(maxlen=HISTORY)
        self.ltc_net = 0
        # Charge since stream start, in coulombs, for the cross-check
        self.acs_charge_C = 0.0
        self.ina_charge_C = 0.0
        self.ina_charge_t: float | None = None   # time the INA3221 integral reaches
        self._ina_last_A = 0.0
        # ACS724 running total after each block, to compare over the INA's span
        self._acs_cum: collections.deque[tuple[float, float]] = collections.deque(maxlen=4096)
        # Milestone 6: the device's calibration, and a probe for the wizard
        self.calibration = Calibration(source="none")
        self._probe: Probe | None = None
        # Milestone 7: the recording being written, if any
        self.recorder: Recorder | None = None
        # Milestone 8: device triggers and the capture running, if any
        self.trigger_conf: dict | None = None
        self.triggers: collections.deque[tuple[float, int, int]] = collections.deque(maxlen=HISTORY)
        self.capture: CaptureController | None = None
        self._rec_lock = threading.Lock()
        self.last_recording: RecordingInfo | None = None
        self._rec_lost0 = 0
        self._last_acs_ns = 0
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
        self.load_calibration()
        self._log(f"Connected: {self.idn}")
        self._log(f"Calibration: {self.calibration_summary()}")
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
        if self.recorder:
            self.stop_recording()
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
        conf = ask("TRIG:CONF?")
        self.trigger_conf = json.loads(conf) if conf else None
        uart = ask("UART?")
        if uart:
            on, baud = uart.split(",")[:2]
            self.uart_on, self.uart_baud = on == "1", int(baud)
        mask = ask("MARK:EN?")
        self.marker_mask = int(mask) if mask and mask.isdigit() else 0

    def start_stream(self) -> None:
        if self.fusion:
            self.fusion.reset()
        self.triggers.clear()
        for b in (self.buffer, self.fused_buffer, self.ina_buffer, self.vdut_buffer):
            b.clear()
        self.decoder.reset_sequence()
        self._t_origin_ns = None
        self.acs_blocks = self.samples = self.ina_cycles = self.ina_invalid = 0
        self.range_history.clear()
        self.invalid_marks.clear()
        self.marks.clear()
        self.uart.clear()
        self.events.clear()
        self.rule_hits.clear()
        self.rules.reset_counts()
        for h in self.marker_history:
            h.clear()
        self._marker_count = [0] * MARKERS
        self.marker_lost = 0
        self.ltc_ticks.clear()
        self.ltc_net = 0
        self.acs_charge_C = self.ina_charge_C = 0.0
        self.ina_charge_t = None
        self._acs_cum.clear()
        self._ina_last_A = 0.0
        if self.range in RANGE_NAMES:  # the range in force when the stream starts
            self.range_history.append((float("-inf"), RANGE_NAMES.index(self.range)))
        self.command("STREAM START")
        self.streaming = True

    def stop_stream(self) -> None:
        self.command("STREAM STOP")
        self.streaming = False
        if self.recorder:
            time.sleep(0.1)       # let the last packets in
            self.stop_recording()

    # -------------------------------------------------------------- recording
    def start_recording(self, path: str, dut_name: str = "", notes: str = "",
                        settings: dict | None = None,
                        capture: CaptureConfig | None = None) -> Recorder:
        """Record to `path` (.h5) from now on, in a capture mode (default:
        continuous); starts the stream if needed. Stopping the stream, or a
        stop condition, ends the recording."""
        if self.recorder:
            raise RuntimeError("already recording")
        cfg = capture or CaptureConfig()
        info = {"idn": self.idn, "range_auto": self.range_auto, "range": self.range,
                "uart_baud": self.uart_baud, "uart_on": self.uart_on,
                "marker_mask": self.marker_mask, "marker_names": self.marker_names,
                "rules": json.loads(self.rules.to_json()), "dut_limit_mA": self.dut_limit_mA,
                "capture": cfg.to_dict(), **(settings or {})}
        rec = Recorder(path, self.descriptor, self.calibration.to_dict(), info, dut_name, notes,
                       acs_offset_A=self.conv.offset_A,
                       raw="windows" if cfg.gated else "all",
                       fine_overview=cfg.mode != "rundown", decide_delay_s=cfg.decide_delay_s)
        if cfg.device_trigger:
            for line in cfg.trigger_commands():
                self.command(line)
            self.trigger_conf = json.loads(self.command("TRIG:CONF?"))
        rec.start()
        self._rec_lost0 = self.decoder.stats.lost_packets
        q0 = self._charge_now()
        self.capture = CaptureController(cfg, rec, os.path.dirname(os.path.abspath(path)),
                                         charge_C=lambda: self._charge_now() - q0)
        self.recorder = rec
        if not self.streaming:
            self.start_stream()
        self._log(f"Recording to {path} ({cfg.mode})")
        return rec

    def _charge_now(self) -> float:
        return self.ina_charge_C if self.ina_present else self.acs_charge_C

    def _capture_tick(self) -> None:
        """Reader thread: a stop condition ends the recording."""
        cap = self.capture
        if cap is not None and cap.finished and self.recorder is not None:
            self._log(f"Capture stopped: {cap.state.stopped}")
            self.stop_recording()

    def stop_recording(self) -> RecordingInfo | None:
        """Finish the file; `recorder` stays set until it is closed, so a
        viewer opened after this returns finds it complete."""
        with self._rec_lock:
            rec, cap = self.recorder, self.capture
            self.capture = None
            if rec is None:
                return None
            info = self._finish_recording(rec, cap)
            self.recorder = None
        return info

    def _finish_recording(self, rec: Recorder, cap) -> RecordingInfo:
        if cap is not None and cap.cfg.device_trigger:
            try:
                self.command("TRIG:DISARM")
            except (CommandError, TimeoutError):
                pass
        st = self.decoder.stats
        why = (cap.state.stopped if cap is not None else "") or "stopped"
        info = rec.stop({"packets_lost": st.lost_packets - self._rec_lost0,
                         "ina_invalid": self.ina_invalid, "stop_reason": why})
        self.last_recording = info
        if rec.error:
            self._log(f"Recording stopped by an error: {rec.error}")
        else:
            caps = f", {info.captures} captures" if cap is not None and cap.cfg.gated else ""
            self._log(f"Recording saved: {info.path} ({info.seconds:.1f} s{caps}, "
                      f"{info.bytes / 1e6:.1f} MB)")
        return info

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

    # ------------------------------------------------------------ calibration
    def load_calibration(self) -> Calibration:
        """Read the device's calibration (CAL:GET?) and apply it."""
        try:
            cal = Calibration.from_device(json.loads(self.command("CAL:GET?")))
        except CommandError:          # firmware before 0.5.0
            cal = Calibration(source="none")
        self.calibration = cal
        cal.apply(self.ina, self.conv)
        self.conv.offset_A = 0.0      # a Zero made against the old transfer no longer fits
        return cal

    def save_calibration(self, cal: Calibration) -> Calibration:
        """Write a calibration to the device's EEPROM. Not while streaming."""
        problems = cal.problems()
        if problems:
            raise ValueError("; ".join(problems))
        if not cal.date:
            cal.date = int(time.time())
        for line in cal.commands():
            self.command(line)
        self.command("CAL:SAVE")
        saved = self.load_calibration()
        self._log(f"Calibration saved to the device: {self.calibration_summary()}")
        return saved

    def restore_default_calibration(self) -> Calibration:
        self.command("CAL:DEFAULTS")
        self.command("CAL:SAVE")
        self._log("Calibration reset to the nominal values")
        return self.load_calibration()

    def calibration_summary(self) -> str:
        c = self.calibration
        if c.source == "none":
            return "not supported by this firmware (nominal values)"
        if c.source == "default":
            extra = f"; the EEPROM held {c.eeprom}" if c.eeprom not in ("", "ok", "blank") else ""
            return f"none saved, using nominal values{extra}"
        when = time.strftime("%Y-%m-%d", time.localtime(c.date)) if c.date else "undated"
        note = f" · {c.note}" if c.note else ""
        return f"{c.source} · {when}{note}"

    def start_probe(self) -> Probe:
        """Collect raw statistics for the calibration wizard until stop_probe()."""
        self._probe = Probe(self.ina, self.conv)
        return self._probe

    def stop_probe(self):
        p, self._probe = self._probe, None
        return p.result() if p else None

    def set_uart(self, on: bool | None = None, baud: int | None = None) -> None:
        """DUT serial-log capture on or off, and its baud rate."""
        if baud is not None:
            self.command(f"UART:BAUD {baud}")
            self.uart_baud = baud
        if on is not None:
            self.command(f"UART {'ON' if on else 'OFF'}")
            self.uart_on = on

    def set_markers(self, mask: int) -> None:
        """Marker inputs to use: bit i = Mi."""
        self.command(f"MARK:EN {mask}")
        for i in range(MARKERS):  # a switched-off input stops its trace
            if self.marker_mask & (1 << i) and not mask & (1 << i):
                self.marker_history[i].clear()
        self.marker_mask = mask

    def set_rules(self, rules: RuleSet) -> None:
        """New UART rules; they apply to lines from now on."""
        self.rules = rules

    @property
    def ltc_C_per_tick(self) -> float | None:
        s = self._sensor("ltc4150")
        return float(s["C_per_tick"]) if s and "C_per_tick" in s else None

    @property
    def ltc_charge_C(self) -> float | None:
        per = self.ltc_C_per_tick
        return None if per is None else self.ltc_net * per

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
        if self.recorder:
            self.recorder.set_acs_offset(self._last_acs_ns, self.conv.offset_A)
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
            probe = self._probe
            if probe is not None:
                probe.feed_acs(obj.samples, obj.supply_raw, t0)
            self.buffer.append_block(t0, obj.dt_ns * 1e-9, amps)
            if self.fusion is None:            # no INA3221: the ACS724 is the trace
                self.fused_buffer.append_block(t0, obj.dt_ns * 1e-9, amps)
            else:
                self.fusion.feed_acs(t0, obj.dt_ns * 1e-9, amps)
                self._take_fused()
            if self.streaming:
                self.acs_charge_C += float(np.nansum(amps)) * obj.dt_ns * 1e-9
                self._acs_cum.append((t0 + len(amps) * obj.dt_ns * 1e-9, self.acs_charge_C))
            if obj.supply_raw is not None:
                self.supply_V = self.conv.supply_volts(obj.supply_raw)
            self.acs_blocks += 1
            self.samples += len(amps)
            self._last_acs_ns = obj.t0_ns + len(amps) * obj.dt_ns
            rec = self.recorder
            if rec is not None:
                rec.add_acs(obj, amps)
                if self.capture is not None:
                    self.capture.on_time(self._last_acs_ns)
                    self._capture_tick()
        elif isinstance(obj, InaBlock):
            probe = self._probe
            if probe is not None:
                probe.feed_ina(obj.records)
            j = self.ina.join(obj.times_ns(), obj.records)
            rec = self.recorder
            if rec is not None:
                rec.add_ina(obj, j)
                if self.capture is not None and len(j):
                    self.capture.on_vdut(j.t_ns, j.vdut)
            if len(j):
                t = self._seconds(j.t_ns)
                gap = 2.5 * self.ina.cycle_s
                self.ina_buffer.append_points(t, j.amps, gap)
                if self.fusion is not None:
                    self.fusion.feed_ina(t, j.amps)
                    self._take_fused()
                self._integrate_ina(j.amps, t)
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
            self._event(obj)
            if self.recorder is not None:
                self.recorder.add_event(obj)
        elif isinstance(obj, UartLine):
            self._uart_line(obj)
            if self.recorder is not None:
                self.recorder.add_uart(obj)
        elif isinstance(obj, ErrorMsg):
            self._log(f"Device error {obj.code}: {obj.message}")
            self._event_entry(None, "Device", f"Error {obj.code}: {obj.message}")
        elif ptype == PacketType.TIME_SYNC:
            pass

    def _event(self, obj: Event) -> None:
        t = float(self._seconds(obj.t_ns))
        if obj.kind == EventKind.STREAM:
            self._log("Stream started" if obj.a else "Stream stopped")
            self._event_entry(t, "Stream", "started" if obj.a else "stopped")
        elif obj.kind == EventKind.RANGE and obj.a < len(RANGE_NAMES):
            self.range = RANGE_NAMES[obj.a]
            self.range_history.append((t, obj.a))
            old = RANGE_NAMES[obj.b] if obj.b < len(RANGE_NAMES) else "?"
            how = "auto" if obj.value else "manual"
            self._event_entry(t, "Range", f"{old} → {self.range} ({how})")
            if not obj.value:  # auto switches are many; they show in the lane
                self._log(f"Range {old} → {self.range}")
        elif obj.kind == EventKind.DUT_POWER:
            self.dut_on = bool(obj.a)
            if self.capture is not None:
                self.capture.on_dut_power(bool(obj.a), obj.t_ns)
            self.marks.append(Mark(t, obj.kind, obj.a, obj.value))
            self._log(f"DUT power {'on' if obj.a else 'off'}")
            self._event_entry(t, "Power", "DUT on" if obj.a else "DUT off")
        elif obj.kind == EventKind.FAULT:
            self.marks.append(Mark(t, obj.kind, obj.a, obj.value))
            if obj.a == FaultCode.OVERCURRENT:
                self.dut_fault_mA = obj.value
                self._log(f"OVERCURRENT: {obj.value} mA, past the {self.dut_limit_mA} mA "
                          "limit. DUT switched off; switch it on again when ready.")
                self._event_entry(t, "Fault", f"overcurrent {obj.value} mA: DUT switched off")
            else:
                self._log(f"Fault {obj.a}: {obj.value}")
                self._event_entry(t, "Fault", f"code {obj.a}, {obj.value}")
        elif obj.kind == EventKind.MARKER and obj.a < MARKERS:
            i, count = obj.a, obj.value
            jump = count - self._marker_count[i]
            if jump > 1:
                self.marker_lost += jump - 1
            self._marker_count[i] = count
            self.marker_mask |= 1 << i
            hist = self.marker_history[i]
            if not hist or hist[-1][1] != obj.b or jump > 1:
                hist.append((t, int(obj.b)))
            if jump >= 1:
                name = self.marker_names[i]
                label = f"M{i}" if name == f"M{i}" else f"M{i} {name}"
                self._event_entry(t, "Marker", f"{label} {'↑' if obj.b else '↓'}")
        elif obj.kind == EventKind.LTC_TICK:
            self.ltc_net = obj.value
            self.ltc_ticks.append((t, obj.value))
            per = self.ltc_C_per_tick or 0.0
            what = "discharge" if obj.a else "charge"
            sim = " (simulated)" if obj.b else ""
            self._event_entry(t, "LTC4150", f"tick {obj.value} ({what}){sim}: "
                                            f"{obj.value * per / 3.6:.4f} mAh")
        elif obj.kind == EventKind.TRIGGER:
            src = ("?", "current", "marker", "external input", "forced")[obj.a] if obj.a < 5 else "?"
            self.triggers.append((t, int(obj.a), int(obj.value)))
            conf = self.trigger_conf or {}
            if obj.a == 1 and conf.get("cond") in ("LONGER", "SHORTER"):
                detail = f"pulse {obj.value / 1e3:.3f} ms"
            elif obj.a == 1:
                detail = f"{obj.value / 1e3:.2f} mA"
            elif conf.get("cond") in ("LONGER", "SHORTER"):
                detail = f"pulse {obj.value / 1e3:.3f} ms"
            else:
                detail = ""
            self._event_entry(t, "Trigger", f"#{obj.b} {src} {detail}".rstrip())
            if self.capture is not None:
                self.capture.on_device_trigger(obj.t_ns)
        else:
            self._log(f"Event {obj.kind} a={obj.a} b={obj.b} value={obj.value}")

    def _take_fused(self) -> None:
        for t0, dt, f in self.fusion.take():
            self.fused_buffer.append_block(t0, dt, f)

    def _event_entry(self, t: float | None, kind: str, text: str) -> None:
        if t is None:
            t = self.buffer.latest(0)[0][-1] if len(self.buffer) else 0.0
        self.events.append(EventEntry(float(t), kind, text))

    def _uart_line(self, obj: UartLine) -> None:
        t = float(self._seconds(obj.t_ns))
        text = clean(obj.text)
        level, message = split_level(text)
        hits = self.rules.match(text)
        if obj.flags & UartFlag.PARTIAL:
            text += " …"
            message += " …"
        self.uart.append(UartEntry(t, obj.t_ns, level, text, obj.flags, hits, message))
        for h in hits:
            if self.capture is not None:
                self.capture.on_rule(h.rule, obj.t_ns)
            self.rule_hits.append((t, h.rule, h.detail))
            self._event_entry(t, "Rule", f"{h.rule}: {h.detail}")

    def acs_charge_over_ina_span(self) -> float:
        """The ACS724's charge up to where the INA3221's has got to. INA data
        arrives in blocks, up to ~50 ms after the ACS724's, so comparing the
        two running totals directly would favour the ACS724."""
        t = self.ina_charge_t
        pts = list(self._acs_cum)
        if t is None or not pts or t >= pts[-1][0]:
            return self.acs_charge_C
        k = bisect.bisect_left(pts, t, key=lambda p: p[0])
        if k == 0:
            return pts[0][1] * max(t, 0.0) / pts[0][0] if pts[0][0] > 0 else pts[0][1]
        (ta, ca), (tb, cb) = pts[k - 1], pts[k]
        return ca + (cb - ca) * (t - ta) / (tb - ta) if tb > ta else cb

    def _integrate_ina(self, amps: np.ndarray, t: np.ndarray) -> None:
        """INA3221 charge; a cycle that could not be used counts at the
        previous reading."""
        if not self.streaming or not len(amps):
            return
        self.ina_charge_t = float(t[-1]) + 0.5 * self.ina.cycle_s
        a = np.asarray(amps, dtype=np.float64).copy()
        bad = ~np.isfinite(a)
        if bad.any():
            # forward-fill from the last good value
            idx = np.where(~bad, np.arange(len(a)), -1)
            np.maximum.accumulate(idx, out=idx)
            a = np.where(idx >= 0, a[np.maximum(idx, 0)], self._ina_last_A)
        self._ina_last_A = float(a[-1])
        self.ina_charge_C += float(a.sum()) * self.ina.cycle_s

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
                self.fused_buffer = LiveBuffer(cap)
        self.calibration.apply(self.ina, self.conv)
        self.fusion = FusionEngine(self.ina.window_s / 2, self.ina.cycle_s) if self.ina.present \
            else None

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
