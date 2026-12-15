"""INA3221 raw → amps / volts, and joining the three ranges into one trace.

See docs/spec.md §2.3 (INA_BLOCK) and §4 (conversion and range joining).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ezpp.protocol import INA_RECORD, InaFlag

N_RANGES = 3


@dataclass
class InaChannel:
    ch: int
    shunt_ohm: float
    ranges: tuple[int, ...]   # ranges in which this shunt carries the current
    # Calibration (ezpp.core.calibration): amps = raw_amps · gain − offset_A
    gain: float = 1.0
    offset_A: float = 0.0


def _default_channels() -> dict[int, InaChannel]:
    return {
        1: InaChannel(1, 0.1, (0, 1, 2)),
        2: InaChannel(2, 1.0, (0, 1)),
        3: InaChannel(3, 10.0, (0,)),
    }


@dataclass
class Joined:
    """One value per INA3221 conversion cycle."""
    t_ns: np.ndarray      # int64, device time
    amps: np.ndarray      # float64, NaN where no channel was usable
    ch: np.ndarray        # uint8, channel used (0 = none)
    range: np.ndarray     # uint8
    vdut: np.ndarray      # float64 volts, NaN if not measured

    def __len__(self) -> int:
        return len(self.t_ns)


@dataclass
class InaConversion:
    channels: dict[int, InaChannel] = field(default_factory=_default_channels)
    shunt_lsb_V: float = 40e-6
    bus_lsb_V: float = 8e-3
    vdut_ch: int = 3
    present: bool = False
    cycle_s: float = 2.184e-3
    vbus_gain: float = 1.0       # calibration of the DUT voltage
    window_s: float = 588e-6     # one channel's conversion window (what one reading spans)

    @classmethod
    def from_descriptor(cls, sensor: dict) -> "InaConversion":
        chans = {
            int(c["ch"]): InaChannel(int(c["ch"]), float(c["shunt_ohm"]),
                                     tuple(int(r) for r in c.get("ranges", ())))
            for c in sensor.get("channels", [])
        } or _default_channels()
        return cls(
            channels=chans,
            shunt_lsb_V=float(sensor.get("shunt_lsb_V", 40e-6)),
            bus_lsb_V=float(sensor.get("bus_lsb_V", 8e-3)),
            vdut_ch=int(sensor.get("vdut_ch", 3)),
            present=bool(sensor.get("present", False)),
            cycle_s=float(sensor.get("cycle_us", 2184)) * 1e-6,
            window_s=float(sensor.get("window_us", 588)) * 1e-6,
        )

    # ------------------------------------------------------------ tables
    def _tables(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Lookup arrays indexed by channel number (0…255)."""
        ohm = np.full(256, np.nan)
        gain = np.ones(256)
        off = np.zeros(256)
        in_circuit = np.zeros((256, N_RANGES), dtype=bool)
        for c in self.channels.values():
            ohm[c.ch] = c.shunt_ohm
            gain[c.ch] = c.gain
            off[c.ch] = c.offset_A
            for r in c.ranges:
                if 0 <= r < N_RANGES:
                    in_circuit[c.ch, r] = True
        return ohm, gain, off, in_circuit

    # -------------------------------------------------------- conversion
    def channel_amps(self, recs: np.ndarray) -> np.ndarray:
        """Current through each record's own shunt, in amps (float64)."""
        ohm, gain, off, _ = self._tables()
        ch = recs["ch"]
        raw_A = recs["shunt"].astype(np.float64) * self.shunt_lsb_V / ohm[ch]
        return raw_A * gain[ch] - off[ch]

    def bus_volts(self, recs: np.ndarray) -> np.ndarray:
        v = recs["bus"].astype(np.float64) * (self.bus_lsb_V * self.vbus_gain)
        return np.where(recs["flags"] & InaFlag.BUS_VALID, v, np.nan)

    def join(self, t_ns: np.ndarray, recs: np.ndarray) -> Joined:
        """Pick, for every cycle, the finest valid channel that is in circuit."""
        n = len(recs)
        if n == 0:
            e = np.empty(0)
            return Joined(e.astype(np.int64), e, e.astype(np.uint8), e.astype(np.uint8), e)
        recs = np.asarray(recs, dtype=INA_RECORD)
        ohm, _, _, in_circuit = self._tables()
        ch = recs["ch"]
        rng = np.minimum(recs["range"], N_RANGES - 1)

        # Group records into cycles: a new cycle starts where the counter changes.
        new = np.ones(n, dtype=bool)
        new[1:] = recs["cycle"][1:] != recs["cycle"][:-1]
        gid = np.cumsum(new) - 1
        n_groups = int(gid[-1]) + 1
        starts = np.flatnonzero(new)

        usable = in_circuit[ch, rng] & ((recs["flags"] & InaFlag.VALID) != 0)
        score = np.where(usable, np.nan_to_num(ohm[ch], nan=-1.0), -1.0)
        order = np.lexsort((-score, gid))         # by cycle, best channel first
        first = np.ones(n, dtype=bool)
        first[1:] = gid[order][1:] != gid[order][:-1]
        best = order[first]                       # one record index per cycle

        amps_all = self.channel_amps(recs)
        ok = score[best] > 0
        amps = np.where(ok, amps_all[best], np.nan)
        t = np.where(ok, t_ns[best], t_ns[starts])
        used = np.where(ok, ch[best], 0).astype(np.uint8)

        vdut = np.full(n_groups, np.nan)
        vm = ch == self.vdut_ch
        vdut[gid[vm]] = self.bus_volts(recs[vm])
        return Joined(t.astype(np.int64), amps, used, rng[starts].astype(np.uint8), vdut)
