"""Trigger detection: the same logic as the firmware's TriggerDetector
(firmware/lib/ezpp_core/trigger.cpp), working on whole arrays so the
simulator can check every ACS724 sample, and the app can check slower
signals (DUT voltage) for its own trigger conditions.

Conditions: RISE (rises above level), FALL (falls below level), LONGER
(stays above level for longer than `time`), SHORTER (a pulse above level
shorter than `time`). "High" starts when the value reaches `level` and ends
when it drops below `level − hyst` (mirrored for FALL). Times are in any
unit, as long as `time` and `holdoff` use the same one.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

RISE, FALL, LONGER, SHORTER = range(4)
COND_NAMES = ("RISE", "FALL", "LONGER", "SHORTER")
NORMAL, SINGLE = 0, 1
SOURCES = ("OFF", "CURRENT", "MARKER", "EXT", "FORCE")


@dataclass
class Fire:
    t: int        # the crossing, or the start of the pulse (LONGER / SHORTER)
    width: int    # pulse width for LONGER / SHORTER, else 0
    index: int    # position in the array that caused it


class TriggerDetector:
    def __init__(self, cond: int = RISE, level: float = 0.05, hyst: float = 0.005,
                 time: int = 0, holdoff: int = 0, mode: int = NORMAL) -> None:
        self.configure(cond, level, hyst, time, holdoff, mode)
        self.armed = False
        self.count = 0

    def configure(self, cond: int, level: float, hyst: float, time: int, holdoff: int,
                  mode: int) -> None:
        self.cond = cond
        self.sign = -1.0 if cond == FALL else 1.0
        self.level = level * self.sign
        self.hyst = max(hyst, 0.0)
        self.time = time
        self.holdoff = holdoff
        self.mode = mode
        self.primed = False
        self.high = False
        self.long_done = False
        self.start = 0
        self.last_fire: int | None = None

    def _fire(self, t: int, width: int, index: int, out: list) -> None:
        if not self.armed:
            return
        if self.last_fire is not None and t - self.last_fire < self.holdoff:
            return
        out.append(Fire(int(t), int(width), int(index)))
        self.last_fire = t
        self.count += 1
        if self.mode == SINGLE:
            self.armed = False

    def feed(self, t: np.ndarray, v: np.ndarray) -> list[Fire]:
        """Values v at times t (sorted). Returns the triggers, in order."""
        t = np.asarray(t, dtype=np.int64)
        v = np.asarray(v, dtype=np.float64) * self.sign
        out: list[Fire] = []
        if not len(t):
            return out
        if not self.primed:
            self.primed = True
            self.high = bool(v[0] >= self.level)
            self.start = int(t[0])
            self.long_done = self.high
            t, v = t[1:], v[1:]
            base = 1
        else:
            base = 0
        if not len(t):
            return out
        # The state only changes where a value is decisively above or below:
        # forward-fill those to get the high/low state at every sample.
        up = v >= self.level
        down = v < self.level - self.hyst
        state = np.where(up, 1, np.where(down, 0, -1))
        idx = np.where(state >= 0, np.arange(len(v)), -1)
        np.maximum.accumulate(idx, out=idx)
        prev = 1 if self.high else 0
        filled = np.where(idx >= 0, state[np.maximum(idx, 0)], prev)
        change = np.flatnonzero(np.diff(np.r_[prev, filled]) != 0)
        for k in change:
            tk = int(t[k])
            if filled[k] == 1:        # rising edge
                self.high, self.start, self.long_done = True, tk, False
                if self.cond in (RISE, FALL):
                    self._fire(tk, 0, k + base, out)
            else:                     # falling edge
                width = tk - self.start
                if self.cond == LONGER and not self.long_done and width >= self.time:
                    self.long_done = True
                    self._fire(self.start, self.time, k + base, out)
                if self.cond == SHORTER and width < self.time and not self.long_done:
                    self._fire(self.start, width, k + base, out)
                self.high = False
        self._check_long(int(t[-1]), len(t) - 1 + base, out)
        return out

    def _check_long(self, now: int, index: int, out: list) -> None:
        if self.cond == LONGER and self.high and not self.long_done and now - self.start >= self.time:
            self.long_done = True
            self._fire(self.start, self.time, index, out)   # confirmed once `time` had passed
        if self.cond == SHORTER and self.high and not self.long_done and now - self.start >= self.time:
            self.long_done = True

    def poll(self, now: int) -> list[Fire]:
        out: list[Fire] = []
        self._check_long(int(now), -1, out)
        return out
