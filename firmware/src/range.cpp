#include "range.h"

#include <Arduino.h>

#include "config.h"
#include "stream.h"
#include "timebase.h"

namespace range {
namespace {
ezpp::Range g_range = ezpp::kRangeHigh;
int64_t g_switch_ns = 0;

void apply(ezpp::Range r) {
  // Going up in range (more bypass) must be fast, so turn bypasses on first;
  // going down, turn them off in the opposite order. Either way the current
  // path never opens.
  if (ezpp::range_bypass_lo(r)) digitalWriteFast(cfg::kPinBypassLo, HIGH);
  if (ezpp::range_bypass_mid(r)) digitalWriteFast(cfg::kPinBypassMid, HIGH);
  if (!ezpp::range_bypass_mid(r)) digitalWriteFast(cfg::kPinBypassMid, LOW);
  if (!ezpp::range_bypass_lo(r)) digitalWriteFast(cfg::kPinBypassLo, LOW);
}
}  // namespace

void begin() {
  pinMode(cfg::kPinBypassLo, OUTPUT);
  pinMode(cfg::kPinBypassMid, OUTPUT);
  apply(g_range);
  g_switch_ns = timebase::now_ns();
}

ezpp::Range current() { return g_range; }

void set(ezpp::Range r) {
  if (r == g_range) return;
  const ezpp::Range old = g_range;
  apply(r);
  g_switch_ns = timebase::now_ns();
  g_range = r;
  stream::event(ezpp::kEvRange, r, old, 0);
}

int64_t last_switch_ns() { return g_switch_ns; }

}  // namespace range
