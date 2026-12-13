#include "simwave.h"

namespace ezpp {

float sim_current_A(uint32_t p) {
  if ((p >= 119 && p < 122) || (p >= 821 && p < 824) || (p >= 951 && p < 954)) return 8.5e-3f;
  if (p < 180) return 12e-6f;
  if (p < 200) return 3e-3f;
  if (p < 216) return 9e-3f;
  if (p < 446) return 122e-3f;
  if (p < 470) return 9e-3f;
  if (p < 700) return 6.1e-3f;
  return 12e-6f;
}

uint16_t sim_acs_raw(uint64_t index, uint32_t rate_hz, uint32_t* rng) {
  // Position in the 4 s cycle, in permille.
  const uint64_t cycle = static_cast<uint64_t>(rate_hz) * kSimCycleMs / 1000;
  const uint32_t pos = cycle ? static_cast<uint32_t>((index % cycle) * 1000 / cycle) : 0;
  float amps = sim_current_A(pos);

  // Noise: sum of two uniform values (triangular), ±7 mA peak, σ ≈ 2.9 mA,
  // similar to a real ACS724 at full bandwidth.
  *rng = *rng * 1664525u + 1013904223u;
  const float u1 = static_cast<float>(*rng >> 8) / 16777216.0f;
  *rng = *rng * 1664525u + 1013904223u;
  const float u2 = static_cast<float>(*rng >> 8) / 16777216.0f;
  amps += (u1 + u2 - 1.0f) * 0.007f;

  // ACS724-05AB: 2.5 V at 0 A, 0.4 V/A; ×2/3 divider; 12-bit ADC at 3.3 V.
  constexpr float kCountsPerVolt = 4095.0f / 3.3f;
  constexpr float kDivider = 2.0f / 3.0f;
  const float volts = (2.5f + 0.4f * amps) * kDivider;

  float counts = volts * kCountsPerVolt + 0.5f;
  if (counts < 0) counts = 0;
  if (counts > 4095) counts = 4095;
  return static_cast<uint16_t>(counts);
}

}  // namespace ezpp
