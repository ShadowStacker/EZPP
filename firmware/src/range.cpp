#include "range.h"

#include <Arduino.h>

#include "config.h"
#include "events.h"
#include "timebase.h"

namespace range {
namespace {
volatile uint8_t g_range = ezpp::kRangeHigh;
volatile bool g_auto = false;
volatile int64_t g_switch_ns = 0;
volatile uint32_t g_switches = 0;

void apply(ezpp::Range r) {
  // Going up in range (more bypass) must be fast, so turn bypasses on first;
  // going down, turn them off in the opposite order. Either way the current
  // path never opens.
  if (ezpp::range_bypass_lo(r)) digitalWriteFast(cfg::kPinBypassLo, HIGH);
  if (ezpp::range_bypass_mid(r)) digitalWriteFast(cfg::kPinBypassMid, HIGH);
  if (!ezpp::range_bypass_mid(r)) digitalWriteFast(cfg::kPinBypassMid, LOW);
  if (!ezpp::range_bypass_lo(r)) digitalWriteFast(cfg::kPinBypassLo, LOW);
}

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
  pinMode(cfg::kPinBypassLo, OUTPUT);
  pinMode(cfg::kPinBypassMid, OUTPUT);
  apply(static_cast<ezpp::Range>(g_range));
  g_switch_ns = timebase::now_ns();
}

ezpp::Range current() { return static_cast<ezpp::Range>(g_range); }

void switch_to(ezpp::Range r) {
  const uint32_t pm = irq_save();
  const uint8_t old = g_range;
  if (r == old) {
    irq_restore(pm);
    return;
  }
  apply(r);
  const int64_t t = timebase::now_ns();
  g_switch_ns = t;
  g_range = r;
  g_switches = g_switches + 1;
  irq_restore(pm);
  events::push(ezpp::kEvRange, r, old, g_auto ? 1 : 0, t);
}

void set(ezpp::Range r) {
  g_auto = false;
  switch_to(r);
}

void set_auto(bool on) { g_auto = on; }
bool is_auto() { return g_auto; }

int64_t last_switch_ns() {
  const uint32_t pm = irq_save();
  const int64_t t = g_switch_ns;
  irq_restore(pm);
  return t;
}

uint32_t switch_count() { return g_switches; }

}  // namespace range
