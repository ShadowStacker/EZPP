// Synthetic LoRa-mesh-node current waveform, for testing without sensors.
// The PC app's simulator (app/src/ezpp/device/simulator.py) uses the same
// profile, so both produce comparable data.
#pragma once
#include <stddef.h>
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
// The same for a given current (e.g. the waveform with the DUT switched off).
uint16_t sim_acs_raw_for(float amps, uint32_t* rng);
// Current of the waveform at sample `index` of a stream at `rate_hz`.
float sim_current_at(uint64_t index, uint32_t rate_hz);

constexpr uint32_t kSimCycleMs = 4000;

// Precise path: what the INA3221 reads for a given current and range.
// A shunt that is in circuit drops I·R, limited by its Schottky clamp; a
// bypassed shunt sees only the bypass FET's share. Bus voltages are taken at
// each shunt's downstream side, as the INA3221 measures them.
struct SimInaModel {
  float shunt_ohm[3] = {0.1f, 1.0f, 10.0f};
  float clamp_V[3] = {0.0f, 0.30f, 0.35f};  // 0 = no clamp diode
  float bypass_ohm = 0.06f;                 // AO3401 on-resistance
  float upstream_ohm = 0.05f;               // LTC4150 sense resistor
  float supply_V = 4.0f;                    // DUT supply (e.g. a Li-ion cell)
};

// Fills shunt[3] (40 µV counts, clipped like the ADC) and bus[3] (8 mV
// counts), with about ±1 count of noise.
void sim_ina(const SimInaModel& m, float amps, uint8_t range, uint32_t* rng, int16_t shunt[3],
             int16_t bus[3]);

}  // namespace ezpp

namespace ezpp {

// What the simulated node "does" during each 4 s cycle, besides drawing
// current: its marker pins (M0 high while transmitting, M1 while receiving,
// M2 during the BLE spikes) and the lines it prints, Meshtastic style. The
// times line up with sim_current_A(). The app's simulator uses the same script.
enum SimActKind : uint8_t { kSimActMarker = 0, kSimActLine = 1 };
enum SimLine : uint8_t {
  kSimLineWake = 0, kSimLineSend, kSimLineStartTx, kSimLineTxDone, kSimLineRx, kSimLineSleep,
};
struct SimActivity {
  uint16_t ms;    // time in the cycle
  uint8_t kind;   // SimActKind
  uint8_t arg;    // marker index, or SimLine
  uint8_t level;  // markers: new level
};
size_t sim_activity_count();
const SimActivity& sim_activity(size_t i);  // sorted by ms

// Formats line `which` of cycle number `cycle`, printed at `uptime_ms` (device
// time). Returns the length (without the NUL), like snprintf.
size_t sim_log_line(uint8_t which, uint64_t cycle, uint64_t uptime_ms, char* out, size_t cap);

}  // namespace ezpp
