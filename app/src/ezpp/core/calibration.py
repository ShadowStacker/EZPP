"""Calibration (docs/spec.md §5): the model, fitting it from measurements,
and applying it to the conversions.

The device sends raw values and keeps the calibration in its EEPROM; the app
reads it on connect (CAL:GET?) and applies it here. So a recording can be
reprocessed with a better calibration later.

Model:
  INA3221 channel:  amps  = gain · raw_amps − offset_A     (raw_amps = shunt V / R)
  ACS724:           V_out = (zero_V + sens_V_per_A · amps) · supply / 5 V
  DUT voltage:      volts = vbus_gain · raw_volts
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field

import numpy as np

from ezpp.protocol import InaFlag

# Plausible ranges, the same the firmware enforces (calibration.cpp)
GAIN_RANGE = (0.8, 1.25)
OFFSET_MAX_A = 0.05
ACS_ZERO_RANGE = (2.3, 2.7)
ACS_SENS_RANGE = (0.3, 0.5)
VBUS_GAIN_RANGE = (0.9, 1.1)
NOTE_LEN = 31


@dataclass
class Calibration:
    ina_gain: list[float] = field(default_factory=lambda: [1.0, 1.0, 1.0])
    ina_offset_A: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    acs_zero_V: float = 2.5
    acs_sens_V_per_A: float = 0.4
    vbus_gain: float = 1.0
    date: int = 0            # seconds since 1970 when saved; 0 = never
    note: str = ""
    source: str = "default"  # eeprom, default, unsaved; "none" = device has no calibration
    eeprom: str = ""         # what the device found in its EEPROM at power-up

    @classmethod
    def from_device(cls, d: dict) -> Calibration:
        ina = sorted(d.get("ina", []), key=lambda c: int(c.get("ch", 0)))
        acs = d.get("acs", {})
        return cls(
            ina_gain=[float(c.get("gain", 1.0)) for c in ina] or [1.0, 1.0, 1.0],
            ina_offset_A=[float(c.get("offset_A", 0.0)) for c in ina] or [0.0, 0.0, 0.0],
            acs_zero_V=float(acs.get("zero_V", 2.5)),
            acs_sens_V_per_A=float(acs.get("sens_V_per_A", 0.4)),
            vbus_gain=float(d.get("vbus_gain", 1.0)),
            date=int(d.get("date", 0)),
            note=str(d.get("note", "")),
            source=str(d.get("source", "default")),
            eeprom=str(d.get("eeprom", "")),
        )

    def to_dict(self) -> dict:
        """The CAL:GET? layout (also what recordings store)."""
        return {
            "version": 1, "source": self.source, "eeprom": self.eeprom, "date": self.date,
            "note": self.note,
            "ina": [{"ch": i + 1, "gain": self.ina_gain[i], "offset_A": self.ina_offset_A[i]}
                    for i in range(3)],
            "acs": {"zero_V": self.acs_zero_V, "sens_V_per_A": self.acs_sens_V_per_A},
            "vbus_gain": self.vbus_gain,
        }

    def commands(self) -> list[str]:
        """Commands that load this calibration into the device (then CAL:SAVE)."""
        note = "".join(ch for ch in self.note if 0x20 <= ord(ch) < 0x7F and ch not in '"\\')
        out = [f"CAL:INA {i + 1} {self.ina_gain[i]:.7g} {self.ina_offset_A[i]:.7g}"
               for i in range(3)]
        out += [f"CAL:ACS {self.acs_zero_V:.7g} {self.acs_sens_V_per_A:.7g}",
                f"CAL:VBUS {self.vbus_gain:.7g}", f"CAL:DATE {int(self.date)}",
                f"CAL:NOTE {note[:NOTE_LEN]}".rstrip()]
        return out

    def problems(self) -> list[str]:
        """Values the device would refuse."""
        p = []
        for i in range(3):
            if not GAIN_RANGE[0] <= self.ina_gain[i] <= GAIN_RANGE[1]:
                p.append(f"CH{i + 1} gain {self.ina_gain[i]:.4f} is outside 0.8…1.25")
            if abs(self.ina_offset_A[i]) > OFFSET_MAX_A:
                p.append(f"CH{i + 1} offset {self.ina_offset_A[i] * 1e3:.2f} mA is too large")
        if not ACS_ZERO_RANGE[0] <= self.acs_zero_V <= ACS_ZERO_RANGE[1]:
            p.append(f"ACS724 zero {self.acs_zero_V:.4f} V is outside 2.3…2.7 V")
        if not ACS_SENS_RANGE[0] <= self.acs_sens_V_per_A <= ACS_SENS_RANGE[1]:
            p.append(f"ACS724 sensitivity {self.acs_sens_V_per_A:.4f} V/A is outside 0.3…0.5")
        if not VBUS_GAIN_RANGE[0] <= self.vbus_gain <= VBUS_GAIN_RANGE[1]:
            p.append(f"bus-voltage gain {self.vbus_gain:.4f} is outside 0.9…1.1")
        return p

    @property
    def is_default(self) -> bool:
        return self.same_values(Calibration())

    def same_values(self, other: Calibration, tol: float = 1e-7) -> bool:
        a = [*self.ina_gain, *self.ina_offset_A, self.acs_zero_V, self.acs_sens_V_per_A,
             self.vbus_gain]
        b = [*other.ina_gain, *other.ina_offset_A, other.acs_zero_V, other.acs_sens_V_per_A,
             other.vbus_gain]
        return all(abs(x - y) <= tol * max(1.0, abs(y)) for x, y in zip(a, b))

    def apply(self, ina, acs) -> None:
        """Put this calibration into an InaConversion and an AcsConversion."""
        for c in ina.channels.values():
            if 1 <= c.ch <= 3:
                c.gain = self.ina_gain[c.ch - 1]
                c.offset_A = self.ina_offset_A[c.ch - 1]
        ina.vbus_gain = self.vbus_gain
        acs.zero_V = self.acs_zero_V
        acs.sens_V_per_A = self.acs_sens_V_per_A

    def ina_amps(self, ch: int, raw_A: float) -> float:
        return self.ina_gain[ch - 1] * raw_A - self.ina_offset_A[ch - 1]

    def acs_amps(self, volts_5V: float) -> float:
        """ACS724 current from its output normalised to a 5 V supply."""
        return (volts_5V - self.acs_zero_V) / self.acs_sens_V_per_A

    def copy(self) -> Calibration:
        return Calibration(list(self.ina_gain), list(self.ina_offset_A), self.acs_zero_V,
                           self.acs_sens_V_per_A, self.vbus_gain, self.date, self.note,
                           self.source, self.eeprom)


# ------------------------------------------------------------- measuring

@dataclass
class Stat:
    n: int = 0
    s: float = 0.0
    ss: float = 0.0

    def add(self, x: np.ndarray) -> None:
        x = np.asarray(x, dtype=np.float64)
        x = x[np.isfinite(x)]
        self.n += len(x)
        self.s += float(x.sum())
        self.ss += float((x * x).sum())

    @property
    def mean(self) -> float:
        return self.s / self.n if self.n else math.nan

    @property
    def std(self) -> float:
        if self.n < 2:
            return math.nan
        return math.sqrt(max(self.ss / self.n - self.mean ** 2, 0.0))


@dataclass
class Measurement:
    """What a probe saw, all raw (no calibration applied)."""
    seconds: float
    range_order: list[int]           # ranges of the INA3221 records, in arrival order
    ina: dict[tuple[int, int], Stat]  # (range, channel) → raw amps, while its shunt carried the current
    acs: Stat                        # ACS724 output in volts, normalised to a 5 V supply
    vbus: Stat                       # raw DUT voltage (INA3221 bus of vdut_ch)
    supply_V: float                  # ACS724 supply

    @property
    def ranges(self) -> set[int]:
        return set(self.range_order)

    def switched_during(self, rng: int) -> bool:
        """Did the range change after records in `rng` had started? (Records
        from before a switch the wizard just made can still be on their way:
        those come first and are not counted.)"""
        if rng not in self.range_order:
            return False
        return len(self.range_order) > self.range_order.index(rng) + 1

    def _stat(self, ch: int, rng: int | None) -> Stat | None:
        if rng is not None:
            return self.ina.get((rng, ch))
        parts = [s for (r, c), s in self.ina.items() if c == ch]
        if not parts:
            return None
        return Stat(sum(p.n for p in parts), sum(p.s for p in parts), sum(p.ss for p in parts))

    def ina_mean(self, ch: int, rng: int | None = None) -> float:
        s = self._stat(ch, rng)
        return s.mean if s else math.nan

    def ina_std(self, ch: int, rng: int | None = None) -> float:
        s = self._stat(ch, rng)
        return s.std if s else math.nan


class Probe:
    """Collects raw statistics from the data stream (fed by the session's
    reader thread) for the calibration wizard."""

    def __init__(self, ina_conv, acs_conv) -> None:
        self._ina = ina_conv
        self._acs = acs_conv
        self._lock = threading.Lock()
        self._chan: dict[tuple[int, int], Stat] = {}
        self._acs_stat = Stat()
        self._vbus = Stat()
        self._supply = Stat()
        self._order: list[int] = []
        self._t_first: float | None = None
        self._t_last: float | None = None

    def feed_ina(self, recs: np.ndarray) -> None:
        if not len(recs):
            return
        ch = recs["ch"]
        rng = recs["range"]
        valid = (recs["flags"] & InaFlag.VALID) != 0
        with self._lock:
            runs = rng[np.r_[True, rng[1:] != rng[:-1]]]
            for r in runs:
                if not self._order or self._order[-1] != int(r):
                    self._order.append(int(r))
            for c in self._ina.channels.values():
                for r in c.ranges:
                    sel = (ch == c.ch) & valid & (rng == r)
                    if sel.any():
                        raw = recs["shunt"][sel].astype(np.float64) * self._ina.shunt_lsb_V \
                            / c.shunt_ohm
                        self._chan.setdefault((int(r), c.ch), Stat()).add(raw)
            vm = (ch == self._ina.vdut_ch) & ((recs["flags"] & InaFlag.BUS_VALID) != 0)
            if vm.any():
                self._vbus.add(recs["bus"][vm].astype(np.float64) * self._ina.bus_lsb_V)

    def feed_acs(self, raw: np.ndarray, supply_raw: int | None, t: float) -> None:
        a = self._acs
        scale = a.vref_V / a.full_scale / a.divider
        k = 1.0
        vs = a.supply_volts(supply_raw)
        if a.ratiometric and vs is not None and 4.0 < vs < 6.0:
            k = vs / 5.0
        with self._lock:
            self._acs_stat.add(raw.astype(np.float64) * scale / k)
            if vs is not None:
                self._supply.add(np.array([vs]))
            self._t_first = t if self._t_first is None else self._t_first
            self._t_last = t

    def result(self) -> Measurement:
        with self._lock:
            secs = (self._t_last - self._t_first) if self._t_first is not None else 0.0
            return Measurement(secs, list(self._order), {k: Stat(v.n, v.s, v.ss)
                               for k, v in self._chan.items()},
                               Stat(self._acs_stat.n, self._acs_stat.s, self._acs_stat.ss),
                               Stat(self._vbus.n, self._vbus.s, self._vbus.ss),
                               self._supply.mean)


# --------------------------------------------------------------- fitting

def fit_gain(refs: list[float], raws: list[float], raw0: float) -> float:
    """Gain g so that g · (raw − raw0) matches the reference currents best
    (least squares through the zero point measured with no current)."""
    d = np.asarray(raws, dtype=np.float64) - raw0
    r = np.asarray(refs, dtype=np.float64)
    den = float((d * d).sum())
    if den <= 0:
        raise ValueError("no current in the points")
    return float((r * d).sum() / den)


def fit_acs(refs_A: list[float], volts_5V: list[float]) -> tuple[float, float]:
    """ACS724 zero (V) and sensitivity (V/A) by a straight-line fit."""
    a = np.asarray(refs_A, dtype=np.float64)
    v = np.asarray(volts_5V, dtype=np.float64)
    if len(a) < 2 or float(np.ptp(a)) < 5e-3:
        raise ValueError("needs points at least 5 mA apart")
    sens, zero = np.polyfit(a, v, 1)
    return float(zero), float(sens)


def rel_error(value: float, ref: float) -> float:
    return (value - ref) / ref if ref else math.nan


# What each range step calibrates: (range, channel, a sensible load)
RANGE_STEPS = {0: 3, 1: 2, 2: 1}   # LOW → CH3, MID → CH2, HIGH → CH1


_PREFIX = {"": 1.0, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "k": 1e3}


def parse_reading(text: str, unit: str, default_prefix: str = "m") -> float:
    """A multimeter reading as typed: "3.297", "3.297 mA", "3297 µA", "0,0033 A"
    for unit "A". A bare number is in default_prefix+unit (mA by default).
    Raises ValueError."""
    t = text.strip().replace(",", ".").replace(" ", "")
    if not t:
        raise ValueError("empty")
    if t.lower().endswith(unit.lower()):
        t = t[: -len(unit)]
        prefix = ""
        if t and t[-1] in _PREFIX:
            prefix, t = t[-1], t[:-1]
        elif t and t[-1] == "M":       # "MA" typed with caps lock: nobody means megaamps
            prefix, t = "m", t[:-1]
    else:
        prefix = default_prefix
    v = float(t) * _PREFIX[prefix]
    if not math.isfinite(v):
        raise ValueError("not a number")
    return v
