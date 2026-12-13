#include "markers.h"

#include <Arduino.h>

#include "config.h"
#include "events.h"
#include "protocol.h"
#include "timebase.h"
#include "triggers.h"

namespace markers {
namespace {
volatile uint8_t g_mask = 0;
volatile uint8_t g_level[kCount] = {0};
volatile uint32_t g_edges[kCount] = {0};   // since stream start; EVENT value
volatile uint32_t g_window[kCount] = {0};  // edges in the current second
volatile bool g_sim = false;
uint32_t g_window_ms = 0;

inline uint32_t irq_save() {
  uint32_t primask;
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  __disable_irq();
  return primask;
}
inline void irq_restore(uint32_t primask) {
  if (!(primask & 1)) __enable_irq();
}

void push_edge(uint8_t i, uint8_t lvl, int64_t t) {
  g_edges[i] = g_edges[i] + 1;
  g_window[i] = g_window[i] + 1;
  events::push(ezpp::kEvMarker, i, lvl, static_cast<int32_t>(g_edges[i]), t);
  trigger::on_digital(ezpp::kTrigMarker, i, lvl, t);
}

// A level report: same event, edge count unchanged.
void announce(uint8_t i, int64_t t) {
  events::push(ezpp::kEvMarker, i, g_level[i], static_cast<int32_t>(g_edges[i]), t);
}

void on_edge(uint8_t i) {
  const int64_t t = timebase::now_ns();
  if (g_sim || !(g_mask & (1u << i))) return;
  const uint8_t lvl = digitalReadFast(cfg::kPinMarker[i]) ? 1 : 0;
  // Same level as before: the pin went and came back before this interrupt
  // ran (a pulse shorter than ~100 ns). Report the pulse, at this time.
  if (lvl == g_level[i]) push_edge(i, lvl ? 0 : 1, t);
  push_edge(i, lvl, t);
  g_level[i] = lvl;
}

template <uint8_t I>
void isr() {
  on_edge(I);
}
void (*const kIsr[kCount])() = {isr<0>, isr<1>, isr<2>, isr<3>};
}  // namespace

void begin() {
  for (uint8_t i = 0; i < kCount; ++i) pinMode(cfg::kPinMarker[i], INPUT_DISABLE);
}

void set_enabled(uint8_t mask) {
  mask &= (1u << kCount) - 1;
  const int64_t t = timebase::now_ns();
  for (uint8_t i = 0; i < kCount; ++i) {
    const uint8_t bit = 1u << i;
    const uint8_t pin = cfg::kPinMarker[i];
    if ((mask & bit) && !(g_mask & bit)) {
      pinMode(pin, INPUT);  // no pull resistor: draws nothing from the DUT
      const uint32_t pm = irq_save();
      g_level[i] = g_sim ? 0 : (digitalReadFast(pin) ? 1 : 0);
      g_mask = g_mask | bit;
      irq_restore(pm);
      attachInterrupt(digitalPinToInterrupt(pin), kIsr[i], CHANGE);
      announce(i, t);
    } else if (!(mask & bit) && (g_mask & bit)) {
      detachInterrupt(digitalPinToInterrupt(pin));
      g_mask = g_mask & ~bit;
      pinMode(pin, INPUT_DISABLE);
    }
  }
}

uint8_t enabled() { return g_mask; }

int level(uint8_t i) {
  if (i >= kCount || !(g_mask & (1u << i))) return -1;
  return g_sim ? g_level[i] : (digitalReadFast(cfg::kPinMarker[i]) ? 1 : 0);
}

void reset() {
  const int64_t t = timebase::now_ns();
  for (uint8_t i = 0; i < kCount; ++i) {
    const uint32_t pm = irq_save();
    g_edges[i] = 0;
    g_window[i] = 0;
    if (g_mask & (1u << i))
      g_level[i] = g_sim ? 0 : (digitalReadFast(cfg::kPinMarker[i]) ? 1 : 0);
    irq_restore(pm);
    if (g_mask & (1u << i)) announce(i, t);
  }
  g_window_ms = millis();
}

void set_sim(bool on) {
  g_sim = on;
  if (on)
    for (uint8_t i = 0; i < kCount; ++i) g_level[i] = 0;
}

void sim_edge(uint8_t i, uint8_t lvl, int64_t t_ns) {
  if (!g_sim || i >= kCount || !(g_mask & (1u << i)) || g_level[i] == lvl) return;
  g_level[i] = lvl;
  push_edge(i, lvl, t_ns);
}

int service() {
  const uint32_t ms = millis();
  if (ms - g_window_ms < 1000) return -1;
  g_window_ms = ms;
  int off = -1;
  for (uint8_t i = 0; i < kCount; ++i) {
    if (g_window[i] > cfg::kMarkerMaxEdgesPerSec && off < 0) off = i;
    g_window[i] = 0;
  }
  if (off >= 0) set_enabled(g_mask & ~(1u << off));
  return off;
}

}  // namespace markers
