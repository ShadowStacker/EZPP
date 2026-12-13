// EZPP — Easy Power Profiler firmware for Teensy 4.0.
// Milestones 1–2: command port, binary data stream, ACS724 fast path.
// Protocol: docs/spec.md

#include <Arduino.h>

#include "acs_sampler.h"
#include "commands.h"
#include "stream.h"
#include "timebase.h"

void setup() {
  timebase::begin();
  commands::begin();
  stream::begin();
  acs::begin();
  pinMode(LED_BUILTIN, OUTPUT);
}

void loop() {
  timebase::now_ns();  // keeps the 64-bit clock extended across counter wraps
  commands::poll();
  stream::poll();
  // Heartbeat LED: slow blink idle, fast blink streaming.
  const uint32_t period = stream::active() ? 200 : 1000;
  digitalWriteFast(LED_BUILTIN, (millis() % period) < period / 2);
}
