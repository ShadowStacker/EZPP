// LTC4150 coulomb counter: one INT pulse per fixed amount of charge.
// Hardware-independent part (docs/spec.md §4, sensor "ltc4150").
#pragma once
#include <stdint.h>

namespace ezpp {

// Datasheet: the voltage-to-frequency gain G_VFC = 32.55 Hz per volt across
// the sense resistor, so one tick is 1 / (G_VFC · R_sense) coulombs:
// 0.6144 C (0.1707 mAh) with the 0.05 Ω resistor on the common breakout.
constexpr double kLtcGvfcHzPerV = 32.55;
inline double ltc_coulombs_per_tick(double sense_ohm) {
  return 1.0 / (kLtcGvfcHzPerV * sense_ohm);
}

// Tick counts: net counts discharge (current towards the DUT) as +1 and
// charge as −1.
struct LtcCounts {
  int32_t net = 0;
  uint32_t discharge = 0;
  uint32_t charge = 0;
  void tick(bool is_discharge) {
    if (is_discharge) {
      ++discharge;
      ++net;
    } else {
      ++charge;
      --net;
    }
  }
};

// Simulated LTC4150: integrates a current and says when a tick is due.
class LtcSim {
 public:
  explicit LtcSim(double coulombs_per_tick) : per_tick_(coulombs_per_tick) {}
  void reset() { acc_ = 0; }
  // Adds amps·dt; returns true when a whole tick's charge has passed (at
  // most one tick per call: call once per sample).
  bool add(double amps, double dt_s) {
    acc_ += amps * dt_s;
    if (acc_ >= per_tick_) {
      acc_ -= per_tick_;
      return true;
    }
    return false;
  }
  double accumulated() const { return acc_; }

 private:
  double per_tick_;
  double acc_ = 0;
};

}  // namespace ezpp
