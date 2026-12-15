"""Bench test for a real EZPP: is the INA3221 wired right, and do the two paths agree?

Run it with the Teensy plugged in and a steady load (a resistor is ideal) in
the current path:

    ezpp-bench                 # finds the Teensy, asks before each step
    ezpp-bench --sim           # dry run against the built-in simulator
    ezpp-bench --auto          # no questions: one load, ACS724 zeroed against the INA3221

It checks, in order:

1. Identity: firmware and protocol versions, INA3221 present, I2C errors.
2. USB link: the on-device test signal (SIM ON) for a few seconds; no lost
   packets, sample and INA cycle rates as advertised.
3. Zero (DUT off): the ACS724 offset, and the INA3221 offset on every channel.
4. For every load you connect, in HIGH, MID and LOW:
   - sign: a negative current means IN+ and IN- are swapped;
   - shunt values: every channel that carries the current must read the same
     current (a 10x error means a 0.1 ohm resistor was left on CH2 or CH3);
   - bypass FETs: a shunt that should be bypassed must read (nearly) nothing;
   - ACS724 vs INA3221: the two means must agree within a tolerance.
5. Across ranges and loads: the three ranges agree, and a straight-line fit
   of ACS724 against INA3221 (the gain and offset that calibration will fix).

A Markdown report and a JSON file with every number are written at the end.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ezpp.core.ina import InaConversion
from ezpp.device.session import DeviceSession
from ezpp.protocol import INA_RECORD, RANGE_NAMES, InaBlock, InaFlag

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
# Which Teensy pin bypasses which channel's shunt (README, "range switching").
BYPASS_PIN = {2: "pin 5 (BYP_MID)", 3: "pin 4 (BYP_LO)"}
MIN_FW = (0, 2, 0)


@dataclass
class Check:
    name: str
    status: str
    detail: str


@dataclass
class ChannelStats:
    ch: int
    in_circuit: bool
    n: int
    valid_frac: float
    overflow_frac: float
    mean_A: float          # over valid records; NaN if none
    std_A: float


@dataclass
class RangeResult:
    range: str
    seconds: float
    cycles: int
    ina_mean_A: float      # joined trace
    ina_std_A: float
    ina_channel: int       # channel the joined trace mostly used
    acs_mean_A: float
    acs_std_A: float
    acs_n: int
    vdut_V: float
    channels: list[ChannelStats]
    checks: list[Check] = field(default_factory=list)


@dataclass
class Tolerances:
    acs_mA: float = 5.0        # ACS724 vs INA3221: |diff| <= acs_mA + acs_pct of reading
    acs_pct: float = 3.0
    shunt_pct: float = 3.0     # channel vs channel, on top of 3 LSB
    bypass_frac: float = 0.25  # a bypassed shunt may carry at most this share of the current
    range_pct: float = 5.0     # range vs range (a resistive load draws less in LOW)


def lsb_A(conv: InaConversion, ch: int) -> float:
    return conv.shunt_lsb_V / conv.channels[ch].shunt_ohm


def _fmt_mA(a: float) -> str:
    return "—" if not np.isfinite(a) else f"{a * 1e3:.3f} mA"


# ------------------------------------------------------------------ analysis
def per_cycle(conv: InaConversion, recs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per conversion cycle: current seen by each channel and whether it was valid.

    Returns (amps, valid), both shaped (cycles, 4); column 0 is unused.
    """
    n = len(recs)
    new = np.ones(n, dtype=bool)
    new[1:] = recs["cycle"][1:] != recs["cycle"][:-1]
    gid = np.cumsum(new) - 1
    g = int(gid[-1]) + 1 if n else 0
    amps = np.full((g, 4), np.nan)
    valid = np.zeros((g, 4), dtype=bool)
    ch = recs["ch"].astype(int)
    amps[gid, ch] = conv.channel_amps(recs)
    valid[gid, ch] = (recs["flags"] & InaFlag.VALID) != 0
    return amps, valid


