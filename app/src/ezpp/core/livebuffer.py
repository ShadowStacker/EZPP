"""Rolling buffer of recent samples for the live view.

Holds (time, value) pairs in a fixed-size ring and returns windows reduced to
min / max / mean per display bin, so short spikes never disappear when zoomed
out. Gaps (lost data) are stored as NaN so the plot shows a break.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np


@dataclass
class Window:
    t: np.ndarray       # bin centres, seconds
    vmin: np.ndarray
    vmax: np.ndarray
    vmean: np.ndarray
    t_end: float        # time of the newest sample


class LiveBuffer:
    def __init__(self, capacity: int) -> None:
        self._t = np.full(capacity, np.nan, dtype=np.float64)
        self._v = np.full(capacity, np.nan, dtype=np.float32)
        self._cap = capacity
        self._head = 0       # next write position
        self._count = 0
        self._lock = threading.Lock()
        self._next_t: float | None = None  # expected time of the next sample
        self.gaps = 0

    @property
    def capacity(self) -> int:
        return self._cap

    def __len__(self) -> int:
        return self._count

    def clear(self) -> None:
        with self._lock:
            self._head = 0
            self._count = 0
            self._next_t = None
            self.gaps = 0

    def append_block(self, t0: float, dt: float, values: np.ndarray) -> None:
        """Append evenly spaced samples starting at t0 (seconds)."""
        n = len(values)
        if n == 0:
            return
        t = t0 + dt * np.arange(n, dtype=np.float64)
        with self._lock:
            if self._next_t is not None and t0 - self._next_t > 1.5 * dt:
                # Lost data: insert one NaN so the plot breaks the line.
                self.gaps += 1
                self._write(np.array([self._next_t]), np.array([np.nan], dtype=np.float32))
            self._write(t, values.astype(np.float32, copy=False))
            self._next_t = t0 + dt * n

    def append_points(self, t: np.ndarray, values: np.ndarray, max_gap: float) -> None:
        """Append irregularly spaced samples. A step longer than max_gap
        (seconds) counts as lost data and gets a NaN, so the plot breaks."""
        n = len(values)
        if n == 0:
            return
        t = np.asarray(t, dtype=np.float64)
        v = np.asarray(values, dtype=np.float32)
        with self._lock:
            prev = self._next_t
            steps = np.diff(t, prepend=t[0] if prev is None else prev)
            gaps = np.flatnonzero(steps > max_gap)
            if len(gaps):
                self.gaps += len(gaps)
                fill_t = t[gaps] - 0.5 * steps[gaps]
                t = np.insert(t, gaps, fill_t)
                v = np.insert(v, gaps, np.float32(np.nan))
            self._write(t, v)
            self._next_t = float(t[-1])

    def _write(self, t: np.ndarray, v: np.ndarray) -> None:
        n = len(t)
        if n >= self._cap:
            t, v, n = t[-self._cap:], v[-self._cap:], self._cap
        end = self._head + n
        if end <= self._cap:
            self._t[self._head:end] = t
            self._v[self._head:end] = v
        else:
            k = self._cap - self._head
            self._t[self._head:] = t[:k]
            self._v[self._head:] = v[:k]
            self._t[: n - k] = t[k:]
            self._v[: n - k] = v[k:]
        self._head = end % self._cap
        self._count = min(self._count + n, self._cap)

    def latest(self, seconds: float, t_end: float | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Copy of the samples from the last `seconds`, oldest first; or of
        the `seconds` before t_end, if given."""
        with self._lock:
            if self._count == 0:
                return np.empty(0), np.empty(0, dtype=np.float32)
            start = (self._head - self._count) % self._cap
            idx = (start + np.arange(self._count)) % self._cap
            t = self._t[idx]
            v = self._v[idx]
        if t_end is None:
            t_end = np.nanmax(t) if len(t) else 0.0
            keep = t >= t_end - seconds
        else:
            keep = (t >= t_end - seconds) & (t <= t_end)
        return t[keep], v[keep]

    def window(self, seconds: float, bins: int, t_end: float | None = None) -> Window | None:
        """Min / max / mean per bin over the last `seconds` (or the `seconds`
        before t_end). Window.t_end is the newest sample, or t_end if given."""
        t, v = self.latest(seconds, t_end)
        if len(t) < 2:
            return None
        t_end = float(np.nanmax(t)) if t_end is None else float(t_end)
        edges_t = np.linspace(t_end - seconds, t_end, bins + 1)
        idx = np.searchsorted(t, edges_t)
        idx[-1] = len(t)
        starts = idx[:-1]
        nonempty = idx[1:] > starts
        if not nonempty.any():
            return None
        starts = starts[nonempty]
        # reduceat over non-empty bins only; NaNs (gaps) propagate to their bin.
        vmin = np.minimum.reduceat(v, starts)
        vmax = np.maximum.reduceat(v, starts)
        counts = np.diff(np.append(starts, len(v)))
        vmean = np.add.reduceat(v.astype(np.float64), starts) / counts
        centres = 0.5 * (edges_t[:-1] + edges_t[1:])[nonempty]
        return Window(centres, vmin, vmax, vmean.astype(np.float32), t_end)
