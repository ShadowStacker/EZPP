#include "triggers.h"

#include <Arduino.h>

#include "config.h"
#include "events.h"
#include "protocol.h"
#include "timebase.h"

namespace trigger {
namespace {
using namespace ezpp;

Settings g_set;
TriggerDetector g_det;
volatile bool g_active = false;      // streaming
volatile bool g_current = false;     // source is CURRENT and streaming
volatile bool g_armed = false;
int64_t g_acs_start = 0;
uint32_t g_rate = 100000;
volatile bool g_out_high = false;
volatile int64_t g_out_ns = 0;

inline uint32_t irq_save() {
  uint32_t primask;
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  __disable_irq();
  return primask;
}
inline void irq_restore(uint32_t primask) {
  if (!(primask & 1)) __enable_irq();
}

void emit(uint8_t source, int64_t t_ns, int32_t value) {
  digitalWriteFast(cfg::kPinTrigOut, HIGH);
  g_out_high = true;
  g_out_ns = timebase::now_ns();
  events::push(kEvTrigger, source, static_cast<uint16_t>(g_det.count()), value, t_ns);
  g_armed = g_det.armed();
}

void ext_isr() {
  const int64_t t = timebase::now_ns();
  on_digital(kTrigExt, 0, digitalReadFast(cfg::kPinTrigIn) ? 1 : 0, t);
}

bool pulse_cond() { return g_set.cond == kTrigLonger || g_set.cond == kTrigShorter; }

// Units: samples for CURRENT (exact times at any rate), ns otherwise.
void configure_detector() {
  const bool current = g_set.source == kTrigCurrent;
  const int64_t time = current ? static_cast<int64_t>(g_set.time_us) * g_rate / 1000000
                               : static_cast<int64_t>(g_set.time_us) * 1000;
  const int64_t hold = current ? static_cast<int64_t>(g_set.holdoff_ms) * g_rate / 1000
                               : static_cast<int64_t>(g_set.holdoff_ms) * 1000000;
  const float level = current ? g_set.level_A : 0.5f;
  const float hyst = current ? g_set.hyst_A : 0.0f;
  g_det.configure(g_set.cond, level, hyst, time, hold, g_set.mode);
  g_armed ? g_det.arm() : g_det.disarm();
  g_current = g_active && current;
}
}  // namespace

void begin() {
  pinMode(cfg::kPinTrigOut, OUTPUT);
  digitalWriteFast(cfg::kPinTrigOut, LOW);
  pinMode(cfg::kPinTrigIn, INPUT_PULLDOWN);
  attachInterrupt(digitalPinToInterrupt(cfg::kPinTrigIn), ext_isr, CHANGE);
}

Settings& settings() { return g_set; }

void apply() {
  const uint32_t pm = irq_save();
  configure_detector();
  irq_restore(pm);
}

void arm(bool on) {
  const uint32_t pm = irq_save();
  g_armed = on;
  on ? g_det.arm() : g_det.disarm();
  irq_restore(pm);
}

bool armed() { return g_armed; }
uint32_t count() { return g_det.count(); }

void force() {
  const uint32_t pm = irq_save();
  const int64_t t = timebase::now_ns();
  digitalWriteFast(cfg::kPinTrigOut, HIGH);
  g_out_high = true;
  g_out_ns = t;
  irq_restore(pm);
  events::push(kEvTrigger, kTrigForce, static_cast<uint16_t>(g_det.count()), 0, t);
}

void start(int64_t acs_start_ns, uint32_t rate_hz) {
  const uint32_t pm = irq_save();
  g_acs_start = acs_start_ns;
  g_rate = rate_hz ? rate_hz : 100000;
  g_active = true;
  g_det.reset_count();
  configure_detector();
  irq_restore(pm);
}

void stop() {
  g_active = false;
  g_current = false;
}

bool wants_current() { return g_current; }

void on_current(float amps, uint64_t idx) {
  const TrigFire f = g_det.feed(amps, static_cast<int64_t>(idx));
  if (!f.fired) return;
  const int64_t t = g_acs_start + timebase::ticks_to_ns(static_cast<uint64_t>(f.t), g_rate);
  const int32_t value = pulse_cond()
      ? static_cast<int32_t>(f.width * 1000000 / g_rate)   // pulse width, µs
      : static_cast<int32_t>(amps * 1e6f);                 // current then, µA
  emit(kTrigCurrent, t, value);
}

void on_digital(uint8_t source, uint8_t index, uint8_t level, int64_t t_ns) {
  if (!g_active || g_set.source != source || (source == kTrigMarker && index != g_set.marker))
    return;
  const uint32_t pm = irq_save();
  const TrigFire f = g_det.feed(level ? 1.0f : 0.0f, t_ns);
  if (f.fired) emit(source, f.t, pulse_cond() ? static_cast<int32_t>(f.width / 1000) : 0);
  irq_restore(pm);
}

void service() {
  const int64_t now = timebase::now_ns();
  if (g_out_high && now - g_out_ns >= 100000) {  // 100 µs pulse
    digitalWriteFast(cfg::kPinTrigOut, LOW);
    g_out_high = false;
  }
  if (g_active && g_set.cond == kTrigLonger &&
      (g_set.source == kTrigMarker || g_set.source == kTrigExt)) {
    const uint32_t pm = irq_save();
    const TrigFire f = g_det.poll(now);
    if (f.fired) emit(g_set.source, f.t, static_cast<int32_t>(f.width / 1000));
    irq_restore(pm);
  }
}

}  // namespace trigger
