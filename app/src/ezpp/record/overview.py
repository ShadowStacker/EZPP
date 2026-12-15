"""Summaries computed while recording: the overview pyramid (min / max /
mean per bin at six widths, for fast zoom) and the 1-second statistics.

Bins are aligned to the recording's start time. Data arrives in batches;
the last bin of a batch stays open until a later batch moves past it.
Missing bins (lost data, the DUT's log arriving late) are written as NaN,
so every level is a dense array: row i covers [t_start + i·w, t_start + (i+1)·w).
"""

from __future__ import annotations

import numpy as np


class Binner:
    """Aggregates value columns into fixed-width time bins.

    Column 0 also gets min and max. Each column gets a sum and a count of
    finite values, so a mean is sum / count."""

    def __init__(self, t_start_ns: int, bin_ns: int, columns: int = 1) -> None:
        self.t0 = int(t_start_ns)
        self.w = int(bin_ns)
        self.k = columns
        self.next_bin = 0          # first bin not emitted yet
        self._open: np.ndarray | None = None   # bin, min, max, then (sum, n) per column

    def add(self, t_ns: np.ndarray, values: np.ndarray, final: bool = False) -> np.ndarray:
        """Add samples (t sorted); return completed bins as rows of
        [min, max, sum0, n0, sum1, n1, …] (NaN / 0 for empty bins)."""
        t = np.asarray(t_ns, dtype=np.int64)
        v = np.asarray(values, dtype=np.float64).reshape(len(t), -1) if len(t) else \
            np.empty((0, self.k))
        if len(t):
            b = np.maximum((t - self.t0) // self.w, self.next_bin)
            starts = np.flatnonzero(np.r_[True, b[1:] != b[:-1]])
            bins = b[starts]
            c0 = v[:, 0]
            rows = np.empty((len(bins), 3 + 2 * self.k))
            rows[:, 0] = bins
            with np.errstate(invalid="ignore"):
                rows[:, 1] = np.fmin.reduceat(np.where(np.isfinite(c0), c0, np.inf), starts)
                rows[:, 2] = np.fmax.reduceat(np.where(np.isfinite(c0), c0, -np.inf), starts)
            for j in range(self.k):
                ok = np.isfinite(v[:, j])
                rows[:, 3 + 2 * j] = np.add.reduceat(np.where(ok, v[:, j], 0.0), starts)
                rows[:, 4 + 2 * j] = np.add.reduceat(ok.astype(np.float64), starts)
            if self._open is not None:
                if rows[0, 0] == self._open[0]:
                    rows[0] = self._merge(self._open, rows[0])
                else:
                    rows = np.vstack([self._open[None, :], rows])
            self._open = None
        elif self._open is not None:
            rows = self._open[None, :]
            self._open = None
        else:
            return self._empty(0)
        if not final:
            self._open = rows[-1].copy()
            rows = rows[:-1]
        if not len(rows):
            return self._empty(0)
        return self._dense(rows)

    def flush(self) -> np.ndarray:
        return self.add(np.empty(0, np.int64), np.empty((0, self.k)), final=True)

    def _merge(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        out = b.copy()
        out[1] = min(a[1], b[1])
        out[2] = max(a[2], b[2])
        out[3:] = a[3:] + b[3:]
        return out

    def _empty(self, n: int) -> np.ndarray:
        out = np.zeros((n, 2 + 2 * self.k))
        out[:, :2] = np.nan
        return out

    def _dense(self, rows: np.ndarray) -> np.ndarray:
        last = int(rows[-1, 0])
        n = last - self.next_bin + 1
        out = self._empty(n)
        idx = rows[:, 0].astype(np.int64) - self.next_bin
        out[idx] = rows[:, 1:]
        empty = out[:, 3] == 0
        out[empty, 0] = np.nan
        out[empty, 1] = np.nan
        self.next_bin = last + 1
        return out


class Overview:
    """One overview level: rows of [min, max, mean] (float32, amps)."""

    def __init__(self, t_start_ns: int, bin_ns: int) -> None:
        self.binner = Binner(t_start_ns, bin_ns, 1)

    @staticmethod
    def _rows(r: np.ndarray) -> np.ndarray:
        out = np.empty((len(r), 3), dtype=np.float32)
        out[:, 0] = r[:, 0]
        out[:, 1] = r[:, 1]
        with np.errstate(invalid="ignore", divide="ignore"):
            out[:, 2] = np.where(r[:, 3] > 0, r[:, 2] / np.maximum(r[:, 3], 1), np.nan)
        return out

    def add(self, t_ns: np.ndarray, amps: np.ndarray) -> np.ndarray:
        return self._rows(self.binner.add(t_ns, amps))

    def flush(self) -> np.ndarray:
        return self._rows(self.binner.flush())


class Stats1s:
    """1-second statistics (/stats/1s): mean, min, max current, charge,
    energy and mean DUT voltage. Charge and energy treat a second's mean as
    holding over the whole second (short gaps do not lose charge)."""

    def __init__(self, t_start_ns: int) -> None:
        self.t0 = int(t_start_ns)
        self.binner = Binner(t_start_ns, 1_000_000_000, 3)   # I, I·V, V

    def _rows(self, r: np.ndarray, first_bin: int) -> list[tuple]:
        out = []
        for i, row in enumerate(r):
            mn, mx, si, ni, sp, np_, sv, nv = row
            mean = si / ni if ni else np.nan
            p = sp / np_ if np_ else np.nan
            v = sv / nv if nv else np.nan
            out.append((self.t0 + (first_bin + i) * 1_000_000_000, mean, mn, mx,
                        mean * 1.0, p * 1.0, v))
        return out

    def add(self, t_ns: np.ndarray, amps: np.ndarray, volts: np.ndarray | None = None) -> list[tuple]:
        a = np.asarray(amps, dtype=np.float64)
        v = np.full(len(a), np.nan) if volts is None else np.asarray(volts, dtype=np.float64)
        first = self.binner.next_bin
        return self._rows(self.binner.add(t_ns, np.column_stack([a, a * v, v])), first)

    def flush(self) -> list[tuple]:
        first = self.binner.next_bin
        return self._rows(self.binner.flush(), first)
