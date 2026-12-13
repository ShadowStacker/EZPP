// SIM ON (milestone 5): plays the simulated node's script (ezpp::sim_activity)
// in step with the test waveform: marker edges and log lines.
#pragma once
#include <stdint.h>

namespace simact {
void start(int64_t origin_ns);  // origin: the ACS724 stream's first sample
void stop();
void service();                 // main loop
}  // namespace simact
