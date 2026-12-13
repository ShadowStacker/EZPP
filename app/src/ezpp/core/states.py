"""Power states (docs/spec.md §4.2): name the parts of a trace (TX, RX,
sleep…) and add up time, current and charge per state.

Each state is a current band, optionally narrowed by a marker input being
high or by the time between two UART rules (e.g. tx-start … tx-done), and has
a minimum duration. States are tried top to bottom: a stretch of time gets
the first state whose rule holds for at least its minimum duration, so a
short glitch falls through to the states below instead of flipping the
state. What matches nothing is "Other".
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

import numpy as np

OTHER = -1


@dataclass
class StateDef:
    name: str
    color: str
    lo_A: float | None = None     # None: no lower limit
    hi_A: float | None = None     # None: no upper limit
    condition: str = ""           # "", "marker:<i>" (input high), "between:<start rule>:<end rule>"
    min_s: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


DEFAULT_STATES = [
    StateDef("TX", "#f5a524", 50e-3, None, "", 5e-3),
    StateDef("RX", "#3ddc84", 5e-3, 50e-3, "", 20e-3),
    StateDef("MCU", "#c7cdd6", 100e-6, 5e-3, "", 1e-3),
    StateDef("BLE", "#7fd6ff", 2e-3, 50e-3, "", 0.0),     # short spikes RX's 20 ms leaves over
    StateDef("Sleep", "#5b6472", None, 100e-6, "", 10e-3),
]


def states_to_json(defs: list[StateDef]) -> str:
    return json.dumps([d.to_dict() for d in defs])


def states_from_json(text: str) -> list[StateDef]:
    out = []
    for d in json.loads(text):
        out.append(StateDef(str(d["name"]), str(d.get("color", "#9aa4b2")), d.get("lo_A"),
                            d.get("hi_A"), str(d.get("condition", "")), float(d.get("min_s", 0))))
    return out


def _runs(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Start and end (exclusive) indices of the True runs."""
    d = np.diff(np.r_[0, mask.astype(np.int8), 0])
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def _level_at(hist: list[tuple[float, int]], t: np.ndarray) -> np.ndarray:
    if not hist:
        return np.zeros(len(t), dtype=bool)
    ht = np.array([h[0] for h in hist])
    hv = np.array([h[1] for h in hist], dtype=bool)
    k = np.searchsorted(ht, t, side="right") - 1
    return np.where(k >= 0, hv[np.clip(k, 0, None)], False)


def _between(hits: list[tuple[float, str, str]], start: str, end: str, t: np.ndarray) -> np.ndarray:
    """True between a `start` rule match and the next `end` match."""
    spans = []
    open_t = None
    for ht, rule, _ in sorted(hits, key=lambda h: h[0]):
        if rule == start and open_t is None:
            open_t = ht
        elif rule == end and open_t is not None:
            spans.append((open_t, ht))
            open_t = None
    if open_t is not None:
        spans.append((open_t, np.inf))
    out = np.zeros(len(t), dtype=bool)
    for a, b in spans:
        out[(t >= a) & (t < b)] = True
    return out


def classify(t: np.ndarray, amps: np.ndarray, dt: float, defs: list[StateDef],
             marker_history=None, rule_hits=None) -> np.ndarray:
    """State index for every bin (evenly spaced, `dt` wide); OTHER where none."""
    t = np.asarray(t, dtype=np.float64)
    a = np.asarray(amps, dtype=np.float64)
    state = np.full(len(a), OTHER, dtype=np.int16)
    valid = np.isfinite(a)
    for k, d in enumerate(defs):
        m = valid & (state == OTHER)
        if d.lo_A is not None:
            m &= a >= d.lo_A
        if d.hi_A is not None:
            m &= a < d.hi_A
        c = d.condition
        if c.startswith("marker:") and marker_history is not None:
            i = int(c.split(":")[1])
            m &= _level_at(list(marker_history[i]), t)
        elif c.startswith("between:") and rule_hits is not None:
            _, start, end = c.split(":", 2)
            m &= _between(list(rule_hits), start, end, t)
        if d.min_s > 0:
            s, e = _runs(m)
            short = (e - s) * dt < d.min_s
            for a0, b0 in zip(s[short], e[short]):
                m[a0:b0] = False
        state[m] = k
    return state


@dataclass
class StateStats:
    name: str
    color: str
    seconds: float
    fraction: float       # of the time
    mean_A: float
    charge_C: float
    charge_fraction: float
    count: int            # separate stretches


def summarize(amps: np.ndarray, state: np.ndarray, dt: float, defs: list[StateDef]) -> list[StateStats]:
    a = np.asarray(amps, dtype=np.float64)
    ok = np.isfinite(a)
    total_t = ok.sum() * dt
    total_q = float(np.nansum(a)) * dt
    rows = []
    for k, d in enumerate([*defs, StateDef("Other", "#3a4250")]):
        idx = k if k < len(defs) else OTHER
        m = (state == idx) & ok
        n = int(m.sum())
        if idx == OTHER and n == 0:
            continue
        q = float(a[m].sum()) * dt
        rows.append(StateStats(d.name, d.color, n * dt, n * dt / total_t if total_t else 0.0,
                               float(a[m].mean()) if n else float("nan"), q,
                               q / total_q if total_q else 0.0, len(_runs(m)[0])))
    return rows


def segments(t: np.ndarray, state: np.ndarray, dt: float) -> list[tuple[float, float, int]]:
    """(start, end, state) for every stretch, for drawing a lane."""
    if not len(state):
        return []
    change = np.flatnonzero(np.diff(state) != 0) + 1
    starts = np.r_[0, change]
    ends = np.r_[change, len(state)]
    return [(float(t[s] - dt / 2), float(t[e - 1] + dt / 2), int(state[s])) for s, e in zip(starts, ends)]
