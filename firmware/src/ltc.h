// LTC4150 coulomb counter (milestone 5): every INT pulse is a fixed amount of
// charge (docs/spec.md §4). Each tick becomes an EVENT LTC_TICK with the time
// it happened; counts restart with each stream.
#pragma once
#include <stdint.h>

#include "ltc4150.h"

namespace ltc {
void begin();
void reset();                   // stream start: counts back to 0
ezpp::LtcCounts counts();
double coulombs_per_tick();
// SIM ON: ticks come from the simulated current instead of the pins.
void set_sim(bool on);
// From the ACS interrupt: true when a tick is due; then call sim_tick(t).
bool sim_add(float amps, float dt_s);
void sim_tick(int64_t t_ns);
}  // namespace ltc
