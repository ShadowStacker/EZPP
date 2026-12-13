"""Reading a recording (docs/spec.md §6): metadata, conversions built from
the file's own descriptor and calibration, and current / voltage over any
time window, fast at any zoom: wide windows come from the overview pyramid,
narrow ones from the raw samples.

Times are seconds since the recording's start (attribute t_start_ns).
A file that is still being written (or was cut off by a crash) opens too.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

import h5py
import numpy as np


from ezpp.core.acs import AcsConversion
from ezpp.core import fusion
from ezpp.core.calibration import Calibration
from ezpp.core.ina import InaConversion
from ezpp.core.livebuffer import Window
from ezpp.protocol import INA_RECORD, Event, InaFlag, UartLine

from . import format as F

F.load_hdf5plugin()   # registers the LZ4 filter the raw data is compressed with

MAX_RAW = 4_000_000   # never read more raw samples than this for one window
FUSE_RAW_MAX = 1_000_000   # samples in a window up to which the fusion runs on raw data


class NotARecording(ValueError):
    pass


@dataclass
class WindowStats:
    seconds: float
    mean_A: float       # INA3221 if present, else ACS724
    min_A: float
    peak_A: float       # always the ACS724: only it sees short spikes
    charge_C: float
    energy_J: float     # NaN without DUT voltage
    v_mean: float
    source: str


def _reduce(t_rows: np.ndarray, rows: np.ndarray, t0: float, t1: float, bins: int) -> Window | None:
    """Rows of [min, max, mean] at times t_rows → `bins` display bins."""
    if not len(rows):
        return None
    edges = np.linspace(t0, t1, bins + 1)
    idx = np.clip(np.searchsorted(edges, t_rows, side="right") - 1, 0, bins - 1)
    starts = np.flatnonzero(np.r_[True, idx[1:] != idx[:-1]])
    b = idx[starts]
    with np.errstate(invalid="ignore"):
        mn = np.fmin.reduceat(np.where(np.isfinite(rows[:, 0]), rows[:, 0], np.inf), starts)
        mx = np.fmax.reduceat(np.where(np.isfinite(rows[:, 1]), rows[:, 1], -np.inf), starts)
        ok = np.isfinite(rows[:, 2])
        s = np.add.reduceat(np.where(ok, rows[:, 2], 0.0), starts)
        n = np.add.reduceat(ok.astype(np.float64), starts)
        mean = np.where(n > 0, s / np.maximum(n, 1), np.nan)
    mn = np.where(np.isfinite(mn), mn, np.nan)
    mx = np.where(np.isfinite(mx), mx, np.nan)
    centres = 0.5 * (edges[:-1] + edges[1:])[b]
    return Window(centres, mn.astype(np.float32), mx.astype(np.float32), mean.astype(np.float32),
                  float(t1))


class Recording:
    def __init__(self, path: str) -> None:
        self.path = str(path)
        try:
            self.f = h5py.File(self.path, "r", libver="latest", swmr=True)
        except OSError as e:
            raise NotARecording(f"{self.path}: not an HDF5 file ({e})") from e
        a = self.f.attrs
        if a.get("format") != F.FORMAT:
            self.f.close()
            raise NotARecording(f"{self.path}: not an EZPP recording")
        major = str(a.get("format_version", "0")).split(".")[0]
        if major != F.FORMAT_VERSION.split(".")[0]:
            self.f.close()
            raise NotARecording(f"{self.path}: format {a.get('format_version')} is not supported "
                                f"by this app (it reads {F.FORMAT_VERSION})")
        self.t_start_ns = int(a["t_start_ns"])
        self.complete = bool(a.get("complete", False)) or self._ended()
        self.created = str(a.get("created", ""))
        self.app_version = str(a.get("app_version", ""))
        m = self.f["meta"].attrs
        self.descriptor = json.loads(m.get("descriptor", "{}"))
        self.calibration = Calibration.from_device(json.loads(m.get("calibration", "{}") or "{}"))
        self.settings = json.loads(m.get("settings", "{}"))
        self.dut_name = str(m.get("dut_name", ""))
        self.notes = str(m.get("notes", ""))
        acs = self._sensor("acs724")
        self.acs = AcsConversion.from_descriptor(acs) if acs else AcsConversion()
        ina = self._sensor("ina3221")
        self.ina = InaConversion.from_descriptor(ina) if ina else InaConversion()
        self.calibration.apply(self.ina, self.acs)
        self.ina_present = self.ina.present
        self.refresh()

    # ------------------------------------------------------------- basics
    def _ended(self) -> bool:
        return "end" in self.f and self.f["end"].shape[0] > 0

    def end_info(self) -> dict:
        """The closing row (/end): stop reason, captures, … ({} if not closed)."""
        if not self._ended():
            return {}
        r = self.f["end"][0]
        return {k: (r[k].decode("utf-8", "replace") if k == "stop_reason" else r[k].item())
                for k in r.dtype.names}

    def _sensor(self, sid: str) -> dict | None:
        return next((s for s in self.descriptor.get("sensors", []) if s.get("id") == sid), None)

    def close(self) -> None:
        self.f.close()

    def __enter__(self) -> Recording:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def refresh(self) -> None:
        """Pick up data appended since opening (a recording in progress)."""
        for ds in self._datasets():
            ds.refresh()
        self.acs_samples = int(self.f["acs/raw"].shape[0])
        # While recording, raw samples are written a chunk at a time: ignore
        # segments that start beyond what is in the file yet.
        seg = self.f["acs/segments"][:]
        keep = seg["first_sample"] < max(self.acs_samples, 1)
        self._segments = seg[keep] if keep.any() else seg[:1]
        self._supply = self.f["acs/supply"][:]
        self._offsets = self.f["acs/offsets"][:]
        self._ina_t: np.ndarray | None = None

    def _datasets(self):
        out = []
        self.f.visititems(lambda _, o: out.append(o) if isinstance(o, h5py.Dataset) else None)
        return out

    def seconds(self, t_ns) -> np.ndarray | float:
        return (np.asarray(t_ns, dtype=np.int64) - self.t_start_ns) * 1e-9

    @property
    def duration_s(self) -> float:
        """To the newest data: raw samples, or the 100 ms overview (with
        capture modes, raw samples exist only inside the captures)."""
        raw_end = 0.0
        if len(self._segments) and self.acs_samples:
            seg = self._segments[-1]
            n = self.acs_samples - int(seg["first_sample"])
            raw_end = float(self.seconds(int(seg["t0_ns"]) + n * int(seg["dt_ns"])))
        ov_end = self.f["overview/acs/L3"].shape[0] * F.LEVEL_NS[2] * 1e-9
        return max(raw_end, ov_end)

    def captures(self) -> list[tuple[float, float, float, str]]:
        """(start, end, trigger) in seconds and the description of each capture."""
        c = self.f["captures"][:]
        return [(float(self.seconds(r["start_ns"])), float(self.seconds(r["end_ns"])),
                 float(self.seconds(r["trigger_ns"])), r["description"].decode("utf-8", "replace"))
                for r in c]

    # ------------------------------------------------------------ ACS724
    def acs_raw(self, t0: float, t1: float) -> tuple[np.ndarray, np.ndarray]:
        """ACS724 samples in [t0, t1] (seconds): times and amps (float32)."""
        segs = self._segments
        ts, vs = [], []
        lo_ns = self.t_start_ns + int(t0 * 1e9)
        hi_ns = self.t_start_ns + int(math.ceil(t1 * 1e9))
        budget = MAX_RAW
        for k, seg in enumerate(segs):
            first, s_t0, dt = int(seg["first_sample"]), int(seg["t0_ns"]), int(seg["dt_ns"])
            end = int(segs[k + 1]["first_sample"]) if k + 1 < len(segs) else self.acs_samples
            seg_end_ns = s_t0 + (end - first) * dt
            if seg_end_ns < lo_ns or s_t0 > hi_ns:
                continue
            i0 = first + max(0, (lo_ns - s_t0) // dt)
            i1 = min(end, first + (hi_ns - s_t0) // dt + 1)
            i1 = min(i1, i0 + budget)
            if i1 <= i0:
                continue
            raw = self.f["acs/raw"][i0:i1]
            idx = np.arange(i0, i1, dtype=np.int64)
            ts.append(self.seconds(s_t0 + (idx - first) * dt))
            vs.append(self._acs_amps(raw, idx))
            budget -= i1 - i0
        if not ts:
            return np.empty(0), np.empty(0, np.float32)
        return np.concatenate(ts), np.concatenate(vs)

    def _acs_amps(self, raw: np.ndarray, idx: np.ndarray) -> np.ndarray:
        a = self.acs
        k = np.ones(len(raw))
        if a.ratiometric and len(self._supply):
            sup = self._supply["supply_raw"][
                np.clip(np.searchsorted(self._supply["first_sample"], idx, side="right") - 1, 0, None)]
            vs = sup / a.full_scale * a.vref_V / a.supply_divider
            ok = (sup != 0xFFFF) & (vs > 4.0) & (vs < 6.0)
            k = np.where(ok, vs / 5.0, 1.0)
        v_out = raw.astype(np.float64) * (a.vref_V / a.full_scale / a.divider)
        amps = (v_out - a.zero_V * k) / (a.sens_V_per_A * k)
        if len(self._offsets):
            t_ns = self._sample_ns(idx)
            off = self._offsets["offset_A"][
                np.clip(np.searchsorted(self._offsets["t_ns"], t_ns, side="right") - 1, 0, None)]
            amps = amps - off
        return amps.astype(np.float32)

    def _sample_ns(self, idx: np.ndarray) -> np.ndarray:
        segs = self._segments
        k = np.clip(np.searchsorted(segs["first_sample"], idx, side="right") - 1, 0, None)
        return segs["t0_ns"][k].astype(np.int64) + (idx - segs["first_sample"][k].astype(np.int64)) \
            * segs["dt_ns"][k].astype(np.int64)

    # -------------------------------------------------------------- INA3221
    def ina_times(self) -> np.ndarray:
        if self._ina_t is None:
            self._ina_t = self.f["ina/samples"]["t_ns"]
        return self._ina_t

    def ina_records(self, t0: float, t1: float) -> tuple[np.ndarray, np.ndarray]:
        """INA3221 records in [t0, t1]: absolute t_ns and INA_RECORD array."""
        t = self.ina_times()
        lo = np.searchsorted(t, self.t_start_ns + int(t0 * 1e9), side="left")
        hi = np.searchsorted(t, self.t_start_ns + int(math.ceil(t1 * 1e9)), side="right")
        rows = self.f["ina/samples"][lo:hi]
        rec = np.zeros(len(rows), dtype=INA_RECORD)
        for name in ("ch", "range", "flags", "cycle", "shunt", "bus"):
            rec[name] = rows[name]
        return rows["t_ns"], rec

    def ina_joined(self, t0: float, t1: float):
        """The joined INA3221 trace in [t0, t1]: (seconds, amps, volts)."""
        t_ns, rec = self.ina_records(t0, t1)
        j = self.ina.join(t_ns, rec)
        return self.seconds(j.t_ns), j.amps, j.vdut

    # ---------------------------------------------------------------- windows
    def _level_for(self, source: str, t0: float, t1: float, bins: int) -> int | None:
        """Coarsest overview level whose bins fit inside one display bin."""
        per_bin_ns = (t1 - t0) * 1e9 / max(bins, 1)
        levels = F.ACS_LEVELS if source == "acs" else F.INA_LEVELS
        best = None
        for lv in levels:
            if F.LEVEL_NS[lv - 1] <= per_bin_ns and self.f[f"overview/{source}/L{lv}"].shape[0]:
                best = lv
        return best

    def _overview(self, source: str, lv: int, t0: float, t1: float, bins: int) -> Window | None:
        ds = self.f[f"overview/{source}/L{lv}"]
        w = F.LEVEL_NS[lv - 1] * 1e-9
        i0 = max(0, int(math.floor(t0 / w)))
        i1 = min(ds.shape[0], int(math.ceil(t1 / w)) + 1)
        if i1 <= i0:
            return None
        rows = ds[i0:i1].astype(np.float64)
        t_rows = (np.arange(i0, i1) + 0.5) * w
        sel = (t_rows >= t0) & (t_rows <= t1)
        return _reduce(t_rows[sel], rows[sel], t0, t1, bins)

    def _finest(self, source: str) -> int | None:
        levels = F.ACS_LEVELS if source == "acs" else F.INA_LEVELS
        return next((lv for lv in levels if self.f[f"overview/{source}/L{lv}"].shape[0]), None)

    def acs_window(self, t0: float, t1: float, bins: int) -> Window | None:
        lv = self._level_for("acs", t0, t1, bins)
        if lv is not None:
            return self._overview("acs", lv, t0, t1, bins)
        t, v = self.acs_raw(t0, t1)
        if not len(t):        # no raw samples here (outside the captures): the finest overview
            lv = self._finest("acs")
            return self._overview("acs", lv, t0, t1, bins) if lv else None
        return _reduce(t, np.column_stack([v, v, v]), t0, t1, bins)

    def ina_window(self, t0: float, t1: float, bins: int) -> Window | None:
        return self._ina_like("ina", t0, t1, bins)

    def vdut_window(self, t0: float, t1: float, bins: int) -> Window | None:
        return self._ina_like("vdut", t0, t1, bins)

    def _ina_like(self, source: str, t0: float, t1: float, bins: int) -> Window | None:
        lv = self._level_for("ina", t0, t1, bins)
        if lv is not None:
            return self._overview(source, lv, t0, t1, bins)
        t, a, v = self.ina_joined(t0, t1)
        if not len(t):
            lv = self._finest("ina")
            return self._overview(source, lv, t0, t1, bins) if lv else None
        x = a if source == "ina" else v
        return _reduce(t, np.column_stack([x, x, x]), t0, t1, bins)

    @property
    def rate_hz(self) -> float:
        s = self._sensor("acs724")
        return float(s.get("rate_hz", 100_000)) if s else 100_000.0

    def fused_window(self, t0: float, t1: float, bins: int, acs: Window | None = None,
                     ina: Window | None = None) -> Window | None:
        """The fused trace (core/fusion.py) over [t0, t1]: from the raw samples
        when there are at most FUSE_RAW_MAX of them, otherwise each bin's ACS724
        envelope moved onto the INA3221 mean (interpolated over bins without a
        reading). `acs` / `ina`: windows already read for the same span."""
        acs = acs if acs is not None else self.acs_window(t0, t1, bins)
        if acs is None or not self.ina_present:
            return acs
        if (t1 - t0) * self.rate_hz <= FUSE_RAW_MAX:
            t, a = self.acs_raw(t0, t1)
            if len(t):
                return _reduce(t, np.column_stack([*[self.fuse_raw(t, a, t0, t1)] * 3]), t0, t1, bins)
        ina = ina if ina is not None else self.ina_window(t0, t1, bins)
        if ina is None:
            return acs
        ok = np.isfinite(ina.vmean)
        if not ok.any():
            return acs
        im = np.interp(acs.t, ina.t[ok], ina.vmean[ok])
        lo, hi, mean = fusion.fuse_bins(acs.vmin, acs.vmax, acs.vmean, im)
        return Window(acs.t, lo.astype(np.float32), hi.astype(np.float32),
                      mean.astype(np.float32), acs.t_end)

    def fuse_raw(self, t: np.ndarray, a: np.ndarray, t0: float, t1: float) -> np.ndarray:
        """Fused current at raw ACS724 sample times t (seconds) in [t0, t1]."""
        if not self.ina_present:
            return a
        ti, ii, _ = self.ina_joined(t0 - 0.01, t1 + 0.01)
        return fusion.fuse(t, a, ti, ii, self.ina.window_s / 2, self.ina.cycle_s)

    def stats(self, t0: float, t1: float) -> WindowStats:
        """Mean, extremes, charge and energy over [t0, t1]."""
        t0, t1 = max(t0, 0.0), min(t1, self.duration_s)
        span = max(t1 - t0, 0.0)
        bins = 4000
        acs = self.acs_window(t0, t1, bins) if span > 0 else None
        ina = self.ina_window(t0, t1, bins) if span > 0 and self.ina_present else None
        v = self.vdut_window(t0, t1, bins) if ina is not None else None
        nan = float("nan")
        src = ina if ina is not None and np.isfinite(ina.vmean).any() else acs
        if src is None:
            return WindowStats(span, nan, nan, nan, nan, nan, nan, "")
        mean = float(np.nanmean(src.vmean))
        mn = float(np.nanmin(src.vmin))
        peak = float(np.nanmax(acs.vmax)) if acs is not None else nan
        energy = v_mean = nan
        if v is not None and np.isfinite(v.vmean).any():
            v_mean = float(np.nanmean(v.vmean))
            common = np.intersect1d(src.t, v.t)
            if len(common):
                i = np.isin(src.t, common)
                k = np.isin(v.t, common)
                energy = float(np.nanmean(src.vmean[i] * v.vmean[k])) * span
        return WindowStats(span, mean, mn, peak, mean * span, energy, v_mean,
                           "INA3221" if src is ina else "ACS724")

    # --------------------------------------------------------------- timeline
    def events(self) -> list[Event]:
        e = self.f["events"][:]
        return [Event(int(r["t_ns"]), int(r["kind"]), int(r["a"]), int(r["b"]), int(r["value"]))
                for r in e]

    def uart_lines(self) -> list[UartLine]:
        lines = self.f["uart/lines"][:]
        text = self.f["uart/text"][:].tobytes()
        return [UartLine(int(r["t_ns"]),
                         text[int(r["offset"]):int(r["offset"]) + int(r["length"])]
                         .decode("utf-8", errors="replace"), int(r["flags"]))
                for r in lines]

    def stats_1s(self) -> np.ndarray:
        return self.f["stats/1s"][:]

    def timeline(self, rules=None):
        """A DeviceSession-like object with the recording's events replayed:
        range history, DUT power marks, markers, LTC4150 ticks, the serial log
        with UART rules (the app's present rules, if given, else the
        recorded ones) and the Events list. The lanes and the log panes take
        it in place of a live session."""
        from ezpp.core.uartlog import RuleSet
        from ezpp.device.session import DeviceSession

        tl = DeviceSession(transport=None)
        tl._t_origin_ns = self.t_start_ns
        tl._apply_descriptor(self.descriptor)
        st = self.settings
        if rules is None and st.get("rules") is not None:
            rules = RuleSet.from_json(json.dumps(st["rules"]))
        if rules is not None:
            tl.rules = rules
        names = st.get("marker_names")
        if names:
            tl.marker_names = [str(x) for x in names][:4]
        tl.marker_mask = int(st.get("marker_mask") or 0)
        tl.uart_on = bool(st.get("uart_on"))
        if st.get("range") in ("LOW", "MID", "HIGH"):
            from ezpp.protocol import RANGE_NAMES
            tl.range_history.append((float("-inf"), RANGE_NAMES.index(st["range"])))
        tl.streaming = True
        for ev in self.events():
            tl._event(ev)
        for ln in self.uart_lines():
            tl._uart_line(ln)
        # Unusable INA3221 cycles: those measured across a range switch
        if self.ina_present:
            fl = self.f["ina/samples"]["flags"]
            bad = (fl & InaFlag.RANGE_SWITCH) != 0
            if bad.any():
                t = self.ina_times()[bad]
                tl.invalid_marks.extend(np.unique(self.seconds(t).round(4)).tolist())
        return tl
