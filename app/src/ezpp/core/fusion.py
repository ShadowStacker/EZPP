"""Fusion: one current trace from both paths (docs/spec.md §4.1).

The ACS724 is fast (every spike) but noisy (σ ≈ 3 mA per sample) and its
offset drifts; the INA3221 is accurate to µA but reads only one ~0.6 ms
window every ~2.2 ms. The fused trace:

1. Correction: the ACS724 trace is shifted onto the INA3221. For every
   INA3221 reading, the difference to the ACS724's mean over the same
   conversion window is an estimate of the ACS724's offset; a running median
   of 9 of them, interpolated in time, is added to every ACS724 sample.
2. Noise gate: where the corrected ACS724 (averaged over 16 samples) agrees
   with the INA3221 within 4 σ of its noise, the current is steady and the
   INA3221's (interpolated) value is used instead, so sleep currents read
   at µA precision. Spikes and edges, which the INA3221 cannot follow, keep
   the ACS724's samples.

Both paths stay in the recording raw; the fused trace is computed when
viewed (live: as data arrives).
"""

from __future__ import annotations

import numpy as np

MEDIAN_N = 9
GATE_SIGMAS = 4.0
SMOOTH_N = 16


def _rolling_median(x: np.ndarray, n: int) -> np.ndarray:
    if len(x) < 2:
        return x.copy()
    n = min(n, len(x) | 1)
    pad = n // 2
    xp = np.pad(x, pad, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(xp, n), axis=1)


def acs_noise_sigma(a: np.ndarray) -> float:
    """Per-sample noise of the ACS724, robustly (signal steps barely affect it)."""
    if len(a) < 8:
        return float("nan")
    d = np.diff(a.astype(np.float64))
    return float(1.4826 * np.median(np.abs(d - np.median(d))) / np.sqrt(2))


def fuse(t_acs: np.ndarray, acs: np.ndarray, t_ina: np.ndarray, ina: np.ndarray,
         half_window_s: float, cycle_s: float, sigma: float | None = None) -> np.ndarray:
    """Fused current at the ACS724 sample times (seconds, sorted).

    t_ina / ina: the joined INA3221 trace (NaN = unusable cycle)."""
    a = np.asarray(acs, dtype=np.float64)
    t = np.asarray(t_acs, dtype=np.float64)
    ok = np.isfinite(ina)
    ti, ii = np.asarray(t_ina, dtype=np.float64)[ok], np.asarray(ina, dtype=np.float64)[ok]
    if len(a) == 0 or len(ti) == 0:
        return a.astype(np.float32)
    # 1. ACS724 mean over each INA3221 conversion window → offset estimates
    cs = np.concatenate([[0.0], np.cumsum(np.nan_to_num(a))])
    lo = np.searchsorted(t, ti - half_window_s, side="left")
    hi = np.searchsorted(t, ti + half_window_s, side="right")
    n = hi - lo
    have = n >= 4
    if have.any():
        m = (cs[hi[have]] - cs[lo[have]]) / n[have]
        d = _rolling_median(ii[have] - m, MEDIAN_N)
        corr = np.interp(t, ti[have], d)
    else:
        corr = np.zeros_like(t)
    f = a + corr
    # 2. Noise gate: steady → the INA3221's value
    if sigma is None or not np.isfinite(sigma):
        sigma = acs_noise_sigma(a)
    if np.isfinite(sigma) and sigma > 0 and len(f) >= SMOOTH_N:
        smooth = np.convolve(f, np.ones(SMOOTH_N) / SMOOTH_N, mode="same")
        ref = np.interp(t, ti, ii)
        k = np.searchsorted(ti, t)
        before = ti[np.clip(k - 1, 0, len(ti) - 1)]
        after = ti[np.clip(k, 0, len(ti) - 1)]
        near = np.minimum(np.abs(t - before), np.abs(after - t)) < 1.5 * cycle_s
        steady = near & (np.abs(smooth - ref) < GATE_SIGMAS * sigma / np.sqrt(SMOOTH_N))
        f = np.where(steady, ref, f)
    return f.astype(np.float32)


def fuse_bins(acs_min, acs_max, acs_mean, ina_mean):
    """Zoomed out (per display bin): the INA3221 mean, with the ACS724's
    envelope moved onto it. Bins without an INA3221 reading keep the ACS724."""
    shift = np.where(np.isfinite(ina_mean) & np.isfinite(acs_mean), ina_mean - acs_mean, 0.0)
    mean = np.where(np.isfinite(ina_mean), ina_mean, acs_mean)
    return acs_min + shift, acs_max + shift, mean


class FusionEngine:
    """Live fusion: takes ACS724 blocks and INA3221 points as they arrive and
    returns fused blocks once the INA3221 data around them is in (it arrives
    up to ~50 ms later), or after `max_wait_s` with what there is."""

    def __init__(self, half_window_s: float, cycle_s: float, max_wait_s: float = 0.25) -> None:
        self.h = half_window_s
        self.cycle = cycle_s
        self.max_wait = max_wait_s
        self._acs: list[tuple[float, float, np.ndarray]] = []   # pending (t0, dt, amps)
        self._ctx_t = np.empty(0)
        self._ctx_a = np.empty(0)       # recent ACS724 samples, for the windows
        self._ina_t = np.empty(0)
        self._ina_a = np.empty(0)
        self._sigma = float("nan")

    def feed_acs(self, t0: float, dt: float, amps: np.ndarray) -> None:
        self._acs.append((t0, dt, np.asarray(amps, dtype=np.float32)))
        s = acs_noise_sigma(amps)
        if np.isfinite(s):
            self._sigma = s if not np.isfinite(self._sigma) else 0.95 * self._sigma + 0.05 * s

    def feed_ina(self, t: np.ndarray, amps: np.ndarray) -> None:
        self._ina_t = np.concatenate([self._ina_t, np.asarray(t, dtype=np.float64)])[-4000:]
        self._ina_a = np.concatenate([self._ina_a, np.asarray(amps, dtype=np.float64)])[-4000:]

    def take(self, force: bool = False) -> list[tuple[float, float, np.ndarray]]:
        """Fused blocks that are ready, oldest first: (t0, dt, amps)."""
        out = []
        if not self._acs:
            return out
        newest = self._acs[-1][0] + self._acs[-1][1] * len(self._acs[-1][2])
        ina_end = self._ina_t[-1] if len(self._ina_t) else -np.inf
        while self._acs:
            t0, dt, a = self._acs[0]
            end = t0 + dt * len(a)
            if not (force or ina_end >= end + self.h + self.cycle or newest - end > self.max_wait):
                break
            self._acs.pop(0)
            t = t0 + dt * np.arange(len(a))
            # context: the samples just before this block, for the windows and smoothing
            ct = np.concatenate([self._ctx_t, t])
            ca = np.concatenate([self._ctx_a, a])
            sel = (self._ina_t >= ct[0] - self.cycle) & (self._ina_t <= end + 4 * self.cycle)
            f = fuse(ct, ca, self._ina_t[sel], self._ina_a[sel], self.h, self.cycle, self._sigma)
            out.append((t0, dt, f[len(self._ctx_t):]))
            keep = int(min(len(ct), max(64, 2 * self.h / dt + 64)))
            self._ctx_t, self._ctx_a = ct[-keep:], ca[-keep:]
        return out

    def reset(self) -> None:
        self.__init__(self.h, self.cycle, self.max_wait)
