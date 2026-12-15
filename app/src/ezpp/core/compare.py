"""Comparing recordings (docs/spec.md §6.3): line them up on the same moment
of each cycle (a UART rule such as tx-start, a marker's rising edge, the
capture triggers, or simply the start), average the fused current over the
cycles, and put the key figures side by side.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

ALIGN = ("rule", "marker", "trigger", "start")


def anchors(rec, tl, how: str, rule: str = "", marker: int = 0) -> list[float]:
    """The alignment times in a recording (seconds since its start)."""
    if how == "rule":
        return sorted(t for t, r, _ in tl.rule_hits if r == rule)
    if how == "marker":
        hist = list(tl.marker_history[marker])
        return [t for (t, lvl), (_, prev) in zip(hist[1:], hist[:-1]) if lvl == 1 and prev == 0]
    if how == "trigger":
        caps = rec.captures()
        if caps:
            return [c[2] for c in caps]
        return [t for t, _, _ in tl.triggers]
    return [0.0]


@dataclass
class Aligned:
    t: np.ndarray           # seconds relative to the anchor (bin centres)
    mean: np.ndarray        # mean over the cycles (amps)
    cycles: np.ndarray      # one row per cycle
    used: list[float] = field(default_factory=list)   # the anchors that fitted

    @property
    def charge_per_cycle_C(self) -> float:
        dt = self.t[1] - self.t[0] if len(self.t) > 1 else 0.0
        return float(np.nansum(self.mean) * dt)


def aligned(rec, times: list[float], pre: float, post: float, dt: float = 1e-3,
            max_cycles: int = 50, single: bool = False) -> Aligned:
    """The fused current from `pre` before to `post` after each anchor, on
    a `dt` grid, and its mean over the cycles (only anchors whose whole window
    is in the recording)."""
    n = int(round((pre + post) / dt))
    grid = -pre + (np.arange(n) + 0.5) * dt
    rows, used = [], []
    end = rec.duration_s
    for a in times:
        if a - pre < 0 or a + post > end:
            continue
        w = rec.fused_window(a - pre, a + post, n)
        row = np.full(n, np.nan)
        if w is not None and len(w.t):
            k = np.clip(np.round((w.t - (a - pre)) / dt - 0.5).astype(int), 0, n - 1)
            row[k] = w.vmean
        rows.append(row)
        used.append(a)
        if single or len(rows) >= max_cycles:
            break
    cycles = np.array(rows) if rows else np.empty((0, n))
    with np.errstate(invalid="ignore"):
        mean = np.nanmean(cycles, axis=0) if len(rows) else np.full(n, np.nan)
    return Aligned(grid, mean, cycles, used)


@dataclass
class Figures:
    """The numbers the Compare window shows for one recording."""
    name: str
    duration_s: float
    avg_A: float
    peak_A: float
    sleep_A: float              # mean current in the "Sleep" state (NaN if none)
    cycles: int
    cycle_s: float              # median time between anchors
    charge_per_cycle_C: float
    states: dict                # name → (time fraction, charge fraction)
    battery_days: float


def figures(name: str, summary: dict, al: Aligned, anchor_times: list[float],
            capacity_mAh: float, usable: float) -> Figures:
    states = {s["name"]: (s["time_fraction"], s["charge_fraction"]) for s in summary["states"]}
    sleep = next((s["avg_current_A"] for s in summary["states"] if s["name"].lower() == "sleep"),
                 None)
    avg = summary["avg_current_A"]
    cyc = float(np.median(np.diff(anchor_times))) if len(anchor_times) > 1 else math.nan
    days = capacity_mAh * usable / (avg * 1e3) / 24 if avg and avg > 0 else math.nan
    return Figures(name, summary["duration_s"], avg, summary["peak_current_A"] or math.nan,
                   sleep if sleep is not None else math.nan, len(al.used), cyc,
                   al.charge_per_cycle_C if len(al.used) else math.nan, states, days)


def _fmt_A(a: float) -> str:
    if a is None or not math.isfinite(a):
        return "—"
    x = abs(a)
    return f"{a:.4g} A" if x >= 1 else (f"{a * 1e3:.4g} mA" if x >= 1e-3 else f"{a * 1e6:.4g} µA")


def _fmt_Ah(c: float) -> str:
    if not math.isfinite(c):
        return "—"
    mah = c / 3.6
    return f"{mah * 1e3:.4g} µAh" if abs(mah) < 0.1 else f"{mah:.4g} mAh"


def _delta(a: float, b: float, kind: str = "pct") -> str:
    if not (math.isfinite(a) and math.isfinite(b)) or a == 0:
        return "—"
    if kind == "days":
        return f"{b - a:+.1f} d"
    return f"{(b - a) / abs(a) * 100:+.1f}%"


def table(a: Figures, b: Figures) -> list[tuple[str, str, str, str]]:
    """Rows of (metric, A, B, B vs A)."""
    rows = [
        ("Average current", _fmt_A(a.avg_A), _fmt_A(b.avg_A), _delta(a.avg_A, b.avg_A)),
        ("Sleep current", _fmt_A(a.sleep_A), _fmt_A(b.sleep_A), _delta(a.sleep_A, b.sleep_A)),
        ("Charge per cycle", _fmt_Ah(a.charge_per_cycle_C), _fmt_Ah(b.charge_per_cycle_C),
         _delta(a.charge_per_cycle_C, b.charge_per_cycle_C)),
        ("Cycle period", f"{a.cycle_s:.3f} s" if math.isfinite(a.cycle_s) else "—",
         f"{b.cycle_s:.3f} s" if math.isfinite(b.cycle_s) else "—", _delta(a.cycle_s, b.cycle_s)),
        ("Peak current", _fmt_A(a.peak_A), _fmt_A(b.peak_A), _delta(a.peak_A, b.peak_A)),
        ("Battery life", f"{a.battery_days:.1f} d" if math.isfinite(a.battery_days) else "—",
         f"{b.battery_days:.1f} d" if math.isfinite(b.battery_days) else "—",
         _delta(a.battery_days, b.battery_days, "days")),
        ("Cycles averaged", str(a.cycles), str(b.cycles), ""),
    ]
    return rows
