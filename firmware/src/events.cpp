#include "events.h"

#include <Arduino.h>

namespace events {
namespace {
// Markers can fire in bursts (a DUT toggling a pin); 256 events is 4 KB.
constexpr uint16_t kSize = 256;
Event g_q[kSize];
volatile uint16_t g_head = 0, g_tail = 0;
volatile uint32_t g_lost = 0;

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

bool push(uint8_t kind, uint8_t a, uint16_t b, int32_t value, int64_t t_ns) {
  const uint32_t pm = irq_save();
  const uint16_t next = static_cast<uint16_t>((g_head + 1) % kSize);
  const bool ok = next != g_tail;
  if (ok) {
    g_q[g_head] = Event{t_ns, kind, a, b, value};
    g_head = next;
  } else {
    g_lost = g_lost + 1;
  }
  irq_restore(pm);
  return ok;
}

bool pop(Event* out) {
  const uint32_t pm = irq_save();
  const bool ok = g_tail != g_head;
  if (ok) {
    *out = g_q[g_tail];
    g_tail = static_cast<uint16_t>((g_tail + 1) % kSize);
  }
  irq_restore(pm);
  return ok;
}

uint32_t lost() { return g_lost; }
}  // namespace events
