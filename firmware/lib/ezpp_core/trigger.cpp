#include "trigger.h"

#include "cmdline.h"

namespace ezpp {

const char* trig_source_name(uint8_t s) {
  switch (s) {
    case kTrigCurrent: return "CURRENT";
    case kTrigMarker: return "MARKER";
    case kTrigExt: return "EXT";
    case kTrigForce: return "FORCE";
    default: return "OFF";
  }
}

const char* trig_cond_name(uint8_t c) {
  switch (c) {
    case kTrigFall: return "FALL";
    case kTrigLonger: return "LONGER";
    case kTrigShorter: return "SHORTER";
    default: return "RISE";
  }
}

bool parse_trig_cond(const char* s, uint8_t* out) {
  static const char* const names[] = {"RISE", "FALL", "LONGER", "SHORTER"};
  for (uint8_t i = 0; i < 4; ++i) {
    if (keyword_is(s, names[i])) {
      *out = i;
      return true;
    }
  }
  return false;
}

void TriggerDetector::configure(uint8_t cond, float level, float hyst, int64_t time,
                                int64_t holdoff, uint8_t mode) {
  cond_ = cond;
  // FALL is RISE on the negated value: "falls below 3.0" = "−v rises above −3.0".
  sign_ = cond == kTrigFall ? -1.0f : 1.0f;
  level_ = level * sign_;
  hyst_ = hyst < 0 ? 0 : hyst;
  time_ = time;
  holdoff_ = holdoff;
  mode_ = mode;
  primed_ = false;
  fired_once_ = false;
}

TrigFire TriggerDetector::fire(int64_t t, int64_t width) {
  TrigFire f;
  if (!armed_) return f;
  if (fired_once_ && t - last_fire_ < holdoff_) return f;
  f.fired = true;
  f.t = t;
  f.width = width;
  last_fire_ = t;
  fired_once_ = true;
  ++count_;
  if (mode_ == kTrigSingle) armed_ = false;
  return f;
}

TrigFire TriggerDetector::feed(float v, int64_t t) {
  v *= sign_;
  if (!primed_) {  // the first value sets the state: no edge yet
    primed_ = true;
    high_ = v >= level_;
    start_ = t;
    long_done_ = high_;  // an excursion already under way is not timed
    return TrigFire();
  }
  if (!high_ && v >= level_) {
    high_ = true;
    start_ = t;
    long_done_ = false;
    if (cond_ == kTrigRise || cond_ == kTrigFall) return fire(t, 0);
  } else if (high_ && v < level_ - hyst_) {
    high_ = false;
    const int64_t width = t - start_;
    if (cond_ == kTrigShorter && width < time_ && !long_done_) return fire(start_, width);
  }
  return poll(t);
}

TrigFire TriggerDetector::poll(int64_t now) {
  if (cond_ == kTrigLonger && primed_ && high_ && !long_done_ && now - start_ >= time_) {
    long_done_ = true;
    return fire(start_, time_);  // confirmed once `time` had passed
  }
  if (cond_ == kTrigShorter && high_ && !long_done_ && now - start_ >= time_)
    long_done_ = true;  // too long already: this pulse cannot count
  return TrigFire();
}

}  // namespace ezpp
