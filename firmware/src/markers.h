// Marker inputs M0–M3 (milestone 5): DUT GPIOs whose every edge becomes an
// EVENT MARKER with the time it happened (docs/spec.md §2.3).
#pragma once
#include <stdint.h>

namespace markers {
constexpr uint8_t kCount = 4;
void begin();                      // all inputs off
void set_enabled(uint8_t mask);    // bit i = Mi; newly enabled inputs report their level
uint8_t enabled();
int level(uint8_t i);              // 0 / 1, or -1 if the input is off
void reset();                      // stream start: edge counts to 0, report levels
// SIM ON: the simulated node drives the markers instead of the pins.
void set_sim(bool on);
void sim_edge(uint8_t i, uint8_t level, int64_t t_ns);
// Main loop: switches off an input that fires implausibly often (floating?)
// and reports it. Returns the index, or -1.
int service();
}  // namespace markers
