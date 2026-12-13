"""The recording file layout (docs/spec.md §6, format 1.0): names, types,
overview levels and compression. Writer and reader both use this."""

from __future__ import annotations

import numpy as np

FORMAT = "ezpp"
FORMAT_VERSION = "1.0"
SUFFIX = ".h5"

# Overview pyramid: bin widths, L1 … L5 = 1 ms … 10 s. Narrower views read
# the raw samples (at 1 ms per screen pixel that is at most a few 100 000).
LEVEL_NS = (1_000_000, 10_000_000, 100_000_000, 1_000_000_000, 10_000_000_000)
ACS_LEVELS = (1, 2, 3, 4, 5)
INA_LEVELS = (2, 3, 4, 5)        # INA3221 current and DUT voltage: it converts every ~2 ms,
                                 # so 1 ms bins would be mostly empty
OVERVIEW_COLS = 3                # min, max, mean (float32, amps)

# Compressed datasets (/acs/raw, /ina/samples) are written in whole chunks
# only: rewriting a growing compressed chunk at every flush would leave the
# old copies as holes in the file. A crash loses at most the chunk being
# filled, so /acs/raw's chunk is about a second of samples.
INA_CHUNK = 4096                 # records, about 3 s
TABLE_CHUNK = 1024               # uncompressed tables: written in place


def acs_chunk(rate_hz: float) -> int:
    """Samples per /acs/raw chunk: about one second, a power of two."""
    n = 1 << max(0, int(np.ceil(np.log2(max(rate_hz, 1)))))
    return int(min(max(n, 1 << 14), 1 << 18))

SEGMENT = np.dtype([("first_sample", "<u8"), ("t0_ns", "<i8"), ("dt_ns", "<u4")])
SUPPLY = np.dtype([("first_sample", "<u8"), ("supply_raw", "<u2")])   # 0xFFFF = not measured
OFFSET = np.dtype([("t_ns", "<i8"), ("offset_A", "<f8")])            # the app's Zero
INA = np.dtype([("t_ns", "<i8"), ("ch", "u1"), ("range", "u1"), ("flags", "u1"), ("cycle", "u1"),
                ("shunt", "<i2"), ("bus", "<i2")])
EVENT = np.dtype([("t_ns", "<i8"), ("kind", "u1"), ("a", "u1"), ("b", "<u2"), ("value", "<i4")])
UART_LINE = np.dtype([("t_ns", "<i8"), ("flags", "u1"), ("offset", "<u8"), ("length", "<u4")])
CAPTURE = np.dtype([("start_ns", "<i8"), ("end_ns", "<i8"), ("trigger_ns", "<i8"),
                    ("description", "S64")])
# One row, appended when the recording is closed properly (a table, not
# attributes: attributes cannot change in SWMR mode, and reopening the file to
# write them fails while a viewer has it open).
END = np.dtype([("t_end_ns", "<i8"), ("duration_s", "<f8"), ("wall_time_end", "<f8"),
                ("packets_lost", "<i8"), ("ina_invalid", "<i8"), ("captures", "<i8"),
                ("stop_reason", "S64")])
STATS = np.dtype([("t_ns", "<i8"), ("mean", "<f8"), ("min", "<f8"), ("max", "<f8"),
                  ("charge_C", "<f8"), ("energy_J", "<f8"), ("v_mean", "<f8")])


def load_hdf5plugin():
    """hdf5plugin registers the LZ4 filter (and others) with HDF5 when it is
    imported. The Windows build ships only LZ4; hdf5plugin's complaints about
    the rest are silenced. None if it is not installed."""
    import logging
    log = logging.getLogger("hdf5plugin")
    level = log.level
    log.setLevel(logging.CRITICAL + 1)
    try:
        import hdf5plugin
        return hdf5plugin
    except ImportError:  # pragma: no cover
        return None
    finally:
        log.setLevel(level)


def compression() -> dict:
    """LZ4 through hdf5plugin; gzip level 1 if it is not installed."""
    h = load_hdf5plugin()
    return dict(h.LZ4()) if h is not None else {"compression": "gzip", "compression_opts": 1}
