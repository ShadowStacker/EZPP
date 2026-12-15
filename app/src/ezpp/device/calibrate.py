"""The calibration procedure, without any UI: the wizard drives it, and so do
the tests.

Steps (docs/spec.md §5):
  1. Zero: DUT off. Records every INA3221 channel's reading with no current
     (its offset, including the INA3221's own input current) and the ACS724's
     zero; optionally the supply voltage on a multimeter, for the bus gain.
  2–4. LOW / MID / HIGH: a known load, the range locked; each point pairs the
     multimeter reading with the profiler's raw average. Fits that range's
     channel gain through the zero point.
  5. ACS724: fitted from the zero and all the points above (no new wiring).
  6. Review and save to the device's EEPROM.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ezpp.core.calibration import (
    RANGE_STEPS, Calibration, Measurement, fit_acs, fit_gain, rel_error,
)
from ezpp.protocol import RANGE_NAMES

from .session import DeviceSession

ZERO_RANGE = 0   # the zero step runs in LOW: every shunt in circuit


@dataclass
class Point:
    range: int          # 0 LOW, 1 MID, 2 HIGH
    ref_A: float        # what the multimeter read
    m: Measurement

    @property
    def ch(self) -> int:
        return RANGE_STEPS[self.range]


@dataclass
class Calibrator:
    session: DeviceSession
    old: Calibration = field(init=False)
    zero: Measurement | None = None
    vbus_ref_V: float | None = None
    points: list[Point] = field(default_factory=list)
    note: str = ""

    def __post_init__(self) -> None:
        self.old = self.session.calibration.copy()
        self.note = self.old.note
        self._saved_state: dict | None = None

    # ------------------------------------------------- device state around it
    def begin(self) -> None:
        """Remember what to put back afterwards; make sure data is flowing."""
        s = self.session
        self._saved_state = {"range": "AUTO" if s.range_auto else s.range,
                             "dut_on": s.dut_on, "streaming": s.streaming}
        if not s.streaming:
            s.start_stream()

    def end(self) -> None:
        """Put the range, DUT power and stream back as they were."""
        s, st = self.session, self._saved_state
        if st is None:
            return
        self._saved_state = None
        if st["range"] and s.ina_present:
            s.set_range(st["range"])
        if st["dut_on"] is not None and s.dut_on != st["dut_on"]:
            s.set_dut_power(st["dut_on"])
        if s.streaming and not st["streaming"]:
            s.stop_stream()
        elif st["streaming"] and not s.streaming:
            s.start_stream()

    def prepare_zero(self) -> None:
        """DUT off (if there is a power switch), LOW range: every shunt in circuit."""
        s = self.session
        if s.dut_on is not None and s.dut_on:
            s.set_dut_power(False)
        if s.ina_present:
            s.set_range("LOW")

    def prepare_range(self, rng: int) -> None:
        s = self.session
        if s.dut_on is not None and not s.dut_on:
            s.set_dut_power(True)
        if s.ina_present:
            s.set_range(RANGE_NAMES[rng])

    # ------------------------------------------------------------- measuring
    def start_measure(self) -> None:
        self.session.start_probe()

    def finish_measure(self) -> Measurement:
        m = self.session.stop_probe()
        if m is None or m.acs.n == 0:
            raise RuntimeError("no data arrived while measuring")
        return m

    def set_zero(self, m: Measurement, vbus_ref_V: float | None = None) -> None:
        self.zero = m
        self.vbus_ref_V = vbus_ref_V

    def add_point(self, rng: int, ref_A: float, m: Measurement) -> Point:
        ch = RANGE_STEPS[rng]
        if self.session.ina_present:
            if m.switched_during(rng):
                raise RuntimeError("the range changed while measuring; measure again")
            if not math.isfinite(m.ina_mean(ch, rng)):
                raise RuntimeError(f"CH{ch} had no valid reading: is the load too large "
                                   f"for the {RANGE_NAMES[rng]} range?")
        p = Point(rng, ref_A, m)
        self.points.append(p)
        return p

    def remove_point(self, p: Point) -> None:
        self.points.remove(p)

    def points_for(self, rng: int) -> list[Point]:
        return [p for p in self.points if p.range == rng]

    # ---------------------------------------------------------------- result
    def raw_zero(self, ch: int) -> float:
        """Channel ch's raw reading at no current."""
        if self.zero is not None and math.isfinite(self.zero.ina_mean(ch, ZERO_RANGE)):
            return self.zero.ina_mean(ch, ZERO_RANGE)
        return self.old.ina_offset_A[ch - 1] / self.old.ina_gain[ch - 1]

    def result(self) -> Calibration:
        """The calibration from everything measured so far; whatever was not
        measured keeps its present value."""
        old = self.old
        new = old.copy()
        new.source = "unsaved"
        new.note = self.note
        new.date = 0
        if self.session.ina_present:
            for rng, ch in RANGE_STEPS.items():
                pts = self.points_for(rng)
                raw0 = self.raw_zero(ch)
                gain = old.ina_gain[ch - 1]
                if pts:
                    gain = fit_gain([p.ref_A for p in pts], [p.m.ina_mean(ch, rng) for p in pts], raw0)
                new.ina_gain[ch - 1] = gain
                if pts or self.zero is not None:
                    new.ina_offset_A[ch - 1] = gain * raw0
        # ACS724: a straight line through the zero and every point
        refs, volts = [], []
        if self.zero is not None and self.zero.acs.n:
            refs.append(0.0)
            volts.append(self.zero.acs.mean)
        for p in self.points:
            refs.append(p.ref_A)
            volts.append(p.m.acs.mean)
        try:
            new.acs_zero_V, new.acs_sens_V_per_A = fit_acs(refs, volts)
        except ValueError:
            if self.zero is not None and self.zero.acs.n:
                new.acs_zero_V = self.zero.acs.mean   # zero only; sensitivity unchanged
        # Bus voltage
        if self.zero is not None and self.vbus_ref_V and self.zero.vbus.n:
            new.vbus_gain = self.vbus_ref_V / self.zero.vbus.mean
        return new

    def errors(self, p: Point, cal: Calibration | None = None) -> tuple[float, float, float, float]:
        """Relative errors of a point: INA3221 before and after, ACS724 before
        and after (after = with `cal`, default result())."""
        cal = cal or self.result()
        raw = p.m.ina_mean(p.ch, p.range)
        ina_b = rel_error(self.old.ina_amps(p.ch, raw), p.ref_A)
        ina_a = rel_error(cal.ina_amps(p.ch, raw), p.ref_A)
        acs_b = rel_error(self.old.acs_amps(p.m.acs.mean), p.ref_A)
        acs_a = rel_error(cal.acs_amps(p.m.acs.mean), p.ref_A)
        return ina_b, ina_a, acs_b, acs_a

    def save(self) -> Calibration:
        """Write result() to the device (stops the stream for the write)."""
        s = self.session
        was = s.streaming
        if was:
            s.stop_stream()
        try:
            saved = s.save_calibration(self.result())
        finally:
            if was:
                s.start_stream()
        self.old = saved.copy()
        return saved
