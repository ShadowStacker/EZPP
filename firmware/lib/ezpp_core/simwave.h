// Synthetic LoRa-mesh-node current waveform, for testing without sensors.
// The PC app's simulator (app/src/ezpp/device/simulator.py) uses the same
// profile, so both produce comparable data.
#pragma once
#include <stdint.h>

namespace ezpp {

// One 4-second cycle: sleep 12 µA, BLE spikes 8.5 mA, wake 3 mA,
// LoRa TX 122 mA (0.92 s), RX window 6.1 mA (0.92 s).
// pos_permille: position in the cycle, 0 … 999.
float sim_current_A(uint32_t pos_permille);

// Raw 12-bit ADC count the ACS724 path (400 mV/A, ×2/3 divider, 3.3 V ref)
// would produce for sample `index` at `rate_hz`, including a little noise.
// `rng` is caller-owned state for the noise generator.
uint16_t sim_acs_raw(uint64_t index, uint32_t rate_hz, uint32_t* rng);

constexpr uint32_t kSimCycleMs = 4000;

}  // namespace ezpp
