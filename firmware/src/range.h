// Measurement range: drives the two bypass FETs (docs/spec.md §3, RANGE).
#pragma once
#include <stdint.h>

#include "ina3221.h"

namespace range {
void begin();                    // starts in HIGH, manual: lowest voltage drop for the DUT
ezpp::Range current();           // safe from interrupts
// Manual choice (RANGE LOW/MID/HIGH): turns auto-ranging off.
void set(ezpp::Range r);
void set_auto(bool on);
bool is_auto();
// Switches now and queues EVENT RANGE. Safe from interrupts; used by the
// auto-ranger's fast (interrupt) and precise (main loop) paths.
void switch_to(ezpp::Range r);
int64_t last_switch_ns();
uint32_t switch_count();
}  // namespace range
