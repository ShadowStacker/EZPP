// Queue of EVENT packets raised anywhere, including interrupts (a range
// switch from the fast path, an overcurrent trip). The stream sends them from
// the main loop, each with the time it actually happened.
#pragma once
#include <stdint.h>

namespace events {
struct Event {
  int64_t t_ns;
  uint8_t kind;
  uint8_t a;
  uint16_t b;
  int32_t value;
};
// Safe from interrupts and the main loop. Returns false if the queue is full.
bool push(uint8_t kind, uint8_t a, uint16_t b, int32_t value, int64_t t_ns);
bool pop(Event* out);  // main loop only
uint32_t lost();       // events dropped because the queue was full
}  // namespace events
