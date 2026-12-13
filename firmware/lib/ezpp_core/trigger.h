// Trigger detection (milestone 8, docs/spec.md §3.3). Hardware-independent:
// the firmware feeds it ACS724 currents (time in samples) or digital levels
// (time in ns); the app's simulator has the same logic in Python
// (app/src/ezpp/core/trigger.py).
#pragma once
#include <stdint.h>

namespace ezpp {

enum TrigSource : uint8_t {
  kTrigOff = 0,
  kTrigCurrent = 1,  // ACS724, 16-sample average
  kTrigMarker = 2,   // a marker input M0–M3
  kTrigExt = 3,      // the external trigger input (pin 9)
  kTrigForce = 4,    // TRIG:FORCE
};
enum TrigCond : uint8_t {
  kTrigRise = 0,     // rises above level
  kTrigFall = 1,     // falls below level
  kTrigLonger = 2,   // stays above level for longer than `time`
  kTrigShorter = 3,  // a pulse above level shorter than `time`
};
enum TrigMode : uint8_t { kTrigNormal = 0, kTrigSingle = 1 };

const char* trig_source_name(uint8_t s);
const char* trig_cond_name(uint8_t c);
bool parse_trig_cond(const char* s, uint8_t* out);

struct TrigFire {
  bool fired = false;
  int64_t t = 0;      // when: the crossing, or the start of the pulse for LONGER / SHORTER
  int64_t width = 0;  // pulse width for LONGER / SHORTER, else 0
};

// Level detector with hysteresis. "High" starts when the value reaches
// `level` and ends when it drops below `level − hyst` (mirrored for FALL).
// Times are in any unit, as long as `time` and `holdoff` use the same one.
class TriggerDetector {
 public:
  void configure(uint8_t cond, float level, float hyst, int64_t time, int64_t holdoff,
                 uint8_t mode);
  void arm() { armed_ = true; }
  void disarm() { armed_ = false; }
  bool armed() const { return armed_; }
  uint32_t count() const { return count_; }
  void reset_count() { count_ = 0; }
  void restart() { primed_ = false; }   // forget the level history (e.g. a new stream)

  TrigFire feed(float v, int64_t t);
  TrigFire poll(int64_t now);  // LONGER: the time can run out between values

 private:
  TrigFire fire(int64_t t, int64_t width);
  uint8_t cond_ = kTrigRise, mode_ = kTrigNormal;
  float level_ = 0, hyst_ = 0, sign_ = 1;
  int64_t time_ = 0, holdoff_ = 0;
  bool primed_ = false, high_ = false, long_done_ = false, armed_ = false, fired_once_ = false;
  int64_t start_ = 0, last_fire_ = 0;
  uint32_t count_ = 0;
};

}  // namespace ezpp
