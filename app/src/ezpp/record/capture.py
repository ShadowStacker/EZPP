"""Capture modes (docs/spec.md §6.1): what a recording keeps, and when it stops.

- continuous: everything, until stopped.
- triggered: a window around each trigger (pre / post), like an oscilloscope.
  The trigger is a device trigger (current, marker input, external input),
  a UART rule or the DUT being switched on, optionally followed by a second
  condition ("AND THEN within 500 ms the UART rule tx-start matches"). Hold-off
  and re-arm (normal: every match; single: the first only).
- interval: `length_s` of full-rate data every `every_s`.
- rundown: battery run-down: 1-second statistics (and the coarse overview)
  for days, until the DUT voltage falls below a cut-off; full-rate data only
  in windows around triggers, if a trigger is set.

Outside the windows only the raw samples are dropped: the 1-second statistics,
the overview, events and the serial log are kept throughout, so charge
totals have no gaps. Stop conditions (the first one wins): duration, number of
captures, charge used, DUT voltage, a UART rule, free disk space.

"AND THEN within" accepts the second condition from THEN_BEFORE_S before the
first one to `then_s` after it, in whichever order the two arrive: a DUT
often logs "Started Tx" a moment before the current rises, and the log line
and the trigger travel separately.

CaptureController runs in the session's reader thread and is told about
everything that arrives; it hands capture windows to the Recorder.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass, field

import numpy as np

MODES = ("continuous", "triggered", "interval", "rundown")
THEN_BEFORE_S = 0.05
DEVICE_SOURCES = ("CURRENT", "MARKER", "EXT")
APP_SOURCES = ("UART", "DUT_ON")


@dataclass
class CaptureConfig:
    mode: str = "continuous"
    # Trigger (triggered; optional for rundown)
    source: str = "CURRENT"        # CURRENT, MARKER, EXT (device); UART, DUT_ON (app); "" = none
    cond: str = "RISE"             # RISE, FALL, LONGER, SHORTER (device sources)
    level_mA: float = 50.0
    hyst_mA: float = 5.0
    time_us: int = 1000            # LONGER / SHORTER
    marker: int = 0
    rule: str = ""                 # source UART: the rule that triggers
    then_rule: str = ""            # AND THEN within then_s: this UART rule matches
    then_s: float = 0.5
    pre_s: float = 0.2
    post_s: float = 2.0
    holdoff_s: float = 1.0
    single: bool = False
    # Interval
    length_s: float = 10.0
    every_s: float = 900.0
    # Stop when (0 / "" = not used)
    stop_after_s: float = 0.0
    stop_captures: int = 0
    stop_charge_mAh: float = 0.0
    stop_vdut_V: float = 0.0
    stop_rule: str = ""
    stop_disk_GB: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> CaptureConfig:
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in known})

    @property
    def gated(self) -> bool:
        """Raw data only inside capture windows."""
        return self.mode in ("triggered", "interval", "rundown")

    @property
    def device_trigger(self) -> bool:
        return self.mode in ("triggered", "rundown") and self.source in DEVICE_SOURCES

    @property
    def has_trigger(self) -> bool:
        return self.mode in ("triggered", "rundown") and bool(self.source)

    @property
    def decide_delay_s(self) -> float:
        """How long raw data must wait before it is known to be outside every window."""
        return self.pre_s + (self.then_s if self.then_rule else 0.0) + 0.5

    def trigger_commands(self) -> list[str]:
        """Device commands for a device trigger (the app does hold-off and
        re-arm, so a candidate that fails "AND THEN" does not use it up)."""
        src = f"MARKER {self.marker}" if self.source == "MARKER" else self.source
        return [f"TRIG:SRC {src}", f"TRIG:COND {self.cond}", f"TRIG:LEVEL {self.level_mA:g}",
                f"TRIG:HYST {self.hyst_mA:g}", f"TRIG:TIME {int(self.time_us)}",
                "TRIG:HOLDOFF 0", "TRIG:MODE NORMAL", "TRIG:ARM"]

    def describe_trigger(self) -> str:
        if self.source == "CURRENT":
            what = {"RISE": f"I > {self.level_mA:g} mA ↑", "FALL": f"I < {self.level_mA:g} mA ↓",
                    "LONGER": f"I > {self.level_mA:g} mA for > {self.time_us / 1e3:g} ms",
                    "SHORTER": f"pulse > {self.level_mA:g} mA shorter than {self.time_us / 1e3:g} ms"}
            text = what.get(self.cond, "current")
        elif self.source == "MARKER":
            text = f"M{self.marker} {'↑' if self.cond != 'FALL' else '↓'}"
        elif self.source == "EXT":
            text = f"external input {'↑' if self.cond != 'FALL' else '↓'}"
        elif self.source == "UART":
            text = f"UART {self.rule}"
        elif self.source == "DUT_ON":
            text = "DUT power on"
        else:
            text = "none"
        if self.then_rule:
            text += f" → {self.then_rule} within {self.then_s * 1e3:g} ms"
        return text

    def summary(self) -> str:
        """One sentence for the dialog: what this capture will do."""
        stops = []
        if self.stop_after_s:
            stops.append(f"{_dur(self.stop_after_s)} pass")
        if self.stop_captures:
            stops.append(f"{self.stop_captures} captures")
        if self.stop_charge_mAh:
            stops.append(f"{self.stop_charge_mAh:g} mAh used")
        if self.stop_vdut_V:
            stops.append(f"V_DUT < {self.stop_vdut_V:g} V")
        if self.stop_rule:
            stops.append(f"UART {self.stop_rule}")
        if self.stop_disk_GB:
            stops.append(f"disk < {self.stop_disk_GB:g} GB")
        until = " until " + " or ".join(stops) if stops else " until stopped"
        if self.mode == "continuous":
            return "Record everything at full rate" + until + "."
        if self.mode == "triggered":
            rearm = "once" if self.single else f"re-arming after {_dur(self.holdoff_s)}"
            return (f"Wait for {self.describe_trigger()}, then save {_dur(self.pre_s)} before to "
                    f"{_dur(self.post_s)} after, {rearm}" + until + ", with 1-second "
                    "statistics throughout.")
        if self.mode == "interval":
            return (f"Save {_dur(self.length_s)} at full rate every {_dur(self.every_s)}, with "
                    "1-second statistics in between" + until + ".")
        bursts = f", plus full-rate bursts around {self.describe_trigger()}" if self.has_trigger else ""
        return "Log 1-second statistics" + bursts + until + "."


def _dur(s: float) -> str:
    if s >= 3600 and s % 3600 == 0:
        return f"{s / 3600:g} h"
    if s >= 60 and s % 60 == 0:
        return f"{s / 60:g} min"
    if s >= 1:
        return f"{s:g} s"
    return f"{s * 1e3:g} ms"


PRESETS: dict[str, CaptureConfig] = {
    "TX burst": CaptureConfig(mode="triggered", source="CURRENT", cond="RISE", level_mA=50,
                              then_rule="tx-start", then_s=0.5, pre_s=0.2, post_s=2.0,
                              holdoff_s=1.0, stop_after_s=7200),
    "Boot sequence": CaptureConfig(mode="triggered", source="DUT_ON", pre_s=0.05, post_s=5.0,
                                   holdoff_s=1.0),
    "Brown-out hunt": CaptureConfig(mode="triggered", source="UART", rule="fault", pre_s=2.0,
                                    post_s=1.0, holdoff_s=5.0),
    "Overnight sleep audit": CaptureConfig(mode="interval", length_s=10, every_s=900,
                                           stop_after_s=12 * 3600),
    "Battery run-down": CaptureConfig(mode="rundown", source="", stop_vdut_V=3.3,
                                      stop_after_s=14 * 86400),
}


@dataclass
class CaptureState:
    captures: int = 0
    last_trigger_ns: int | None = None
    open_until_ns: int = -1           # end of the latest window
    stopped: str = ""                 # why it stopped ("" while running)
    windows: list = field(default_factory=list)


class CaptureController:
    """Decides capture windows and when to stop; see the module docstring."""

    def __init__(self, cfg: CaptureConfig, recorder, folder: str = ".", charge_C=None) -> None:
        self.cfg = cfg
        self.rec = recorder
        self.folder = folder
        self.charge_C = charge_C          # callable: charge used since the start, coulombs
        self.state = CaptureState()
        self._t0: int | None = None
        self._candidates: list[int] = []     # first conditions waiting for "AND THEN"
        self._then_hits: list[int] = []      # recent matches of the second condition
        self._next_interval: int | None = None
        self._disk_checked = 0
        self._low_v_since: int | None = None

    # ------------------------------------------------------------ triggers
    def _candidate_trigger(self, t_ns: int) -> None:
        if self.state.stopped:
            return
        c = self.cfg
        if not c.then_rule:
            self._confirm(t_ns)
        elif any(t_ns - THEN_BEFORE_S * 1e9 <= h <= t_ns + c.then_s * 1e9 for h in self._then_hits):
            self._confirm(t_ns)
        else:
            self._candidates.append(t_ns)

    def _confirm(self, t_ns: int) -> None:
        c, st = self.cfg, self.state
        if st.stopped or (c.single and st.captures >= 1):
            return
        if st.last_trigger_ns is not None and t_ns - st.last_trigger_ns < c.holdoff_s * 1e9:
            return
        st.last_trigger_ns = t_ns
        self._window(t_ns - int(c.pre_s * 1e9), t_ns + int(c.post_s * 1e9), t_ns,
                     c.describe_trigger())

    def _window(self, start: int, end: int, trig: int, desc: str) -> None:
        st = self.state
        st.captures += 1
        st.open_until_ns = max(st.open_until_ns, end)
        st.windows.append((start, end, trig, desc))
        self.rec.add_window(start, end, trig, f"#{st.captures} {desc}"[:63])

    def on_device_trigger(self, t_ns: int) -> None:
        if self.cfg.device_trigger:
            self._candidate_trigger(t_ns)

    def on_rule(self, rule: str, t_ns: int) -> None:
        c = self.cfg
        if c.stop_rule and rule == c.stop_rule:
            self._stop(f"UART rule {rule} matched", t_ns)
        if c.has_trigger and c.source == "UART" and rule == c.rule:
            self._candidate_trigger(t_ns)
        if c.then_rule and rule == c.then_rule:
            match = [k for k in self._candidates
                     if k - THEN_BEFORE_S * 1e9 <= t_ns <= k + c.then_s * 1e9]
            if match:
                self._confirm(match[0])
                self._candidates = [k for k in self._candidates if k > match[0]]
            self._then_hits = [*self._then_hits[-20:], t_ns]

    def on_dut_power(self, on: bool, t_ns: int) -> None:
        if on and self.cfg.has_trigger and self.cfg.source == "DUT_ON":
            self._candidate_trigger(t_ns)

    # ---------------------------------------------------------------- time
    def on_time(self, t_ns: int) -> None:
        """Called with the end of every ACS724 block: schedules and stops."""
        c, st = self.cfg, self.state
        if self._t0 is None:
            self._t0 = t_ns
            self._next_interval = t_ns
        # first conditions whose second condition never came
        self._candidates = [k for k in self._candidates if t_ns - k <= c.then_s * 1e9 + 1e9]
        if c.mode == "interval" and not st.stopped and t_ns >= self._next_interval:
            start = self._next_interval
            self._window(start, start + int(c.length_s * 1e9), start,
                         f"interval {_dur(c.length_s)}")
            self._next_interval += int(c.every_s * 1e9)
        if c.stop_after_s and t_ns - self._t0 >= c.stop_after_s * 1e9:
            self._stop(f"{_dur(c.stop_after_s)} passed", t_ns)
        if c.stop_captures and st.captures >= c.stop_captures and t_ns >= st.open_until_ns:
            self._stop(f"{st.captures} captures", t_ns)
        if c.single and c.mode == "triggered" and st.captures >= 1 and t_ns >= st.open_until_ns:
            self._stop("single capture done", t_ns)
        if c.stop_charge_mAh and self.charge_C is not None and \
                self.charge_C() / 3.6 >= c.stop_charge_mAh:
            self._stop(f"{c.stop_charge_mAh:g} mAh used", t_ns)
        if c.stop_disk_GB and t_ns - self._disk_checked > 10e9:
            self._disk_checked = t_ns
            try:
                free = shutil.disk_usage(self.folder).free / 1e9
            except OSError:
                free = float("inf")
            if free < c.stop_disk_GB:
                self._stop(f"less than {c.stop_disk_GB:g} GB free", t_ns)

    def on_vdut(self, t_ns: np.ndarray, volts: np.ndarray) -> None:
        """DUT voltage below the cut-off for a whole second stops the run."""
        c = self.cfg
        if not c.stop_vdut_V or not len(volts):
            return
        ok = np.isfinite(volts)
        if not ok.any():
            return
        v = float(np.mean(volts[ok]))
        t = int(np.asarray(t_ns)[ok][-1])
        if v < c.stop_vdut_V:
            if self._low_v_since is None:
                self._low_v_since = t
            elif t - self._low_v_since >= 1e9:
                self._stop(f"V_DUT {v:.3f} V < {c.stop_vdut_V:g} V", t)
        else:
            self._low_v_since = None

    def _stop(self, why: str, t_ns: int) -> None:
        if not self.state.stopped:
            self.state.stopped = why

    @property
    def finished(self) -> bool:
        """Stopped, and no window is still being filled."""
        return bool(self.state.stopped)

    def settings_json(self) -> str:
        return json.dumps(self.cfg.to_dict())


def preset(name: str) -> CaptureConfig:
    """A copy of a preset, to change freely."""
    return CaptureConfig.from_dict(PRESETS[name].to_dict())