def analyse_range(conv: InaConversion, rng: int, t_ns: np.ndarray, recs: np.ndarray,
                  acs_t: np.ndarray, acs_v: np.ndarray, to_seconds,
                  tol: Tolerances = Tolerances()) -> RangeResult:
    """Turn one capture in one range into numbers and checks.

    `to_seconds` maps device nanoseconds to the time base of `acs_t`.
    """
    name = RANGE_NAMES[rng]
    keep = (recs["range"] == rng) & ((recs["flags"] & InaFlag.RANGE_SWITCH) == 0)
    recs, t_ns = np.asarray(recs[keep], dtype=INA_RECORD), t_ns[keep]
    checks: list[Check] = []
    if len(recs) == 0:
        checks.append(Check(f"{name}: INA3221 data", FAIL, "no INA3221 records in this range"))
        nan = float("nan")
        return RangeResult(name, 0.0, 0, nan, nan, 0, nan, nan, 0, nan, [], checks)

    j = conv.join(t_ns, recs)
    ok = np.isfinite(j.amps)
    ina_mean = float(np.mean(j.amps[ok])) if ok.any() else float("nan")
    ina_std = float(np.std(j.amps[ok])) if ok.any() else float("nan")
    used = int(np.bincount(j.ch[ok]).argmax()) if ok.any() else 0
    t_s = to_seconds(j.t_ns)
    seconds = float(t_s[-1] - t_s[0]) if len(t_s) > 1 else 0.0
    vd = j.vdut[np.isfinite(j.vdut)]
    vdut = float(np.mean(vd)) if len(vd) else float("nan")

    amps, valid = per_cycle(conv, recs)
    chans: list[ChannelStats] = []
    for ch in sorted(conv.channels):
        mine = recs["ch"] == ch
        v = valid[:, ch]
        a = amps[v, ch]
        chans.append(ChannelStats(
            ch, rng in conv.channels[ch].ranges, int(mine.sum()),
            float(v.mean()) if len(v) else 0.0,
            float(((recs["flags"][mine] & InaFlag.OVERFLOW) != 0).mean()) if mine.any() else 0.0,
            float(np.mean(a)) if len(a) else float("nan"),
            float(np.std(a)) if len(a) else float("nan")))

    # Reference: the finest in-circuit channel that is valid most of the time.
    in_c = [c for c in chans if c.in_circuit and c.valid_frac >= 0.5]
    ref = max(in_c, key=lambda c: conv.channels[c.ch].shunt_ohm, default=None)

    if ref is None:
        checks.append(Check(f"{name}: INA3221 data", FAIL,
                            "no channel in circuit gave valid readings"))
    else:
        # Sign
        if ref.mean_A < -3 * lsb_A(conv, ref.ch):
            checks.append(Check(f"{name}: current direction", FAIL,
                                f"CH{ref.ch} reads {_fmt_mA(ref.mean_A)}: IN+ and IN- are swapped "
                                "(IN+ must be on the supply side)"))
        else:
            checks.append(Check(f"{name}: current direction", PASS,
                                f"CH{ref.ch} reads {_fmt_mA(ref.mean_A)}"))

        # Shunt values: every channel in circuit must read the same current,
        # cycle by cycle, as an anchor. The anchor is the coarsest channel with
        # enough current to be precise (normally CH1, whose 0.1 Ω is the stock
        # resistor), so a wrong value shows up on the channel that has it.
        anchor = next((c for c in sorted(in_c, key=lambda c: conv.channels[c.ch].shunt_ohm)
                       if abs(c.mean_A) >= 10 * lsb_A(conv, c.ch)), None)
        for c in chans:
            label = f"{name}: CH{c.ch} vs CH{anchor.ch if anchor else '?'}"
            if c.in_circuit:
                if anchor is None:
                    if c is ref:
                        checks.append(Check(f"{name}: shunt values", SKIP,
                                            f"{_fmt_mA(ref.mean_A)} is too little current to "
                                            "compare the channels"))
                    continue
                if c.ch == anchor.ch:
                    if c is ref and len(in_c) > 1:
                        nxt = min((x for x in in_c if x is not ref),
                                  key=lambda x: -conv.channels[x.ch].shunt_ohm)
                        checks.append(Check(f"{name}: shunt values", SKIP,
                                            f"{_fmt_mA(ref.mean_A)} is too little current to "
                                            f"check CH{ref.ch} against CH{nxt.ch} (needs ≳ "
                                            f"{10 * lsb_A(conv, nxt.ch) * 1e3:.1f} mA)"))
                    continue
                if conv.channels[c.ch].shunt_ohm < conv.channels[anchor.ch].shunt_ohm:
                    continue  # coarser than the anchor: too little current for it
                both = valid[:, c.ch] & valid[:, anchor.ch]
                if both.sum() < 20:
                    checks.append(Check(label, SKIP, "too few cycles where both are valid "
                                        f"(CH{c.ch} overflows {c.overflow_frac:.0%} of the time)"))
                    continue
                a_c = float(np.mean(amps[both, c.ch]))
                a_r = float(np.mean(amps[both, anchor.ch]))
                limit = 3 * lsb_A(conv, anchor.ch) + tol.shunt_pct / 100 * abs(a_r)
                ratio = a_c / a_r if a_r else float("nan")
                detail = f"{_fmt_mA(a_c)} vs {_fmt_mA(a_r)} (ratio {ratio:.3f})"
                if abs(a_c - a_r) <= limit:
                    checks.append(Check(label, PASS, detail))
                else:
                    want = conv.channels[c.ch].shunt_ohm
                    checks.append(Check(label, FAIL,
                                        f"{detail}: CH{c.ch}'s shunt behaves like "
                                        f"{ratio * want:.3g} Ω, not {want:g} Ω (if CH{anchor.ch}'s "
                                        f"{conv.channels[anchor.ch].shunt_ohm:g} Ω is right). "
                                        "Check the resistor fitted, or that it is not bypassed"))
            else:
                # Bypassed: the FET should carry (almost) all the current.
                ref_all = valid[:, ref.ch]
                if not np.any(valid[:, c.ch] & ref_all):
                    checks.append(Check(f"{name}: CH{c.ch} bypassed", SKIP, "no valid readings"))
                    continue
                sel = valid[:, c.ch] & ref_all
                a_c = float(np.mean(amps[sel, c.ch]))
                a_r = float(np.mean(amps[sel, ref.ch]))
                lsb = lsb_A(conv, c.ch)
                if abs(a_r) < 20 * lsb:
                    checks.append(Check(f"{name}: CH{c.ch} bypassed", SKIP,
                                        f"{_fmt_mA(a_r)} is too little current to tell "))
                    continue
                share = abs(a_c) / abs(a_r)
                if abs(a_c) <= tol.bypass_frac * abs(a_r) + 3 * lsb:
                    checks.append(Check(f"{name}: CH{c.ch} bypassed", PASS,
                                        f"its shunt carries {share:.1%} of the current"))
                else:
                    checks.append(Check(f"{name}: CH{c.ch} bypassed", FAIL,
                                        f"its shunt still carries {share:.0%} of the current: "
                                        f"the bypass FET on {BYPASS_PIN.get(c.ch, '?')} "
                                        "is not switching on"))

    # ACS724 over the same span as the INA3221.
    acs_mean = acs_std = float("nan")
    acs_n = 0
    if len(acs_t) and len(t_s):
        sel = (acs_t >= t_s[0]) & (acs_t <= t_s[-1]) & np.isfinite(acs_v)
        acs_n = int(sel.sum())
        if acs_n:
            acs_mean = float(np.mean(acs_v[sel]))
            acs_std = float(np.std(acs_v[sel]))
    if acs_n == 0 or not np.isfinite(ina_mean):
        checks.append(Check(f"{name}: ACS724 vs INA3221", SKIP, "no overlapping data"))
    else:
        diff = acs_mean - ina_mean
        limit = tol.acs_mA * 1e-3 + tol.acs_pct / 100 * abs(ina_mean)
        checks.append(Check(f"{name}: ACS724 vs INA3221", PASS if abs(diff) <= limit else FAIL,
                            f"ACS724 {_fmt_mA(acs_mean)}, INA3221 {_fmt_mA(ina_mean)}, "
                            f"difference {diff * 1e3:+.3f} mA (limit ±{limit * 1e3:.2f} mA)"))

    return RangeResult(name, seconds, len(j), ina_mean, ina_std, used, acs_mean, acs_std, acs_n,
                       vdut, chans, checks)


