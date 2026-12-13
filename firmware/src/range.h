// Measurement range: drives the two bypass FETs (docs/spec.md §3, RANGE).
#pragma once
#include <stdint.h>

#include "ina3221.h"

namespace range {
void begin();                    // starts in HIGH: lowest voltage drop for the DUT
ezpp::Range current();
// Switches range, remembers when, and reports EVENT RANGE if streaming.
void set(ezpp::Range r);
int64_t last_switch_ns();        // device time of the most recent switch
}  // namespace range
