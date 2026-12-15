#include "ranging.h"

#include <Arduino.h>
#include <math.h>

#include "config.h"
#include "dut_power.h"
#include "range.h"
#include "triggers.h"

namespace ranging {
namespace {
using namespace ezpp;

const AutoRangeConfig g_cfg;
AutoRanger g_ranger(g_cfg);
AcsZeroTracker g_zero(cfg::kAcsZeroCounts, cfg::kAcsCountsPerA);
int64_t g_seen_switch = 0;
bool g_prev_ok = false;
float g_prev_amps = 0;

// Interrupt side: 16-sample moving sum, and an accumulator for the zero tracker.
constexpr int kWindow = 16;
uint16_t g_win[kWindow];
volatile uint8_t g_win_pos = 0, g_win_fill = 0;
volatile int32_t g_sum16 = 0;
volatile uint32_t g_acc_sum = 0, g_acc_n = 0;

// Trip levels as 16-sample sums, written by the main loop, read by the ISR.
volatile int32_t g_trip16[2] = {INT32_MAX, INT32_MAX};
volatile int32_t g_oc16 = INT32_MAX;
volatile float g_zero16 = 16 * cfg::kAcsZeroCounts;
volatile float g_cpa = cfg::kAcsCountsPerA;   // ACS724 counts per amp
float g_eff_ohm[3] = {cfg::kInaShuntOhm[0], cfg::kInaShuntOhm[1], cfg::kInaShuntOhm[2]};
volatile bool g_armed = false;

inline uint32_t irq_save() {
  uint32_t primask;
  __asm__ volatile("mrs %0, primask" : "=r"(primask));
  __disable_irq();
  return primask;
}
inline void irq_restore(uint32_t primask) {
  if (!(primask & 1)) __enable_irq();
}

int32_t sum16_for(float amps) { return static_cast<int32_t>(lroundf(16 * g_zero.counts_for(amps))); }
}  // namespace

void refresh_limits() {
  g_trip16[0] = sum16_for(g_cfg.fast_up_A[0]);
  g_trip16[1] = sum16_for(g_cfg.fast_up_A[1]);
  g_oc16 = sum16_for(dut::limit_mA() * 1e-3f);
  g_zero16 = 16 * g_zero.zero_counts();
  g_armed = range::is_auto() && g_zero.converged();
}

void reset() {
  const uint32_t pm = irq_save();
  g_win_pos = g_win_fill = 0;
  g_sum16 = 0;
  g_acc_sum = g_acc_n = 0;
  irq_restore(pm);
  g_zero.reset();
  g_ranger.reset();
  g_seen_switch = range::last_switch_ns();
  g_prev_ok = false;
  refresh_limits();
}

void on_acs_sample(uint16_t raw, uint64_t idx) {
  uint8_t p = g_win_pos;
  int32_t s = g_sum16 + raw - (g_win_fill == kWindow ? g_win[p] : 0);
  g_win[p] = raw;
  g_win_pos = static_cast<uint8_t>((p + 1) & (kWindow - 1));
  g_sum16 = s;
  g_acc_sum = g_acc_sum + raw;
  g_acc_n = g_acc_n + 1;
  if (g_win_fill < kWindow) {
    g_win_fill = g_win_fill + 1;
    return;
  }
  if (trigger::wants_current()) trigger::on_current((s - g_zero16) / (16 * g_cpa), idx);
  if (s >= g_oc16 && dut::on()) {
    const float ma = (s - g_zero16) / (16 * g_cpa) * 1000.0f;
    dut::trip_overcurrent(static_cast<int32_t>(ma));
  }
  if (g_armed) {
    const Range cur = range::current();
    Range target = cur;
    if (cur < kRangeHigh && s >= g_trip16[1]) target = kRangeHigh;
    else if (cur < kRangeMid && s >= g_trip16[0]) target = kRangeMid;
    if (target != cur) range::switch_to(target);
  }
}

void on_ina_cycle(const InaRecord* recs, size_t n, int64_t t_ready) {
  // ACS724 mean since the last cycle, for the zero tracker.
  uint32_t pm = irq_save();
  const uint32_t acc = g_acc_sum, cnt = g_acc_n;
  g_acc_sum = g_acc_n = 0;
  irq_restore(pm);

  const JoinResult j = join_cycle(recs, n, g_eff_ohm);
  // Only learn from steady current: a step inside the cycle would bias it.
  if (cnt && j.ok && !j.switching && g_prev_ok && fabsf(j.amps - g_prev_amps) < 1e-3f &&
      dut::on()) {
    g_zero.update(static_cast<float>(acc) / cnt, j.amps);
  }
  g_prev_ok = j.ok && !j.switching;
  g_prev_amps = j.amps;

  if (range::is_auto()) {
    const int64_t sw = range::last_switch_ns();
    if (sw != g_seen_switch) {  // switched by the fast path or a command
      g_ranger.note_switch(sw);
      g_seen_switch = sw;
    }
    const Range cur = range::current();
    const Range next = g_ranger.on_cycle(cur, j, t_ready);
    if (next != cur) {
      range::switch_to(next);
      g_seen_switch = range::last_switch_ns();
      g_ranger.note_switch(g_seen_switch);
    }
  }
  refresh_limits();
}

float acs_zero_counts() { return g_zero.zero_counts(); }

void set_calibration(const ezpp::CalData& c) {
  // Counts at the ADC: volts at the sensor · ⅔ divider · 4095 / 3.3 V.
  constexpr float kCountsPerV = (2.0f / 3.0f) * 4095.0f / 3.3f;
  g_zero.set_transfer(c.acs_zero_V * kCountsPerV, c.acs_sens_V_per_A * kCountsPerV);
  g_cpa = c.acs_sens_V_per_A * kCountsPerV;
  // A channel that reads `gain` too low behaves like a shunt `gain` times smaller.
  for (int i = 0; i < 3; ++i) g_eff_ohm[i] = cfg::kInaShuntOhm[i] / c.ina_gain[i];
  refresh_limits();
}
bool fast_path_armed() { return g_armed; }
const AutoRangeConfig& config() { return g_cfg; }

}  // namespace ranging