def compare_ranges(conv: InaConversion, results: list[RangeResult],
                   tol: Tolerances = Tolerances()) -> list[Check]:
    """The three ranges measure the same load: their joined means should agree."""
    good = [r for r in results if np.isfinite(r.ina_mean_A) and r.ina_channel]
    if len(good) < 2:
        return []
    # The reference is the range whose joined trace used the finest shunt.
    ref = max(good, key=lambda r: conv.channels[r.ina_channel].shunt_ohm)
    unsteady = [r.range for r in good
                if r.ina_std_A > 0.1 * abs(r.ina_mean_A) + 10 * lsb_A(conv, r.ina_channel)]
    if unsteady:
        return [Check("Ranges agree", SKIP,
                      f"the load is not steady (it varies a lot in {', '.join(unsteady)}), "
                      "so the ranges measured different currents; use a resistor")]
    out = []
    for r in good:
        if r is ref:
            continue
        limit = 3 * lsb_A(conv, r.ina_channel) + tol.range_pct / 100 * abs(ref.ina_mean_A)
        diff = r.ina_mean_A - ref.ina_mean_A
        out.append(Check(f"{r.range} vs {ref.range}", PASS if abs(diff) <= limit else WARN,
                         f"{_fmt_mA(r.ina_mean_A)} (CH{r.ina_channel}) vs "
                         f"{_fmt_mA(ref.ina_mean_A)} (CH{ref.ina_channel}), "
                         f"difference {diff * 1e3:+.3f} mA"
                         + ("" if abs(diff) <= limit else
                            "; a resistive load draws a little less in the lower ranges "
                            "(more voltage drop), so check the DUT voltage column")))
    return out


