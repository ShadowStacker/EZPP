"""ACS724 raw-count → amps conversion (docs/spec.md §4)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class AcsConversion:
    adc_bits: int = 12
    vref_V: float = 3.3
    divider: float = 2 / 3
    sens_V_per_A: float = 0.400
    zero_V: float = 2.5
    ratiometric: bool = True
    supply_divider: float = 0.5
    # Software zero offset in amps, set by the "Zero" button, on top of the
    # calibration (zero_V, sens_V_per_A come from ezpp.core.calibration).
    offset_A: float = 0.0

    @classmethod
    def from_descriptor(cls, sensor: dict) -> "AcsConversion":
        return cls(
            adc_bits=int(sensor.get("adc_bits", 12)),
            vref_V=float(sensor.get("vref_V", 3.3)),
            divider=float(sensor.get("divider", 2 / 3)),
            sens_V_per_A=float(sensor.get("sens_V_per_A", 0.4)),
            zero_V=float(sensor.get("zero_V", 2.5)),
            ratiometric=bool(sensor.get("ratiometric", True)),
            supply_divider=float(sensor.get("supply_divider", 0.5)),
        )

    @property
    def full_scale(self) -> int:
        return (1 << self.adc_bits) - 1

    def supply_volts(self, supply_raw: int | None) -> float | None:
        if supply_raw is None:
            return None
        return supply_raw / self.full_scale * self.vref_V / self.supply_divider

    def to_amps(self, raw: np.ndarray, supply_raw: int | None = None) -> np.ndarray:
        """Convert raw ADC counts to amps (float32)."""
        k = 1.0
        if self.ratiometric:
            vs = self.supply_volts(supply_raw)
            if vs is not None and 4.0 < vs < 6.0:  # ignore nonsense readings
                k = vs / 5.0
        scale = self.vref_V / self.full_scale / self.divider
        v_out = raw.astype(np.float32) * np.float32(scale)
        amps = (v_out - np.float32(self.zero_V * k)) / np.float32(self.sens_V_per_A * k)
        return amps - np.float32(self.offset_A)

    @property
    def amps_per_count(self) -> float:
        return self.vref_V / self.full_scale / self.divider / self.sens_V_per_A
