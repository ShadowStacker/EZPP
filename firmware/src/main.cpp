// EZPP — Easy Power Profiler firmware for Teensy 4.0.
// Milestones 1–3: command port, binary data stream, ACS724 fast path,
// INA3221 precise path, range switching with auto-ranging, DUT power switch.
// Protocol: docs/spec.md

#include <Arduino.h>

#include "acs_sampler.h"
#include "commands.h"
#include "dut_power.h"
#include "ina_reader.h"
#include "range.h"
#include "stream.h"
#include "timebase.h"

void setup() {
  timebase::begin();
  dut::begin();  // the DUT gets power as soon as the firmware runs
  commands::begin();
  stream::begin();
  acs::begin();
  range::begin();
  ina::begin();  // no INA3221 fitted is fine: the ACS path still works
  pinMode(LED_BUILTIN, OUTPUT);
}

void loop() {
  timebase::now_ns();  // keeps the 64-bit clock extended across counter wraps
  commands::poll();
  stream::poll();
  dut::service();
  // Heartbeat LED: slow blink idle, fast blink streaming.
  const uint32_t period = stream::active() ? 200 : 1000;
  digitalWriteFast(LED_BUILTIN, (millis() % period) < period / 2);
}