def fit_acs(points: list[tuple[float, float]]) -> dict | None:
    """Straight line ACS724 = gain · INA3221 + offset over the loads."""
    pts = np.array([p for p in points if all(np.isfinite(p))])
    if len(pts) < 2 or np.ptp(pts[:, 0]) < 5e-3:
        return None
    gain, offset = np.polyfit(pts[:, 0], pts[:, 1], 1)
    resid = pts[:, 1] - (gain * pts[:, 0] + offset)
    return {"gain": float(gain), "offset_A": float(offset),
            "max_residual_A": float(np.max(np.abs(resid))), "points": len(pts)}


# ------------------------------------------------------------------ device
class BenchSession(DeviceSession):
    """A DeviceSession that can also keep the raw INA3221 records."""

    def __init__(self, transport) -> None:
        super().__init__(transport)
        self.raw: list[InaBlock] | None = None

    def _handle(self, ptype: int, obj) -> None:
        if isinstance(obj, InaBlock) and self.raw is not None:
            self.raw.append(obj)
        super()._handle(ptype, obj)

    def capture_ina(self, seconds: float) -> tuple[np.ndarray, np.ndarray]:
        self.raw = []
        time.sleep(seconds)
        blocks, self.raw = self.raw, None
        time.sleep(0.15)  # let the ACS724 data catch up with the last INA block
        if not blocks:
            return np.empty(0, np.int64), np.empty(0, INA_RECORD)
        t = np.concatenate([b.times_ns() for b in blocks])
        r = np.concatenate([b.records for b in blocks])
        return t, r

    def to_seconds(self, t_ns: np.ndarray) -> np.ndarray:
        return self._seconds(t_ns)


