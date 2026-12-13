// DUT power switch on pin 6 (P-FET, last in the current path), with an
// overcurrent cut-off driven by the ACS724 fast path (docs/spec.md §3, DUT:…).
#pragma once
#include <stdint.h>

namespace dut {
void begin();                   // DUT powered on at boot
bool on();                      // safe from interrupts
void set(bool on);              // main loop; switching on clears a fault
void cycle(uint32_t off_ms);    // off now, back on after off_ms
void service();                 // main loop: finishes a power cycle
// Called from the ACS interrupt when the current passed the limit.
void trip_overcurrent(int32_t milliamps);
bool fault();
int32_t fault_milliamps();
uint32_t limit_mA();
void set_limit_mA(uint32_t ma);
}  // namespace dut
