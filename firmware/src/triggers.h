// Device triggers (milestone 8, docs/spec.md §3.3): a condition on the
// ACS724 current, a marker input or the external trigger input, checked
// sample by sample. Each trigger becomes an EVENT TRIGGER with the time of
// the event and a pulse on the trigger output (pin 8), for other
// instruments. The app decides what to capture around it.
#pragma once
#include <stdint.h>

#include "trigger.h"  // lib/ezpp_core (TrigSource, TrigCond, TriggerDetector)

namespace trigger {
struct Settings {
  uint8_t source = ezpp::kTrigOff;
  uint8_t marker = 0;          // for MARKER
  uint8_t cond = ezpp::kTrigRise;
  uint8_t mode = ezpp::kTrigNormal;
  float level_A = 0.050f;      // CURRENT only
  float hyst_A = 0.005f;
  uint32_t time_us = 1000;     // LONGER / SHORTER
  uint32_t holdoff_ms = 0;
};
void begin();
Settings& settings();
void apply();                  // after changing settings(); keeps the armed state
void arm(bool on);
bool armed();
uint32_t count();
void force();                  // TRIG:FORCE
// Stream start / stop: the current is checked against the ACS724 samples.
void start(int64_t acs_start_ns, uint32_t rate_hz);
void stop();
// Hooks
void on_current(float amps, uint64_t sample_index);    // ACS interrupt
bool wants_current();
void on_digital(uint8_t source, uint8_t index, uint8_t level, int64_t t_ns);
void service();                // main loop
}  // namespace trigger
