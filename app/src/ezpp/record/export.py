"""Exports from a recording (docs/spec.md §6.2): a table (CSV or Parquet),
a summary (JSON), the DUT's serial log with the current at each line (text),
and a trimmed recording (.h5) that opens in the app like any other.

All work on a span [t0, t1] (seconds since the recording's start) and go
through the data in 10-second chunks, so hours of data do not have to fit in
memory. The current is the fused trace (core/fusion.py), recomputed from the
raw data with the recording's own calibration.
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
from dataclasses import asdict, dataclass

import numpy as np

from ezpp import __version__
from ezpp.core import states as st_core
from ezpp.protocol import INA_RECORD, AcsBlock, InaBlock

from .reader import Recording

CHUNK_S = 10.0
ROWS = ("1ms", "full", "1s", "states")
UNITS = {"si": (1.0, "A", "V", "W", "Ah"), "milli": (1e3, "mA", "V", "mW", "mAh"),
         "micro": (1e6, "µA", "V", "µW", "µAh")}


@dataclass
class TableOptions:
    rows: str = "1ms"            # 1ms (mean + min/max of each ms), full (every sample), 1s, states
    time: str = "seconds"        # seconds (from the recording's start), iso, unix
    units: str = "si"            # si, milli, micro
    delimiter: str = ","
    minmax: bool = True
    voltage: bool = True         # voltage and power
    range_state: bool = True
    markers: bool = True
    charge: bool = True          # running charge
    header: bool = True          # "# …" metadata lines (CSV)
    events_file: bool = True     # events as a second CSV


class Exporter:
    """Exports of one recording. `rules` / `state_defs`: the app's present
    UART rules and power states (default: the recorded ones / the defaults)."""

    def __init__(self, rec: Recording, rules=None, state_defs=None, progress=None) -> None:
        self.rec = rec
        self.tl = rec.timeline(rules)
        recorded = rec.settings.get("states")
        if state_defs is None and recorded:
            state_defs = st_core.states_from_json(json.dumps(recorded))
        self.defs = state_defs or list(st_core.DEFAULT_STATES)
        self.progress = progress or (lambda frac: None)

    # ----------------------------------------------------------------- rows
    def _chunks(self, t0: float, t1: float):
        n = max(1, math.ceil((t1 - t0) / CHUNK_S - 1e-9))
        for k in range(n):
            a = t0 + k * CHUNK_S
            yield k / n, a, min(a + CHUNK_S, t1)

    def _ms_rows(self, a: float, b: float):
        bins = max(1, int(round((b - a) / 1e-3)))
        w = self.rec.fused_window(a, b, bins)
        if w is None or not len(w.t):
            return np.empty(0), np.empty(0), np.empty(0), np.empty(0)
        return w.t, w.vmean.astype(np.float64), w.vmin.astype(np.float64), w.vmax.astype(np.float64)

    def _step(self, hist, t: np.ndarray, default=0) -> np.ndarray:
        if not hist:
            return np.full(len(t), default)
        ht = np.array([h[0] for h in hist], dtype=np.float64)
        hv = np.array([h[1] for h in hist])
        k = np.searchsorted(ht, t, side="right") - 1
        return np.where(k >= 0, hv[np.clip(k, 0, None)], default)

    def _volts(self, a: float, b: float, t: np.ndarray) -> np.ndarray:
        if not self.rec.ina_present or not len(t):
            return np.full(len(t), np.nan)
        ti, _, v = self.rec.ina_joined(a - 0.01, b + 0.01)
        ok = np.isfinite(v)
        return np.interp(t, ti[ok], v[ok]) if ok.any() else np.full(len(t), np.nan)

    def _states_for(self, t: np.ndarray, amps: np.ndarray, dt: float) -> np.ndarray:
        return st_core.classify(t, amps, dt, self.defs, self.tl.marker_history,
                                list(self.tl.rule_hits))

    def table(self, t0: float, t1: float, opts: TableOptions):
        """Chunks of rows: dicts of equal-length arrays (time in seconds)."""
        if opts.rows == "1s":
            yield self._table_1s(t0, t1, opts)
            return
        if opts.rows == "states":
            yield self._table_states(t0, t1)
            return
        q = 0.0
        for frac, a, b in self._chunks(t0, t1):
            self.progress(frac)
            if opts.rows == "full":
                t, raw = self.rec.acs_raw(a, b)
                keep = t < b if b < t1 else t <= b
                t, raw = t[keep], raw[keep]
                mean = self.rec.fuse_raw(t, raw, a, b).astype(np.float64)
                lo = hi = mean
                dt = 1.0 / self.rec.rate_hz
                # states from 1 ms bins, mapped onto the samples
                tm, mm, _, _ = self._ms_rows(a, b)
                st_ms = self._states_for(tm, mm, 1e-3) if len(tm) else np.empty(0, int)
                state = st_ms[np.clip(np.searchsorted(tm, t) - 1, 0, max(len(tm) - 1, 0))] \
                    if len(tm) else np.full(len(t), st_core.OTHER)
            else:
                t, mean, lo, hi = self._ms_rows(a, b)
                dt = 1e-3
                state = self._states_for(t, mean, dt) if len(t) else np.empty(0, int)
            if not len(t):
                continue
            cols = {"time_s": t, "current": mean}
            if opts.minmax and opts.rows != "full":
                cols["current_min"] = lo
                cols["current_max"] = hi
            if opts.voltage:
                v = self._volts(a, b, t)
                cols["voltage"] = v
                cols["power"] = mean * v
            if opts.range_state:
                rng = self._step(list(self.tl.range_history), t, default=-1)
                cols["range"] = np.array(["LOW", "MID", "HIGH", ""])[np.where(rng < 0, 3, rng)]
                names = np.array([d.name for d in self.defs] + ["Other"])
                cols["state"] = names[np.where(state < 0, len(self.defs), state)]
            if opts.markers:
                for i in range(4):
                    if self.tl.marker_history[i] or self.tl.marker_mask & (1 << i):
                        cols[f"M{i}"] = self._step(list(self.tl.marker_history[i]), t).astype(int)
            if opts.charge:
                c = q + np.cumsum(np.nan_to_num(mean) * dt) / 3600.0   # Ah
                q = float(c[-1])
                cols["charge"] = c
            yield cols
        self.progress(1.0)

    def _table_1s(self, t0: float, t1: float, opts: TableOptions) -> dict:
        s = self.rec.stats_1s()
        t = self.rec.seconds(s["t_ns"]) + 0.5 if len(s) else np.empty(0)
        sel = (t >= t0) & (t <= t1) if len(s) else np.zeros(0, bool)
        s = s[sel]
        cols = {"time_s": t[sel], "current": s["mean"]}
        if opts.minmax:
            cols["current_min"] = s["min"]
            cols["current_max"] = s["max"]
        if opts.voltage:
            cols["voltage"] = s["v_mean"]
            cols["power"] = s["energy_J"]   # energy in one second = mean power
        if opts.charge:
            cols["charge"] = np.cumsum(np.nan_to_num(s["charge_C"])) / 3600.0
        return cols

    def _table_states(self, t0: float, t1: float) -> dict:
        starts, ends, names, means, charges = [], [], [], [], []
        for _, a, b in self._chunks(t0, t1):
            t, mean, _, _ = self._ms_rows(a, b)
            if not len(t):
                continue
            state = self._states_for(t, mean, 1e-3)
            for s0, s1, k in st_core.segments(t, state, 1e-3):
                m = (t >= s0) & (t < s1)
                name = self.defs[k].name if k >= 0 else "Other"
                if names and names[-1] == name and abs(ends[-1] - s0) < 2e-3:   # across chunks
                    n_old = (ends[-1] - starts[-1]) / 1e-3
                    n_new = m.sum()
                    means[-1] = (means[-1] * n_old + mean[m].sum()) / (n_old + n_new)
                    charges[-1] += float(np.nansum(mean[m])) * 1e-3
                    ends[-1] = s1
                    continue
                starts.append(s0)
                ends.append(s1)
                names.append(name)
                means.append(float(np.nanmean(mean[m])) if m.any() else math.nan)
                charges.append(float(np.nansum(mean[m])) * 1e-3)
        return {"time_s": np.array(starts), "end_s": np.array(ends), "state": np.array(names),
                "current": np.array(means), "charge": np.array(charges) / 3600.0}

    # ------------------------------------------------------------------ CSV
    def _header(self, t0: float, t1: float, opts: TableOptions) -> list[str]:
        r = self.rec
        d = r.descriptor
        cal = r.calibration
        cal_text = ("calibration " + _dt.date.fromtimestamp(cal.date).isoformat()) \
            if cal.source == "eeprom" and cal.date else "nominal values (not calibrated)"
        rows = {"1ms": "1 kHz, mean of each 1 ms with min/max", "full": "every ACS724 sample",
                "1s": "1 per second (from /stats/1s)", "states": "1 per power-state stretch"}
        return [f"# EZPP export 1 (app {__version__})",
                f"# source: {os.path.basename(r.path)}",
                f"# device: {d.get('board', '?')} {d.get('serial', '')} · fw {d.get('fw', '?')} · {cal_text}",
                f"# dut: {r.dut_name}" + (f" · {r.notes}" if r.notes else ""),
                f"# recorded: {r.created}",
                f"# span: {t0:.6f} s to {t1:.6f} s from the recording's start ({t1 - t0:.3f} s)",
                f"# rows: {rows[opts.rows]}; current is the fused trace (both paths)"]

    def _time_col(self, t: np.ndarray, how: str) -> np.ndarray:
        if how == "seconds":
            return np.char.mod("%.6f", t)
        wall0 = float(self.rec.f.attrs.get("wall_time_start", 0.0))
        unix = wall0 + t
        if how == "unix":
            return np.char.mod("%.6f", unix)
        tz = _dt.datetime.now().astimezone().tzinfo
        return np.array([_dt.datetime.fromtimestamp(u, tz).isoformat(timespec="microseconds")
                         for u in unix])

    def _format(self, name: str, x: np.ndarray, opts: TableOptions) -> np.ndarray:
        scale = UNITS[opts.units][0]
        if x.dtype.kind in "UOS":
            return x.astype(str)
        if name.startswith("M") and name[1:].isdigit():
            return x.astype(int).astype(str)
        if name in ("current", "current_min", "current_max", "power", "charge"):
            x = x * scale
        out = np.char.mod("%.7g", x)
        out[~np.isfinite(x)] = ""
        return out

    def _col_name(self, name: str, opts: TableOptions) -> str:
        _, a, v, w, ah = UNITS[opts.units]
        unit = {"current": a, "current_min": a, "current_max": a, "voltage": v, "power": w,
                "charge": ah}.get(name)
        if name == "time_s" and opts.time != "seconds":
            return "time_iso" if opts.time == "iso" else "time_unix"
        return f"{name}_{unit}" if unit else name

    def csv(self, path: str, t0: float, t1: float, opts: TableOptions | None = None) -> list[str]:
        """Write the table (and, if wanted, the events) as CSV. Returns the files."""
        opts = opts or TableOptions()
        d = opts.delimiter
        written = [path]
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            if opts.header:
                f.write("\n".join(self._header(t0, t1, opts)) + "\n")
            names = None
            for cols in self.table(t0, t1, opts):
                if names is None:
                    names = list(cols)
                    f.write(d.join(self._col_name(n, opts) for n in names) + "\n")
                if not len(cols["time_s"]):
                    continue
                parts = [self._time_col(cols[n], opts.time) if n == "time_s" else
                         self._format(n, np.asarray(cols[n]), opts) for n in names]
                rows = parts[0]
                for p in parts[1:]:
                    rows = np.char.add(np.char.add(rows, d), p)
                f.write("\n".join(rows.tolist()) + "\n")
        if opts.events_file:
            ev = os.path.splitext(path)[0] + "_events.csv"
            self.events_csv(ev, t0, t1, d)
            written.append(ev)
        return written

    def events_csv(self, path: str, t0: float, t1: float, delimiter: str = ",") -> str:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(delimiter.join(["time_s", "type", "detail"]) + "\n")
            for e in self.tl.events.snapshot():
                if t0 <= e.t <= t1:
                    text = '"' + e.text.replace('"', '""') + '"'
                    f.write(delimiter.join([f"{e.t:.6f}", e.kind, text]) + "\n")
        return path

    def parquet(self, path: str, t0: float, t1: float, opts: TableOptions | None = None) -> str:
        """The table as Parquet (needs pyarrow)."""
        import pyarrow as pa
        import pyarrow.parquet as pq
        opts = opts or TableOptions()
        writer = None
        try:
            for cols in self.table(t0, t1, opts):
                if not len(cols["time_s"]):
                    continue
                table = pa.table({self._col_name(k, opts): (v * UNITS[opts.units][0]
                                  if k in ("current", "current_min", "current_max", "power", "charge")
                                  else v) for k, v in cols.items()})
                if writer is None:
                    meta = {b"ezpp": json.dumps({"source": os.path.basename(self.rec.path),
                                                  "span_s": [t0, t1], "rows": opts.rows}).encode()}
                    writer = pq.ParquetWriter(path, table.schema.with_metadata(meta))
                writer.write_table(table)
        finally:
            if writer is not None:
                writer.close()
        return path

    # -------------------------------------------------------------- summary
    def summary(self, t0: float, t1: float, capacity_mAh: float = 0.0,
                usable: float = 0.8) -> dict:
        """Averages, totals, states, captures and rule counts over the span."""
        n = q = e = 0.0
        peak, low = -math.inf, math.inf
        v_sum = v_n = 0.0
        state_t = np.zeros(len(self.defs) + 1)
        state_q = np.zeros(len(self.defs) + 1)
        state_runs = np.zeros(len(self.defs) + 1, int)
        prev_state = None
        for cols in self.table(t0, t1, TableOptions(rows="1ms", markers=False, charge=False)):
            i = cols["current"]
            ok = np.isfinite(i)
            if not ok.any():
                continue
            n += ok.sum()
            q += float(i[ok].sum()) * 1e-3
            peak = max(peak, float(np.nanmax(cols["current_max"])))
            low = min(low, float(np.nanmin(cols["current_min"])))
            p = cols["power"]
            e += float(np.nansum(p)) * 1e-3
            v = cols["voltage"]
            v_sum += float(np.nansum(v))
            v_n += float(np.isfinite(v).sum())
            names = list(cols["state"])
            idx = np.array([self._state_index(s) for s in names])
            for k in range(len(state_t)):
                m = (idx == k) & ok
                state_t[k] += m.sum() * 1e-3
                state_q[k] += float(i[m].sum()) * 1e-3
            starts = np.flatnonzero(np.r_[True, idx[1:] != idx[:-1]])
            for s in starts:
                if not (s == 0 and prev_state == idx[0]):
                    state_runs[idx[s]] += 1
            prev_state = idx[-1]
        dur = n * 1e-3
        avg = q / dur if dur else math.nan
        names = [d.name for d in self.defs] + ["Other"]
        states = [{"name": names[k], "time_s": round(float(state_t[k]), 6),
                   "time_fraction": float(state_t[k] / dur) if dur else 0.0,
                   "avg_current_A": float(state_q[k] / state_t[k]) if state_t[k] else None,
                   "charge_Ah": float(state_q[k] / 3600),
                   "charge_fraction": float(state_q[k] / q) if q else 0.0,
                   "count": int(state_runs[k])}
                  for k in range(len(names)) if k < len(self.defs) or state_t[k] > 0]
        r = self.rec
        out = {
            "format": "ezpp-summary", "version": 1, "app_version": __version__,
            "source": os.path.basename(r.path), "dut_name": r.dut_name, "notes": r.notes,
            "recorded": r.created,
            "device": {k: r.descriptor.get(k) for k in ("board", "serial", "fw")},
            "calibration": {"source": r.calibration.source, "date": r.calibration.date,
                            "note": r.calibration.note},
            "span_s": [t0, t1], "duration_s": dur,
            "avg_current_A": avg, "min_current_A": low if n else None,
            "peak_current_A": peak if n else None,
            "charge_Ah": q / 3600, "energy_Wh": e / 3600,
            "avg_voltage_V": v_sum / v_n if v_n else None,
            "avg_power_W": e / dur if dur else None,
            "states": states,
            "captures": [{"start_s": a, "end_s": b, "trigger_s": t, "description": d}
                         for a, b, t, d in r.captures() if b >= t0 and a <= t1],
            "uart_rules": self._rule_counts(t0, t1),
        }
        if capacity_mAh and avg and avg > 0:
            days = capacity_mAh * usable / (avg * 1e3) / 24
            out["battery"] = {"capacity_mAh": capacity_mAh, "usable_fraction": usable,
                              "life_days": days}
        return out

    def _state_index(self, name: str) -> int:
        for k, d in enumerate(self.defs):
            if d.name == name:
                return k
        return len(self.defs)

    def _rule_counts(self, t0: float, t1: float) -> dict:
        counts: dict[str, int] = {}
        for t, rule, _ in self.tl.rule_hits:
            if t0 <= t <= t1:
                counts[rule] = counts.get(rule, 0) + 1
        return counts

    def summary_json(self, path: str, t0: float, t1: float, **kw) -> str:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(_clean(self.summary(t0, t1, **kw)), f, indent=2, allow_nan=False)
        return path

    # ------------------------------------------------------------- UART log
    def uart_txt(self, path: str, t0: float, t1: float) -> str:
        """The DUT's log, each line with the (fused) current around it."""
        lines = [e for e in self.tl.uart.snapshot() if t0 <= e.t <= t1]
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"# EZPP serial log · {os.path.basename(self.rec.path)} · "
                    "time from the recording's start, current = mean over ±5 ms\n")
            for e in lines:
                w = self.rec.fused_window(e.t - 0.005, e.t + 0.005, 1)
                i = float(w.vmean[0]) if w is not None and len(w.vmean) else math.nan
                cur = f"{i * 1e3:10.3f} mA" if math.isfinite(i) else "         — mA"
                rules = "  ◆ " + ", ".join(h.rule for h in e.hits) if e.hits else ""
                f.write(f"{e.t:12.6f}  {cur}  {e.text}{rules}\n")
        return path

    # ------------------------------------------------------- trimmed .h5
    def trimmed_h5(self, path: str, t0: float, t1: float) -> str:
        """A new recording holding only [t0, t1]: raw data, events, log and
        calibration as they were, summaries recomputed."""
        from .writer import Recorder
        r = self.rec
        st = dict(r.settings)
        st["trimmed_from"] = {"file": os.path.basename(r.path), "t0_s": t0, "t1_s": t1}
        offs = r._offsets
        lo_ns, hi_ns = r.t_start_ns + int(t0 * 1e9), r.t_start_ns + int(t1 * 1e9)
        off0 = 0.0
        if len(offs):
            k = np.searchsorted(offs["t_ns"], lo_ns, side="right") - 1
            off0 = float(offs["offset_A"][max(k, 0)])
        rec = Recorder(path, r.descriptor, r.calibration.to_dict(), st, r.dut_name, r.notes,
                       acs_offset_A=off0)
        rec.start()

        def wait() -> None:
            while rec.backlog() > 200:
                rec._stop.wait(0.02)

        # ACS724, in blocks of 4096 samples
        segs = r._segments
        total = max(1, int((t1 - t0) * r.rate_hz))
        done = 0
        for k, seg in enumerate(segs):
            first, s_t0, dt = int(seg["first_sample"]), int(seg["t0_ns"]), int(seg["dt_ns"])
            end = int(segs[k + 1]["first_sample"]) if k + 1 < len(segs) else r.acs_samples
            i0 = max(first, first + (lo_ns - s_t0 + dt - 1) // dt)
            i1 = min(end, first + (hi_ns - s_t0) // dt + 1)
            for c0 in range(i0, i1, 1 << 18):
                c1 = min(i1, c0 + (1 << 18))
                raw = r.f["acs/raw"][c0:c1]
                idx = np.arange(c0, c1, dtype=np.int64)
                amps = r._acs_amps(raw, idx)
                sup = r._supply["supply_raw"][np.clip(np.searchsorted(
                    r._supply["first_sample"], idx, side="right") - 1, 0, None)] \
                    if len(r._supply) else np.full(len(idx), 0xFFFF)
                for b0 in range(0, len(raw), 4096):
                    b1 = min(len(raw), b0 + 4096)
                    s = int(sup[b0])
                    rec.add_acs(AcsBlock(s_t0 + (c0 + b0 - first) * dt, dt,
                                         None if s == 0xFFFF else s, raw[b0:b1]), amps[b0:b1])
                    wait()
                done += c1 - c0
                self.progress(min(0.9, done / total))
        # INA3221, a second at a time
        t_all = r.ina_times()
        a = np.searchsorted(t_all, lo_ns)
        b = np.searchsorted(t_all, hi_ns, side="right")
        step = 1500
        for c0 in range(a, b, step):
            rows = r.f["ina/samples"][c0:min(b, c0 + step)]
            t_ns = rows["t_ns"].astype(np.int64)
            base = int(t_ns.min())
            recs = np.zeros(len(rows), dtype=INA_RECORD)
            recs["dt"] = t_ns - base
            for name in ("ch", "range", "flags", "cycle", "shunt", "bus"):
                recs[name] = rows[name]
            rec.add_ina(InaBlock(base, recs), r.ina.join(t_ns, recs))
            wait()
        for ev in r.events():
            if lo_ns <= ev.t_ns <= hi_ns:
                rec.add_event(ev)
        for ln in r.uart_lines():
            if lo_ns <= ln.t_ns <= hi_ns:
                rec.add_uart(ln)
        for o in offs:
            if lo_ns < int(o["t_ns"]) <= hi_ns:
                rec.set_acs_offset(int(o["t_ns"]), float(o["offset_A"]))
        for a_s, b_s, trig, desc in r.captures():
            if b_s >= t0 and a_s <= t1:
                rec.add_window(r.t_start_ns + int(a_s * 1e9), r.t_start_ns + int(b_s * 1e9),
                               r.t_start_ns + int(trig * 1e9), desc)
        rec.stop({"stop_reason": f"trimmed from {os.path.basename(r.path)}"})
        self.progress(1.0)
        if rec.error:
            raise OSError(rec.error)
        return path


def _clean(x):
    """JSON-safe: NaN / inf become null, numpy numbers plain numbers."""
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return float(x) if math.isfinite(float(x)) else None
    if isinstance(x, np.integer):
        return int(x)
    return x


def options_from_dict(d: dict) -> TableOptions:
    known = TableOptions.__dataclass_fields__
    return TableOptions(**{k: v for k, v in d.items() if k in known})


def options_to_dict(o: TableOptions) -> dict:
    return asdict(o)
