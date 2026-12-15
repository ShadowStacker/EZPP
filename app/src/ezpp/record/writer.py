"""Recorder: writes one recording file while streaming (docs/spec.md §6).

The session's reader thread hands every decoded packet to the recorder
(cheap: a queue). A writer thread appends them to the file once a second,
with the overview pyramid and the 1-second statistics, and flushes. The file
is in HDF5's single-writer / multiple-reader (SWMR) mode, so it can be read
while it grows, and everything up to the last flush survives a crash.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import queue
import threading
import time
from dataclasses import dataclass

import h5py
import numpy as np

from ezpp import __version__
from ezpp.protocol import AcsBlock, Event, InaBlock, UartLine

from . import format as F
from .overview import Overview, Stats1s

FLUSH_S = 1.0


class ChunkWriter:
    """Appends to a compressed dataset in whole chunks only (see format.py);
    the rest waits in memory until the chunk is full or the file closes."""

    def __init__(self, ds) -> None:
        self.ds = ds
        self.n = ds.chunks[0]
        self.buf: np.ndarray | None = None

    def add(self, arr: np.ndarray) -> None:
        arr = np.asarray(arr, dtype=self.ds.dtype)
        self.buf = arr if self.buf is None or not len(self.buf) else np.concatenate([self.buf, arr])
        full = len(self.buf) // self.n * self.n
        if full:
            _append(self.ds, self.buf[:full])
            self.buf = self.buf[full:]

    def close(self) -> None:
        if self.buf is not None and len(self.buf):
            _append(self.ds, self.buf)
        self.buf = None


@dataclass
class RecordingInfo:
    path: str
    seconds: float = 0.0
    bytes: int = 0
    acs_samples: int = 0
    ina_records: int = 0
    events: int = 0
    uart_lines: int = 0
    segments: int = 0
    captures: int = 0


def _table(g: h5py.Group, name: str, dtype, cols: int | None = None, comp: dict | None = None):
    shape = (0,) if cols is None else (0, cols)
    maxshape = (None,) if cols is None else (None, cols)
    chunks = (F.TABLE_CHUNK,) if cols is None else (F.TABLE_CHUNK, cols)
    return g.create_dataset(name, shape=shape, maxshape=maxshape, dtype=dtype, chunks=chunks,
                            **(comp or {}))


def _append(ds, arr) -> None:
    arr = np.asarray(arr, dtype=ds.dtype)
    if not len(arr):
        return
    n = ds.shape[0]
    ds.resize((n + len(arr),) + ds.shape[1:])
    ds[n:] = arr


class Recorder:
    def __init__(self, path: str, descriptor: dict, calibration: dict | None = None,
                 settings: dict | None = None, dut_name: str = "", notes: str = "",
                 acs_offset_A: float = 0.0, raw: str = "all", fine_overview: bool = True,
                 decide_delay_s: float = 0.0) -> None:
        """raw: "all", or "windows" to keep raw samples only inside capture
        windows (add_window); fine_overview: write the 1 ms / 10 ms overview
        levels (off for multi-day run-downs); decide_delay_s: how long raw data
        waits for a window that may still open around it (the pre-trigger)."""
        self.path = str(path)
        self._meta = {
            "descriptor": json.dumps(descriptor), "calibration": json.dumps(calibration or {}),
            "settings": json.dumps(settings or {}), "dut_name": dut_name, "notes": notes,
        }
        sensors = {s.get("id"): s for s in descriptor.get("sensors", [])}
        self._ina_present = bool(sensors.get("ina3221", {}).get("present", False))
        self._acs_rate = float(sensors.get("acs724", {}).get("rate_hz", 100_000))
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="ezpp-recorder", daemon=True)
        self._stop = threading.Event()
        self._offset0 = acs_offset_A
        self._gated = raw == "windows"
        self._fine = fine_overview
        self._delay_ns = int(decide_delay_s * 1e9)
        self._pending_raw: list = []          # raw items waiting for a decision
        self._windows: list[tuple[int, int]] = []
        self._newest_ns = 0
        self.info = RecordingInfo(self.path)
        self.error: str | None = None
        self.t_start_ns: int | None = None
        self._f: h5py.File | None = None
        self._started = time.monotonic()

    # ------------------------------------------------- called by the session
    def start(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        if os.path.exists(self.path):
            raise FileExistsError(self.path)
        self._thread.start()

    def add_acs(self, block: AcsBlock, amps: np.ndarray) -> None:
        if self._stop.is_set():   # stopping: nothing more goes in
            return
        self._q.put(("acs", block, np.asarray(amps, dtype=np.float32)))

    def add_ina(self, block: InaBlock, joined) -> None:
        if self._stop.is_set():   # stopping: nothing more goes in
            return
        self._q.put(("ina", block, joined))

    def add_event(self, ev: Event) -> None:
        if self._stop.is_set():   # stopping: nothing more goes in
            return
        self._q.put(("event", ev))

    def add_uart(self, line: UartLine, raw: bytes | None = None) -> None:
        if self._stop.is_set():   # stopping: nothing more goes in
            return
        self._q.put(("uart", line, raw))

    def add_window(self, start_ns: int, end_ns: int, trigger_ns: int, description: str) -> None:
        """Keep raw samples in [start_ns, end_ns] (with raw="windows") and list
        the capture in /captures."""
        if self._stop.is_set():   # stopping: nothing more goes in
            return
        self._q.put(("window", int(start_ns), int(end_ns), int(trigger_ns), description))

    def set_acs_offset(self, t_ns: int, offset_A: float) -> None:
        if self._stop.is_set():   # stopping: nothing more goes in
            return
        self._q.put(("offset", int(t_ns), float(offset_A)))

    def stop(self, totals: dict | None = None) -> RecordingInfo:
        """Write what is left, close the file and add the closing attributes."""
        self._totals = totals or {}
        self._stop.set()
        self._thread.join(timeout=30)
        return self.info

    def backlog(self) -> int:
        """Items waiting for the writer (an offline producer can pace itself)."""
        return self._q.qsize()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    # ---------------------------------------------------------- writer side
    def _run(self) -> None:
        pending: list = []
        last = time.monotonic()
        try:
            while True:
                stopping = self._stop.is_set()
                try:
                    pending.append(self._q.get(timeout=0.1))
                    while True:
                        pending.append(self._q.get_nowait())
                except queue.Empty:
                    pass
                if stopping or time.monotonic() - last >= FLUSH_S:
                    if pending:
                        pending = self._write(pending)
                    last = time.monotonic()
                if stopping and self._q.empty():
                    break
            self._close()
        except Exception as e:  # disk full, permissions…: stop, keep what was flushed
            self.error = f"{type(e).__name__}: {e}"
            try:
                if self._f is not None:
                    self._f.close()
            except Exception:
                pass

    def _open(self, t_start_ns: int) -> None:
        self.t_start_ns = int(t_start_ns)
        f = h5py.File(self.path, "w", libver="latest")
        comp = F.compression()
        f.attrs.update(format=F.FORMAT, format_version=F.FORMAT_VERSION, app_version=__version__,
                       created=_dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                       t_start_ns=self.t_start_ns, wall_time_start=time.time(), complete=False)
        meta = f.create_group("meta")
        meta.attrs.update(self._meta)
        acs = f.create_group("acs")
        raw = acs.create_dataset("raw", shape=(0,), maxshape=(None,), dtype="<u2",
                                 chunks=(F.acs_chunk(self._acs_rate),), **comp)
        _table(acs, "segments", F.SEGMENT)
        _table(acs, "supply", F.SUPPLY)
        off = _table(acs, "offsets", F.OFFSET)
        ina = f.create_group("ina").create_dataset(
            "samples", shape=(0,), maxshape=(None,), dtype=F.INA, chunks=(F.INA_CHUNK,), **comp)
        _table(f, "events", F.EVENT)
        uart = f.create_group("uart")
        _table(uart, "lines", F.UART_LINE)
        uart.create_dataset("text", shape=(0,), maxshape=(None,), dtype="u1", chunks=(4096,))
        _table(f, "captures", F.CAPTURE)
        _table(f.create_group("stats"), "1s", F.STATS)
        f.create_dataset("end", shape=(0,), maxshape=(1,), dtype=F.END, chunks=(1,))
        self._raw = ChunkWriter(raw)
        self._ina_w = ChunkWriter(ina)
        self._ina_count = 0
        ov = f.create_group("overview")
        for source, levels in (("acs", F.ACS_LEVELS), ("ina", F.INA_LEVELS),
                               ("vdut", F.INA_LEVELS)):
            g = ov.create_group(source)
            for lv in levels:
                ds = _table(g, f"L{lv}", "<f4", cols=F.OVERVIEW_COLS)
                ds.attrs.update(bin_ns=F.LEVEL_NS[lv - 1], t_start_ns=self.t_start_ns,
                                columns="min,max,mean")
        _append(off, np.array([(self.t_start_ns, self._offset0)], dtype=F.OFFSET))
        f.swmr_mode = True
        self._f = f
        self._ov_acs = {lv: Overview(self.t_start_ns, F.LEVEL_NS[lv - 1]) for lv in F.ACS_LEVELS}
        self._ov_ina = {lv: Overview(self.t_start_ns, F.LEVEL_NS[lv - 1]) for lv in F.INA_LEVELS}
        self._ov_v = {lv: Overview(self.t_start_ns, F.LEVEL_NS[lv - 1]) for lv in F.INA_LEVELS}
        self._stats = Stats1s(self.t_start_ns)
        self._seg_next_t: int | None = None
        self._last_acs_end: int | None = None
        self._seg_dt: int | None = None
        self._supply: int | None = None
        self._samples = 0
        self._text_len = 0

    def _write(self, items: list) -> list:
        if self._f is None:
            first = [it[1].t0_ns for it in items if it[0] == "acs"]
            if not first:
                first = [int(it[2].t_ns[0]) for it in items if it[0] == "ina" and len(it[2])]
            if not first:
                return items          # nothing to anchor the file on yet
            self._open(min(first))
        f = self._f
        acs_t, acs_a = [], []
        ina_t, ina_a, ina_v = [], [], []
        events, lines, offsets, texts = [], [], [], []
        captures = []
        for it in items:
            kind = it[0]
            if kind == "acs":
                b, amps = it[1], it[2]
                n = len(b.samples)
                acs_t.append(b.t0_ns + np.arange(n, dtype=np.int64) * b.dt_ns)
                acs_a.append(amps)
                self._pending_raw.append(("acs", b, b.t0_ns, b.t0_ns + n * b.dt_ns))
                self._newest_ns = max(self._newest_ns, b.t0_ns + n * b.dt_ns)
                self._last_acs_end = b.t0_ns + n * b.dt_ns
            elif kind == "window":
                _, start, end, trig, desc = it
                self._windows.append((start, end))
                captures.append((start, end, trig, desc.encode("utf-8")[:64]))
            elif kind == "ina":
                b, j = it[1], it[2]
                r = b.records
                rec = np.empty(len(r), dtype=F.INA)
                rec["t_ns"] = b.times_ns()
                for name in ("ch", "range", "flags", "cycle", "shunt", "bus"):
                    rec[name] = r[name]
                if len(rec):
                    self._pending_raw.append(("ina", rec, int(rec["t_ns"].min()),
                                              int(rec["t_ns"].max())))
                if len(j):
                    ina_t.append(j.t_ns)
                    ina_a.append(j.amps)
                    ina_v.append(j.vdut)
            elif kind == "event":
                e = it[1]
                events.append((e.t_ns, e.kind, e.a, e.b, e.value))
            elif kind == "uart":
                ln, raw = it[1], it[2]
                data = raw if raw is not None else ln.text.encode("utf-8")
                lines.append((ln.t_ns, ln.flags, self._text_len, len(data)))
                texts.append(np.frombuffer(data, dtype=np.uint8))
                self._text_len += len(data)
            elif kind == "offset":
                offsets.append((it[1], it[2]))

        _append(f["captures"], np.array(captures, dtype=F.CAPTURE))
        self.info.captures += len(captures)
        self._store_raw(final=False)
        if acs_t:
            t = np.concatenate(acs_t)
            a = np.concatenate(acs_a)
            for lv, ov in self._ov_acs.items():
                if self._fine or lv > 2:
                    _append(f[f"overview/acs/L{lv}"], ov.add(t, a))
            if not self._ina_present:
                _append(f["stats/1s"], np.array(self._stats.add(t, a), dtype=F.STATS))
        if ina_t:
            t, a, v = np.concatenate(ina_t), np.concatenate(ina_a), np.concatenate(ina_v)
            order = np.argsort(t, kind="stable")
            t, a, v = t[order], a[order], v[order]
            for lv, ov in self._ov_ina.items():
                if self._fine or lv > 2:
                    _append(f[f"overview/ina/L{lv}"], ov.add(t, a))
            for lv, ov in self._ov_v.items():
                if self._fine or lv > 2:
                    _append(f[f"overview/vdut/L{lv}"], ov.add(t, v))
            if self._ina_present:
                _append(f["stats/1s"], np.array(self._stats.add(t, a, v), dtype=F.STATS))
        _append(f["events"], np.array(events, dtype=F.EVENT))
        _append(f["uart/lines"], np.array(lines, dtype=F.UART_LINE))
        if texts:
            _append(f["uart/text"], np.concatenate(texts))
        _append(f["acs/offsets"], np.array(offsets, dtype=F.OFFSET))
        f.flush()

        i = self.info
        i.acs_samples = self._samples
        i.ina_records = self._ina_count
        i.events = f["events"].shape[0]
        i.uart_lines = f["uart/lines"].shape[0]
        i.segments = f["acs/segments"].shape[0]
        if self._last_acs_end is not None:
            i.seconds = (self._last_acs_end - self.t_start_ns) * 1e-9
        i.bytes = os.path.getsize(self.path)
        return []

    def _store_raw(self, final: bool) -> None:
        """Write (or, gated, drop) the raw items that can be decided: those a
        window opening later could no longer reach."""
        f = self._f
        limit = self._newest_ns - (self._delay_ns if self._gated else 0)
        keep, raws, segs, sups, recs = [], [], [], [], []
        for item in self._pending_raw:
            kind, obj, t0, t1 = item
            if not final and t1 > limit:
                keep.append(item)
                continue
            if self._gated and not any(s <= t1 and t0 <= e for s, e in self._windows):
                continue                       # outside every capture: dropped
            if kind == "acs":
                b = obj
                n = len(b.samples)
                if (self._seg_next_t is None or b.dt_ns != self._seg_dt
                        or abs(b.t0_ns - self._seg_next_t) > b.dt_ns // 2):
                    segs.append((self._samples, b.t0_ns, b.dt_ns))
                sup = 0xFFFF if b.supply_raw is None else b.supply_raw
                if sup != self._supply:
                    sups.append((self._samples, sup))
                    self._supply = sup
                self._seg_next_t = b.t0_ns + n * b.dt_ns
                self._seg_dt = b.dt_ns
                raws.append(b.samples)
                self._samples += n
            else:
                recs.append(obj)
        self._pending_raw = keep
        if raws:
            self._raw.add(np.concatenate(raws))
        _append(f["acs/segments"], np.array(segs, dtype=F.SEGMENT))
        _append(f["acs/supply"], np.array(sups, dtype=F.SUPPLY))
        if recs:
            r = np.concatenate(recs)
            self._ina_w.add(r)
            self._ina_count += len(r)
        # Windows that ended long ago no longer matter
        self._windows = [(s, e) for s, e in self._windows if e >= limit - self._delay_ns] \
            if not final else self._windows

    def _close(self) -> None:
        f = self._f
        if f is None:
            return
        self._store_raw(final=True)
        self._raw.close()
        self._ina_w.close()
        for name, ovs in (("acs", self._ov_acs), ("ina", self._ov_ina), ("vdut", self._ov_v)):
            for lv, ov in ovs.items():
                if self._fine or lv > 2:
                    _append(f[f"overview/{name}/L{lv}"], ov.flush())
        _append(f["stats/1s"], np.array(self._stats.flush(), dtype=F.STATS))
        tot = getattr(self, "_totals", {})
        end = dict(t_end_ns=self._last_acs_end or self.t_start_ns, duration_s=self.info.seconds,
                   wall_time_end=time.time())
        _append(f["end"], np.array([(end["t_end_ns"], end["duration_s"], end["wall_time_end"],
                                     int(tot.get("packets_lost", 0)), int(tot.get("ina_invalid", 0)),
                                     self.info.captures,
                                     str(tot.get("stop_reason", "")).encode("utf-8")[:64])],
                                   dtype=F.END))
        f.flush()
        f.close()
        self._f = None
        # The same as root attributes, for convenience; not possible while
        # another program (or a viewer) has the file open, and not needed.
        try:
            with h5py.File(self.path, "r+") as g:
                g.attrs.update(complete=True, **end)
                for k, v in tot.items():
                    g.attrs[k] = v
        except OSError:
            pass
        self.info.bytes = os.path.getsize(self.path)
