"""Auto-ranging decisions — a mirror of firmware/lib/ezpp_core/autorange.

The simulator uses it so it behaves like the real device; keep the two in
step (the tests in tests/test_autorange.py match the firmware's native tests).
See docs/spec.md §3.1.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ezpp.protocol import InaFlag

LOW, MID, HIGH = 0, 1, 2
SHUNT_LSB_V = 40e-6
# Is channel ch (1…3) carrying the current in range r?  IN_CIRCUIT[ch][r]
IN_CIRCUIT = {1: (True, True, True), 2: (True, True, False), 3: (True, False, False)}


@dataclass(frozen=True)
class AutoRangeConfig:
    up_A: tuple[float, float] = (6e-3, 90e-3)          # precise: LOW→MID, MID→HIGH
    down_A: tuple[float, float] = (4e-3, 60e-3)        # precise: MID→LOW, HIGH→MID
    fast_up_A: tuple[float, float] = (12e-3, 140e-3)   # fast: leave LOW, leave MID
    hold_ns: int = 5_000_000

    @classmethod
    def from_descriptor(cls, d: dict | None) -> "AutoRangeConfig":
        if not d:
            return cls()
        mA = lambda k, dflt: tuple(float(x) * 1e-3 for x in d.get(k, dflt))  # noqa: E731
        return cls(mA("up_mA", (6, 90)), mA("down_mA", (4, 60)),
                   mA("fast_up_mA", (12, 140)), int(float(d.get("hold_ms", 5)) * 1e6))


@dataclass
class JoinResult:
    ok: bool = False
    ch: int = 0
    amps: float = 0.0
    overflow: bool = False    # the range's own (finest) channel overflowed
    switching: bool = False   # measured during a range switch


def join_cycle(records, shunt_ohm=(0.1, 1.0, 10.0)) -> JoinResult:
    """records: iterable of (ch, range, flags, shunt_raw) for one cycle."""
    res = JoinResult()
    finest = best = -1.0
    for ch, rng, flags, shunt in records:
        if not 1 <= ch <= 3:
            continue
        if flags & InaFlag.RANGE_SWITCH:
            res.switching = True
        if not IN_CIRCUIT[ch][min(rng, HIGH)]:
            continue
        ohm = shunt_ohm[ch - 1]
        if ohm > finest:
            finest = ohm
            res.overflow = bool(flags & InaFlag.OVERFLOW)
        if flags & InaFlag.VALID and ohm > best:
            best = ohm
            res.ok, res.ch, res.amps = True, ch, shunt * SHUNT_LSB_V / ohm
    return res


def fast_target(c: AutoRangeConfig, current: int, amps: float) -> int:
    if current < HIGH and amps >= c.fast_up_A[1]:
        return HIGH
    if current < MID and amps >= c.fast_up_A[0]:
        return MID
    return current


@dataclass
class AutoRanger:
    cfg: AutoRangeConfig = field(default_factory=AutoRangeConfig)
    _below_since: int = -1
    _last_switch: int = -(1 << 62)

    def reset(self) -> None:
        self._below_since = -1
        self._last_switch = -(1 << 62)

    def note_switch(self, t_ns: int) -> None:
        self._last_switch = t_ns
        self._below_since = -1

    def on_cycle(self, cur: int, j: JoinResult, t_ns: int) -> int:
        if j.switching:
            self._below_since = -1
            return cur
        need = cur
        if j.ok:
            if j.amps >= self.cfg.up_A[1]:
                need = HIGH
            elif j.amps >= self.cfg.up_A[0] and need < MID:
                need = MID
        if j.overflow and need == cur and cur < HIGH:
            need = cur + 1
        if need > cur:
            self._below_since = -1
            return need
        if cur > LOW and j.ok and not j.overflow and j.amps < self.cfg.down_A[cur - 1]:
            if self._below_since < 0:
                self._below_since = t_ns
            if (t_ns - self._below_since >= self.cfg.hold_ns
                    and t_ns - self._last_switch >= self.cfg.hold_ns):
                self._below_since = -1
                return cur - 1
        else:
            self._below_since = -1
        return cur