@dataclass
class Report:
    started: str
    device: str = ""
    idn: str = ""
    descriptor: dict = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)
    link: dict = field(default_factory=dict)
    zero: dict = field(default_factory=dict)
    loads: list[dict] = field(default_factory=list)
    acs_fit: dict | None = None
    totals: dict = field(default_factory=dict)

    def add(self, name: str, status: str, detail: str) -> Check:
        c = Check(name, status, detail)
        self.checks.append(c)
        _print_check(c)
        return c

    @property
    def all_checks(self) -> list[Check]:
        out = list(self.checks)
        for ld in self.loads:
            for r in ld["ranges"]:
                out += r.checks
            out += ld["range_checks"]
        return out

    def verdict(self) -> str:
        st = {c.status for c in self.all_checks}
        return FAIL if FAIL in st else WARN if WARN in st else PASS


def _print_check(c: Check) -> None:
    mark = {PASS: "  ok  ", WARN: " warn ", FAIL: " FAIL ", SKIP: " skip "}[c.status]
    print(f"[{mark}] {c.name}: {c.detail}")


def _parse_fw(idn: str) -> tuple[int, ...] | None:
    try:
        fw = idn.split(",")[3]
        return tuple(int(x) for x in fw.split("-")[0].split(".")[:3])
    except (IndexError, ValueError):
        return None


