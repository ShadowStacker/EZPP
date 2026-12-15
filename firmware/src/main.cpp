// EZPP — Easy Power Profiler firmware for Teensy 4.0.
// Milestones 1–5: command port, binary data stream, ACS724 fast path,
// INA3221 precise path, range switching with auto-ranging, DUT power switch,
// LTC4150 coulomb counter, marker inputs, DUT serial-log capture,
// calibration in EEPROM, device triggers.
// Protocol: docs/spec.md

#include <Arduino.h>

#include "acs_sampler.h"
#include "cal_store.h"
#include "config.h"
#include "commands.h"
#include "dut_power.h"
#include "dut_uart.h"
#include "ina_reader.h"
#include "ltc.h"
#include "markers.h"
#include "range.h"
#include "sim_activity.h"
#include "stream.h"
#include "timebase.h"
#include "triggers.h"

void setup() {
  timebase::begin();
  dut::begin();  // the DUT gets power as soon as the firmware runs
  commands::begin();
  stream::begin();
  acs::begin();
  range::begin();
  ina::begin();  // no INA3221 fitted is fine: the ACS path still works
  cal::begin();
  trigger::begin();
  ltc::begin();
  markers::begin();
  dut_uart::begin();
  pinMode(LED_BUILTIN, OUTPUT);
}

void loop() {
  timebase::now_ns();  // keeps the 64-bit clock extended across counter wraps
  commands::poll();
  dut_uart::service();
  simact::service();
  stream::poll();
  dut::service();
  trigger::service();
  const int noisy = markers::service();
  if (noisy >= 0) {
    char msg[96];
    snprintf(msg, sizeof msg, "marker M%d switched off: over %lu edges/s (input not connected?)",
             noisy, static_cast<unsigned long>(cfg::kMarkerMaxEdgesPerSec));
    stream::error(104, msg);
  }
  // Heartbeat LED: slow blink idle, fast blink streaming.
  const uint32_t period = stream::active() ? 200 : 1000;
  digitalWriteFast(LED_BUILTIN, (millis() % period) < period / 2);
}
