// Auto-ranging decisions (docs/spec.md §3, RANGE AUTO). Hardware-independent:
// the firmware feeds it measurements, the app's simulator mirrors it
// (app/src/ezpp/core/autorange.py).
//
// Two paths:
//  - fast: the ACS724, averaged over 16 samples, trips the range up within
//    a fraction of a millisecond when a current spike would overload the shunt;
//  - precise: once per INA3221 cycle, the joined current moves the range up
//    past the up threshold, or down after it stayed below the down threshold
//    for the hold time.
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "ina3221.h"

namespace ezpp {

struct AutoRangeConfig {
  float up_A[2] = {6e-3f, 90e-3f};         // precise path: LOW→MID, MID→HIGH
  float down_A[2] = {4e-3f, 60e-3f};       // precise path: MID→LOW, HIGH→MID
  float fast_up_A[2] = {12e-3f, 140e-3f};  // fast path: leave LOW, leave MID
  int64_t hold_ns = 5000000;               // below the down threshold this long
};

// The INA3221 cycle joined as in docs/spec.md §4.
struct JoinResult {
  bool ok;         // a channel was usable
  uint8_t ch;      // the channel used (0 if none)
  float amps;      // its current (0 if none)
  bool overflow;   // the range's own (finest) channel overflowed
  bool switching;  // the cycle straddled a range switch
};
JoinResult join_cycle(const InaRecord* recs, size_t n, const float shunt_ohm[3]);

// Range the fast path asks for, never lower than `current`.
Range fast_target(const AutoRangeConfig& c, Range current, float amps);

class AutoRanger {
 public:
  explicit AutoRanger(const AutoRangeConfig& c = AutoRangeConfig()) : cfg_(c) {}
  const AutoRangeConfig& config() const { return cfg_; }
  void reset();
  // Any range change (from here, the fast path or a command) restarts the hold.
  void note_switch(int64_t t_ns);
  // One INA3221 cycle at time t_ns. Returns the range to switch to (or current).
  Range on_cycle(Range current, const JoinResult& j, int64_t t_ns);

 private:
  AutoRangeConfig cfg_;
  int64_t below_since_ = -1;
  int64_t last_switch_ = INT64_MIN / 2;
};

// Tracks the ACS724's zero (in ADC counts) against the INA3221, so the fast
// path's trip levels stay right as the sensor's offset drifts.
class AcsZeroTracker {
 public:
  AcsZeroTracker(float nominal_zero_counts, float counts_per_A)
      : nominal_(nominal_zero_counts), cpa_(counts_per_A) { reset(); }
  void reset();
  // New nominal transfer (from the calibration); starts learning again.
  void set_transfer(float nominal_zero_counts, float counts_per_A) {
    nominal_ = nominal_zero_counts;
    cpa_ = counts_per_A;
    reset();
  }
  float counts_per_A() const { return cpa_; }
  // Mean ACS724 counts over one INA3221 cycle and the precise current then.
  // Call only when the current was steady over the cycle.
  void update(float acs_mean_counts, float precise_A);
  float zero_counts() const { return zero_; }
  float counts_for(float amps) const { return zero_ + amps * cpa_; }
  uint32_t updates() const { return n_; }
  bool converged() const { return n_ >= kConverged; }

  static constexpr uint32_t kConverged = 32;

 private:
  float nominal_, cpa_, zero_ = 0;
  uint32_t n_ = 0;
};

}  // namespace ezpp
