#include "timebase.h"

#include <Arduino.h>

namespace timebase {
namespace {
uint32_t g_last = 0;
uint64_t g_high = 0;  // accumulated wraps, in cycles

inline uint32_t irq_save() {
  uint32_t primask;
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  __disable_irq();
  return primask;
}
inline void irq_restore(uint32_t primask) {
  if (!(primask & 1)) __enable_irq();
}
}  // namespace

void begin() {
  // The Teensy 4 core already enables DWT->CYCCNT; make sure anyway.
  ARM_DEMCR |= ARM_DEMCR_TRCENA;
  ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
  g_last = ARM_DWT_CYCCNT;
  g_high = 0;
}

int64_t ticks_to_ns(uint64_t n, uint32_t hz) {
  return static_cast<int64_t>((n / hz) * 1000000000ull + ((n % hz) * 1000000000ull) / hz);
}

int64_t now_ns() {
  const uint32_t pm = irq_save();
  const uint32_t c = ARM_DWT_CYCCNT;
  if (c < g_last) g_high += 0x100000000ull;
  g_last = c;
  const uint64_t cycles = g_high + c;
  irq_restore(pm);
  return ticks_to_ns(cycles, F_CPU_ACTUAL);
}

}  // namespace timebase
