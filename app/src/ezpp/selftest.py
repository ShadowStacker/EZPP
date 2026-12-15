"""`ezpp --self-test REPORT.txt`: checks that a build works end to end
without hardware: simulator, live data, fusion, recording (HDF5 with the
LZ4 filter), reading back and exporting. Writes a report and returns 0 if
all is well. Used by CI on the Windows .exe, where there is no console."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import traceback


def run(report_path: str) -> int:
    lines: list[str] = []
    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= bool(cond)
        lines.append(f"{'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")

    try:
        import h5py
        import numpy as np

        from ezpp import __version__
        from ezpp.device.session import DeviceSession
        from ezpp.device.simulator import SimTransport
        from ezpp.record.export import Exporter
        from ezpp.record.reader import Recording

        lines.append(f"EZPP {__version__} · Python {sys.version.split()[0]} · h5py {h5py.__version__}"
                     f" · HDF5 {h5py.version.hdf5_version} · frozen={getattr(sys, 'frozen', False)}")
        d = tempfile.mkdtemp(prefix="ezpp-selftest-")
        path = os.path.join(d, "selftest.h5")
        s = DeviceSession(SimTransport())
        s.connect()
        s.set_uart(True)
        s.start_recording(path, "self-test")
        time.sleep(2.2)
        s.stop_stream()
        s.close()
        check("simulator streamed", s.samples > 100_000, f"{s.samples} samples")
        _, f = s.fused_buffer.latest(2.0)
        check("fusion", len(f) > 100_000 and np.isfinite(f).all())
        with Recording(path) as r:
            check("recording complete", r.complete, f"{os.path.getsize(path) / 1e6:.2f} MB")
            t, a = r.acs_raw(0.5, 1.0)
            check("LZ4 raw data readable", len(t) > 40_000, f"{len(t)} samples")
            st = r.stats(0.0, 2.0)
            check("statistics", 0.001 < st.mean_A < 0.1, f"mean {st.mean_A * 1e3:.2f} mA")
            files = Exporter(r).csv(os.path.join(d, "selftest.csv"), 0.0, 1.0)
            check("CSV export", os.path.getsize(files[0]) > 10_000)
    except Exception:
        ok = False
        lines.append("FAIL  exception:\n" + traceback.format_exc())
    lines.append("RESULT " + ("OK" if ok else "FAILED"))
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return 0 if ok else 1