class Bench:
    def __init__(self, session: BenchSession, *, interactive: bool, seconds: float,
                 tol: Tolerances, ask=input) -> None:
        self.s = session
        self.interactive = interactive
        self.seconds = seconds
        self.tol = tol
        self.ask = ask
        self.rep = Report(time.strftime("%Y-%m-%d %H:%M:%S"))

    def prompt(self, text: str) -> str:
        if not self.interactive:
            return ""
        return self.ask(f"\n>>> {text} ").strip()

    # ---------------------------------------------------------------- steps
    def identity(self) -> bool:
        s, rep = self.s, self.rep
        s.connect()
        rep.device, rep.idn, rep.descriptor = s.transport.name, s.idn, s.descriptor
        print(f"\nConnected to {s.idn} on {s.transport.name}")
        fw = _parse_fw(s.idn)
        if s.descriptor.get("sim"):
            rep.add("Firmware version", SKIP, f"simulator ({s.idn})")
        elif fw is None:
            rep.add("Firmware version", WARN, f"cannot read a version from {s.idn!r}")
        else:
            ok = fw >= MIN_FW
            rep.add("Firmware version", PASS if ok else FAIL,
                    ".".join(map(str, fw)) + ("" if ok else " (need 0.2.0 or newer: flash it)"))
        present, missed, i2c = (int(x) for x in s.command("INA?").split(","))
        if not present:
            rep.add("INA3221 found", FAIL,
                    "no answer at 0x40: check 3.3V/GND, SDA on pin 18, SCL on pin 19, and A0 to GND")
            return False
        rep.add("INA3221 found", PASS, f"I2C errors so far: {i2c}")
        sh = [float(x) for x in s.command("INA:READ?").split(",")]
        print(f"         INA:READ? shunt mV {sh[:3]}, bus V {sh[3:]}")
        bus = [b for b in sh[3:] if b > 0.05]
        if not bus:
            rep.add("DUT supply seen", WARN,
                    "all three bus voltages are 0 V: is the DUT supply on, and IN- wired?")
        else:
            rep.add("DUT supply seen", PASS, f"{max(bus):.3f} V at CH1, {min(bus):.3f} V nearest the DUT")
        return True

    def link_test(self, seconds: float = 4.0) -> None:
        s, rep = self.s, self.rep
        print("\nUSB link test with the on-device test signal…")
        s.set_device_sim(True)
        try:
            lost0 = s.decoder.stats.lost_packets
            crc0 = s.decoder.stats.crc_errors
            s.start_stream()
            t0 = time.monotonic()
            time.sleep(seconds)
            el = time.monotonic() - t0
            s.stop_stream()
            time.sleep(0.2)
            status = [float(x) for x in s.command("SYS:STATUS?").split(",")]
        finally:
            s.set_device_sim(False)
        rate = s.samples / el
        ina_rate = s.ina_cycles / el
        want_ina = 1 / s.ina.cycle_s if s.ina_present else 0
        lost = s.decoder.stats.lost_packets - lost0
        crc = s.decoder.stats.crc_errors - crc0
        rep.link = {"seconds": el, "acs_rate_hz": rate, "acs_rate_set_hz": s.rate_hz,
                    "ina_cycles_per_s": ina_rate, "ina_cycles_per_s_expected": want_ina,
                    "lost_packets": lost, "crc_errors": crc, "status": status}
        rep.add("USB: no lost packets", PASS if lost == 0 and crc == 0 else FAIL,
                f"{lost} lost, {crc} CRC errors, device dropped {int(status[1])}, "
                f"overruns {int(status[2])}")
        rep.add("USB: ACS724 sample rate", PASS if abs(rate / s.rate_hz - 1) < 0.1 else WARN,
                f"{rate:,.0f} samples/s (set to {s.rate_hz:,})")
        if want_ina:
            rep.add("USB: INA3221 cycle rate", PASS if abs(ina_rate / want_ina - 1) < 0.1 else WARN,
                    f"{ina_rate:.0f} cycles/s (expected {want_ina:.0f})")

    def zero(self) -> None:
        s, rep = self.s, self.rep
        off = self.interactive and not s.descriptor.get("sim")
        if off:
            self.prompt("Turn the DUT OFF (or disconnect the load) so no current flows, "
                        "then press Enter.")
        s.set_range("HIGH")
        s.start_stream()
        time.sleep(0.5)
        t, recs = s.capture_ina(2.0)
        r = analyse_range(s.ina, 2, t, recs, *s.buffer.latest(4.0), s.to_seconds, self.tol)
        rep.zero = {"ina_channels": [dataclasses.asdict(c) for c in r.channels],
                    "acs_raw_mean_A": r.acs_mean_A, "ina_mean_A": r.ina_mean_A}
        if off and abs(r.ina_mean_A) < 1e-3:
            for c in r.channels:
                lsb = lsb_A(s.ina, c.ch)
                ok = np.isfinite(c.mean_A) and abs(c.mean_A) <= 3 * lsb
                rep.add(f"Zero: CH{c.ch} offset", PASS if ok else WARN,
                        f"{c.mean_A / lsb:+.1f} LSB ({_fmt_mA(c.mean_A)})")
            s.conv.offset_A += r.acs_mean_A
            how = "at 0 A (DUT off)"
        else:
            if off:
                rep.add("Zero: DUT off", WARN, f"the INA3221 still reads {_fmt_mA(r.ina_mean_A)}; "
                        "zeroing the ACS724 against the INA3221 instead, so its offset is not tested")
            s.zero(1.5)
            how = "against the INA3221"
        s.stop_stream()
        rep.zero.update(acs_offset_A=s.conv.offset_A, how=how)
        rep.add("Zero: ACS724 offset", PASS if abs(s.conv.offset_A) < 0.05 else WARN,
                f"{s.conv.offset_A * 1e3:+.2f} mA, zeroed {how}")

    def measure_load(self, label: str, expected_A: float | None) -> dict:
        s = self.s
        results = []
        s.set_range("HIGH")
        s.start_stream()
        try:
            for name in ("HIGH", "MID", "LOW"):
                s.set_range(name)
                time.sleep(0.3)
                t, recs = s.capture_ina(self.seconds)
                acs_t, acs_v = s.buffer.latest(self.seconds + 2)
                r = analyse_range(s.ina, RANGE_NAMES.index(name), t, recs, acs_t, acs_v,
                                  s.to_seconds, self.tol)
                print(f"\n  {name}: INA3221 {_fmt_mA(r.ina_mean_A)} (CH{r.ina_channel}, "
                      f"σ {_fmt_mA(r.ina_std_A)}), ACS724 {_fmt_mA(r.acs_mean_A)}, "
                      f"DUT {r.vdut_V:.3f} V")
                for c in r.checks:
                    _print_check(c)
                results.append(r)
        finally:
            s.set_range("HIGH")
            s.stop_stream()
        if s.descriptor.get("sim"):
            rc = [Check("Ranges agree", SKIP, "the simulator's current changes over time")]
        else:
            rc = compare_ranges(s.ina, results, self.tol)
        for c in rc:
            _print_check(c)
        best = max((r for r in results if r.ina_channel),
                   key=lambda r: s.ina.channels[r.ina_channel].shunt_ohm, default=None)
        if expected_A is not None and best is not None:
            d = best.ina_mean_A - expected_A
            ok = abs(d) <= 0.05 * abs(expected_A) + 3 * lsb_A(s.ina, best.ina_channel)
            rc.append(Check(f"{label}: expected current", PASS if ok else WARN,
                            f"measured {_fmt_mA(best.ina_mean_A)} in {best.range}, "
                            f"expected {_fmt_mA(expected_A)} ({d / expected_A:+.1%})"
                            if expected_A else f"measured {_fmt_mA(best.ina_mean_A)}"))
            _print_check(rc[-1])
        return {"label": label, "expected_A": expected_A, "ranges": results, "range_checks": rc,
                "best": None if best is None else best.range}

    def loads(self) -> None:
        n = 0
        while True:
            n += 1
            if self.interactive:
                ans = self.prompt(
                    f"Load {n}: connect a steady load (a resistor is best) and switch the DUT "
                    "supply on. Type the current you expect in mA (or just Enter if unknown), "
                    "or q to finish:")
                if ans.lower() in ("q", "quit") and n > 1:
                    break
                try:
                    expected = float(ans) * 1e-3 if ans and ans.lower() != "q" else None
                except ValueError:
                    expected = None
            else:
                expected = None
            print(f"\nMeasuring load {n} for {self.seconds:g} s in each range…")
            self.rep.loads.append(self.measure_load(f"Load {n}", expected))
            if not self.interactive:
                break
        pts = []
        for ld in self.rep.loads:
            for r in ld["ranges"]:
                if r.range == ld["best"]:
                    pts.append((r.ina_mean_A, r.acs_mean_A))
        self.rep.acs_fit = fit_acs(pts)

    def finish(self) -> None:
        s = self.s
        st = s.decoder.stats
        self.rep.totals = {"packets": st.packets, "lost_packets": st.lost_packets,
                           "crc_errors": st.crc_errors, "ina": s.command("INA?")}
        _, missed, i2c = (int(x) for x in self.rep.totals["ina"].split(","))
        self.rep.add("Whole run: data integrity",
                     PASS if st.lost_packets == 0 and st.crc_errors == 0 and i2c == 0 else WARN,
                     f"{st.lost_packets} lost packets, {st.crc_errors} CRC errors, "
                     f"{i2c} I2C errors, {missed} INA cycles missed")

    def run(self, link: bool = True, zero: bool = True) -> Report:
        if self.identity():
            if link:
                self.link_test()
            if zero:
                self.zero()
            self.loads()
        self.finish()
        return self.rep


