#include "simwave.h"

#include <stdio.h>

#include "ina3221.h"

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

namespace {
// Uniform noise in [-1, 1), from a 32-bit LCG.
float noise_pm1(uint32_t* rng) {
  *rng = *rng * 1664525u + 1013904223u;
  return static_cast<float>(*rng >> 8) / 8388608.0f - 1.0f;
}
int16_t round_clip(float x, float lo, float hi) {
  x = x < lo ? lo : (x > hi ? hi : x);
  return static_cast<int16_t>(x >= 0 ? x + 0.5f : x - 0.5f);
}
}  // namespace

void sim_ina(const SimInaModel& m, float amps, uint8_t range, uint32_t* rng, int16_t shunt[3],
             int16_t bus[3]) {
  float v_node = m.supply_V - amps * m.upstream_ohm;
  for (uint8_t i = 0; i < 3; ++i) {
    const float r = m.shunt_ohm[i];
    float v;
    if (channel_in_circuit(static_cast<uint8_t>(i + 1), static_cast<Range>(range))) {
      v = amps * r;
      if (m.clamp_V[i] > 0 && v > m.clamp_V[i]) v = m.clamp_V[i];
    } else {
      v = amps * (r * m.bypass_ohm / (r + m.bypass_ohm));
    }
    v_node -= v;
    shunt[i] = round_clip(v / ina3221::kShuntLsbV + 0.5f * (noise_pm1(rng) + noise_pm1(rng)),
                          ina3221::kShuntRawMin, ina3221::kShuntRawMax);
    bus[i] = round_clip(v_node / ina3221::kBusLsbV, 0, 4095);
  }
}

float sim_current_at(uint64_t index, uint32_t rate_hz) {
  const uint64_t cycle = static_cast<uint64_t>(rate_hz) * kSimCycleMs / 1000;
  const uint32_t pos = cycle ? static_cast<uint32_t>((index % cycle) * 1000 / cycle) : 0;
  return sim_current_A(pos);
}

uint16_t sim_acs_raw(uint64_t index, uint32_t rate_hz, uint32_t* rng) {
  return sim_acs_raw_for(sim_current_at(index, rate_hz), rng);
}

uint16_t sim_acs_raw_for(float amps, uint32_t* rng) {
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

namespace ezpp {
namespace {
// BLE spikes: permille 119, 821, 951 (+3) → ms ×4. TX 216–446 ‰, RX 470–700 ‰.
const SimActivity kActs[] = {
    {476, kSimActMarker, 2, 1},          {488, kSimActMarker, 2, 0},
    {720, kSimActLine, kSimLineWake, 0}, {800, kSimActLine, kSimLineSend, 0},
    {864, kSimActMarker, 0, 1},          {864, kSimActLine, kSimLineStartTx, 0},
    {1784, kSimActMarker, 0, 0},         {1784, kSimActLine, kSimLineTxDone, 0},
    {1880, kSimActMarker, 1, 1},         {2796, kSimActLine, kSimLineRx, 0},
    {2800, kSimActMarker, 1, 0},         {2804, kSimActLine, kSimLineSleep, 0},
    {3284, kSimActMarker, 2, 1},         {3296, kSimActMarker, 2, 0},
    {3804, kSimActMarker, 2, 1},         {3816, kSimActMarker, 2, 0},
};
}  // namespace

size_t sim_activity_count() { return sizeof kActs / sizeof kActs[0]; }
const SimActivity& sim_activity(size_t i) { return kActs[i]; }

size_t sim_log_line(uint8_t which, uint64_t cycle, uint64_t uptime_ms, char* out, size_t cap) {
  const uint32_t id = static_cast<uint32_t>(cycle) * 2654435761u ^ 0x3f2a9c11u;
  const unsigned long s = static_cast<unsigned long>(uptime_ms / 1000);
  char head[40];
  snprintf(head, sizeof head, "%02lu:%02lu:%02lu %lu", (s / 3600) % 24, (s / 60) % 60, s % 60, s);
  const unsigned long idl = id;
  int n = 0;
  switch (which) {
    case kSimLineWake:
      n = snprintf(out, cap, "DEBUG | %s [Power] Wake from light sleep (timer)", head);
      break;
    case kSimLineSend:
      n = snprintf(out, cap, "DEBUG | %s [Router] Sending packet id=0x%08lx to=^all hop_lim=3", head, idl);
      break;
    case kSimLineStartTx:
      n = snprintf(out, cap, "DEBUG | %s [RadioIf] Started Tx (id=0x%08lx len=48)", head, idl);
      break;
    case kSimLineTxDone:
      n = snprintf(out, cap, "DEBUG | %s [RadioIf] Completed sending (id=0x%08lx)", head, idl);
      break;
    case kSimLineRx:
      n = snprintf(out, cap,
                   "INFO  | %s [RadioIf] Lora RX (id=0x%08lx from=!a3f2c1d0 hop_lim=2 rssi=-%lu)",
                   head, static_cast<unsigned long>(id ^ 0x5a5a5a5au),
                   static_cast<unsigned long>(90 + cycle % 15));
      break;
    case kSimLineSleep:
      n = snprintf(out, cap, "DEBUG | %s [Power] Entering light sleep for 1916 ms", head);
      break;
    default:
      n = snprintf(out, cap, "?");
  }
  if (n < 0) return 0;
  return static_cast<size_t>(n) < cap ? static_cast<size_t>(n) : cap - 1;
}

}  // namespace ezpp
