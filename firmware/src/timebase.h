// 64-bit device clock in nanoseconds since boot, from the ARM cycle counter.
#pragma once
#include <stdint.h>

namespace timebase {
void begin();
// Must run at least every ~7 s (the 32-bit cycle counter wraps at 600 MHz);
// now_ns() calls it, and the main loop calls now_ns() continuously.
int64_t now_ns();
// Exact integer conversion: n * 1e9 / hz, without 64-bit overflow.
int64_t ticks_to_ns(uint64_t n, uint32_t hz);
}  // namespace timebase