# ------------------------------------------------------------------ report
def to_markdown(rep: Report) -> str:
    L = [f"# EZPP bench test, {rep.started}", "",
         f"**Result: {rep.verdict()}** · device `{rep.idn}` on `{rep.device}`", ""]

    def table(checks):
        L.extend(["| Check | Result | Detail |", "|---|---|---|"])
        L.extend(f"| {c.name} | {c.status} | {c.detail} |" for c in checks)
        L.append("")

    L += ["## Setup and link", ""]
    table(rep.checks)
    for ld in rep.loads:
        exp = "" if ld["expected_A"] is None else f" (expected {_fmt_mA(ld['expected_A'])})"
        L += [f"## {ld['label']}{exp}", "",
              "| Range | INA3221 | Channel | σ | ACS724 | σ | DUT V | Cycles |",
              "|---|---|---|---|---|---|---|---|"]
        for r in ld["ranges"]:
            L.append(f"| {r.range} | {_fmt_mA(r.ina_mean_A)} | CH{r.ina_channel} | "
                     f"{_fmt_mA(r.ina_std_A)} | {_fmt_mA(r.acs_mean_A)} | {_fmt_mA(r.acs_std_A)} | "
                     f"{r.vdut_V:.3f} | {r.cycles} |")
        L.append("")
        L += ["Per channel (mean over valid readings):", "",
              "| Range | CH | In circuit | Valid | Overflow | Mean |", "|---|---|---|---|---|---|"]
        for r in ld["ranges"]:
            for c in r.channels:
                L.append(f"| {r.range} | {c.ch} | {'yes' if c.in_circuit else 'bypassed'} | "
                         f"{c.valid_frac:.0%} | {c.overflow_frac:.0%} | {_fmt_mA(c.mean_A)} |")
        L.append("")
        table([c for r in ld["ranges"] for c in r.checks] + ld["range_checks"])
    if rep.acs_fit:
        f = rep.acs_fit
        L += ["## ACS724 against INA3221 over all loads", "",
              f"ACS724 = {f['gain']:.4f} × INA3221 {f['offset_A'] * 1e3:+.3f} mA "
              f"({f['points']} loads, worst residual {f['max_residual_A'] * 1e3:.3f} mA). "
              "A gain away from 1.000 is what calibration (milestone 6) will correct.", ""]
    return "\n".join(L)


