// ACS724 fast path: hardware-timer-triggered ADC sampling into a ring of
// sample blocks. One interrupt per sample stores the value; the main loop
// turns full blocks into ACS_BLOCK packets.
#pragma once
#include <stdint.h>

#include "config.h"
#include "ringbuf.h"

struct AcsBlock {
  uint64_t first_index;  // sample number since stream start
  uint16_t n;
  uint16_t supply_raw;
  uint16_t s[cfg::kAcsBlockSamples];
};

namespace acs {
using Ring = ezpp::SpscRing<AcsBlock, cfg::kAcsRingBlocks>;

void begin();
bool start(uint32_t rate_hz, uint8_t avg, bool simulate);  // false if the timer would not start
void stop();
bool running();

Ring& ring();
uint32_t actual_rate_hz();   // what the hardware timer really runs at
int64_t start_ns();          // device time of sample 0
uint32_t overruns();         // blocks lost because the ring was full

// Main loop: refresh the 5 V supply reading (slow, ADC2).
void poll_supply();
uint16_t last_supply_raw();

// SIM mode only: an extra constant load added to the simulated waveform
// (to try out auto-ranging and the overcurrent cut-off without hardware).
void set_sim_load_A(float amps);
// SIM:WAVE OFF: only the constant load, no node waveform (for calibrating).
void set_sim_wave(bool on);
bool sim_wave();
float sim_load_A();
}  // namespace acs
