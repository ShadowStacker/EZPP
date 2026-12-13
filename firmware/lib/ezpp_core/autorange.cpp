#include "autorange.h"

namespace ezpp {

JoinResult join_cycle(const InaRecord* recs, size_t n, const float shunt_ohm[3]) {
  JoinResult res{false, 0, 0.0f, false, false};
  if (!n) return res;
  const Range rg = static_cast<Range>(recs[0].range);
  float finest_ohm = -1, best_ohm = -1;
  for (size_t i = 0; i < n; ++i) {
    const InaRecord& r = recs[i];
    if (r.channel < 1 || r.channel > 3) continue;
    if (r.flags & kInaRangeSwitch) res.switching = true;
    if (!channel_in_circuit(r.channel, rg)) continue;
    const float ohm = shunt_ohm[r.channel - 1];
    if (ohm > finest_ohm) {
      finest_ohm = ohm;
      res.overflow = (r.flags & kInaOverflow) != 0;
    }
    if ((r.flags & kInaValid) && ohm > best_ohm) {
      best_ohm = ohm;
      res.ok = true;
      res.ch = r.channel;
      res.amps = r.shunt_raw * ina3221::kShuntLsbV / ohm;
    }
  }
  return res;
}

Range fast_target(const AutoRangeConfig& c, Range current, float amps) {
  if (current < kRangeHigh && amps >= c.fast_up_A[1]) return kRangeHigh;
  if (current < kRangeMid && amps >= c.fast_up_A[0]) return kRangeMid;
  return current;
}

void AutoRanger::reset() {
  below_since_ = -1;
  last_switch_ = INT64_MIN / 2;
}

void AutoRanger::note_switch(int64_t t_ns) {
  last_switch_ = t_ns;
  below_since_ = -1;
}

Range AutoRanger::on_cycle(Range cur, const JoinResult& j, int64_t t_ns) {
  if (j.switching) {  // measured while switching: no information, wait
    below_since_ = -1;
    return cur;
  }
  // Up: past the threshold, or the range's own shunt is overloaded.
  Range need = cur;
  if (j.ok) {
    if (j.amps >= cfg_.up_A[1]) need = kRangeHigh;
    else if (j.amps >= cfg_.up_A[0] && need < kRangeMid) need = kRangeMid;
  }
  if (j.overflow && need == cur && cur < kRangeHigh) need = static_cast<Range>(cur + 1);
  if (need > cur) {
    below_since_ = -1;
    return need;
  }
  // Down, one range at a time, after the current stayed low for the hold time.
  if (cur > kRangeLow && j.ok && !j.overflow && j.amps < cfg_.down_A[cur - 1]) {
    if (below_since_ < 0) below_since_ = t_ns;
    if (t_ns - below_since_ >= cfg_.hold_ns && t_ns - last_switch_ >= cfg_.hold_ns) {
      below_since_ = -1;
      return static_cast<Range>(cur - 1);
    }
  } else {
    below_since_ = -1;
  }
  return cur;
}

void AcsZeroTracker::reset() {
  zero_ = nominal_;
  n_ = 0;
}

void AcsZeroTracker::update(float acs_mean_counts, float precise_A) {
  const float est = acs_mean_counts - precise_A * cpa_;
  if (n_ == 0) {
    zero_ = est;
  } else {
    const float d = est - zero_;
    // Once settled, ignore cycles that disagree wildly (a transition the
    // steadiness check missed); about 90 mA.
    if (n_ >= kConverged && (d > 30.0f || d < -30.0f)) return;
    zero_ += d / (n_ < kConverged ? static_cast<float>(n_ + 1) : 32.0f);
  }
  ++n_;
}

}  // namespace ezpp