def _jsonable(o):
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    raise TypeError(type(o))


def save(rep: Report, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "ezpp-bench-" + rep.started.replace(":", "").replace(" ", "-")
    md, js = out_dir / f"{stem}.md", out_dir / f"{stem}.json"
    md.write_text(to_markdown(rep), encoding="utf-8")
    data = dataclasses.asdict(rep) | {"verdict": rep.verdict()}
    js.write_text(json.dumps(data, indent=1, default=_jsonable, allow_nan=True), encoding="utf-8")
    return md, js


# ------------------------------------------------------------------ CLI
def open_transport(args):
    if args.sim:
        from ezpp.device.simulator import SimTransport
        return SimTransport()
    from ezpp.device.transport import SerialTransport, find_devices
    if args.port:
        cmd, _, data = args.port.partition(",")
        if not data:
            sys.exit("--port needs both ports: COMMAND,DATA (e.g. COM5,COM6)")
        return SerialTransport(cmd, data)
    found = find_devices()
    if not found:
        sys.exit("No EZPP found. Is the Teensy plugged in and flashed with the EZPP firmware "
                 "(USB type Dual Serial)? Close the EZPP app first: only one program can "
                 "open the ports.")
    d = found[0]
    print(f"Using {d.name}")
    return SerialTransport(d.cmd_port, d.data_port)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ezpp-bench", description=__doc__.split("\n\n")[0])
    p.add_argument("--sim", action="store_true", help="run against the built-in simulator")
    p.add_argument("--port", help="COMMAND,DATA serial ports, if auto-detection fails")
    p.add_argument("--auto", action="store_true", help="ask nothing: one load, zero against the INA3221")
    p.add_argument("--seconds", type=float, default=3.0, help="capture time per range (default 3)")
    p.add_argument("--no-link", action="store_true", help="skip the USB link test")
    p.add_argument("--out", type=Path, default=Path("."), help="where to write the report")
    p.add_argument("--acs-tol-ma", type=float, default=Tolerances.acs_mA)
    p.add_argument("--acs-tol-pct", type=float, default=Tolerances.acs_pct)
    args = p.parse_args(argv)

    tol = Tolerances(acs_mA=args.acs_tol_ma, acs_pct=args.acs_tol_pct)
    session = BenchSession(open_transport(args))
    bench = Bench(session, interactive=not (args.auto or args.sim), seconds=args.seconds, tol=tol)
    try:
        rep = bench.run(link=not args.no_link)
    except KeyboardInterrupt:
        print("\nStopped.")
        rep = bench.rep
    finally:
        session.close()
    md, js = save(rep, args.out)
    print(f"\nResult: {rep.verdict()}\nReport: {md}\nData:   {js}")
    return 0 if rep.verdict() != FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
