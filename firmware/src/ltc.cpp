#include "ltc.h"

#include <Arduino.h>

#include "config.h"
#include "events.h"
#include "protocol.h"
#include "timebase.h"

namespace ltc {
namespace {
ezpp::LtcCounts g_counts;
ezpp::LtcSim g_sim(ezpp::ltc_coulombs_per_tick(cfg::kLtcSenseOhm));
volatile bool g_sim_on = false;
volatile int64_t g_last_ns = -1000000000;

inline uint32_t irq_save() {
  uint32_t primask;
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  __disable_irq();
  return primask;
}
inline void irq_restore(uint32_t primask) {
  if (!(primask & 1)) __enable_irq();
}

void tick(bool discharge, bool simulated, int64_t t_ns) {
  g_counts.tick(discharge);
  events::push(ezpp::kEvLtcTick, discharge ? 1 : 0, simulated ? 1 : 0, g_counts.net, t_ns);
}

void int_isr() {
  const int64_t t = timebase::now_ns();
  if (g_sim_on) return;
  if (t - g_last_ns < static_cast<int64_t>(cfg::kLtcMinTickUs) * 1000) return;  // glitch
  g_last_ns = t;
  tick(digitalReadFast(cfg::kPinLtcPol) == cfg::kLtcPolDischarge, false, t);
}
}  // namespace

void begin() {
  pinMode(cfg::kPinLtcInt, INPUT_PULLUP);
  pinMode(cfg::kPinLtcPol, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(cfg::kPinLtcInt), int_isr, FALLING);
}

void reset() {
  const uint32_t pm = irq_save();
  g_counts = ezpp::LtcCounts();
  g_sim.reset();
  irq_restore(pm);
}

ezpp::LtcCounts counts() {
  const uint32_t pm = irq_save();
  const ezpp::LtcCounts c = g_counts;
  irq_restore(pm);
  return c;
}

double coulombs_per_tick() { return ezpp::ltc_coulombs_per_tick(cfg::kLtcSenseOhm); }

void set_sim(bool on) { g_sim_on = on; }

bool sim_add(float amps, float dt_s) { return g_sim_on && g_sim.add(amps, dt_s); }

void sim_tick(int64_t t_ns) { tick(true, true, t_ns); }

}  // namespace ltc
