// INA3221 register map, configuration and timing (docs/spec.md §2.3, §4).
// Hardware-independent: the I2C driver lives in src/ina_reader.cpp.
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "protocol.h"

namespace ezpp {
namespace ina3221 {

constexpr uint8_t kAddressDefault = 0x40;  // A0 pin to GND
constexpr uint8_t kRegConfig = 0x00;
constexpr uint8_t kRegMaskEnable = 0x0F;
constexpr uint8_t kRegManufacturerId = 0xFE;
constexpr uint8_t kRegDieId = 0xFF;
constexpr uint16_t kManufacturerId = 0x5449;  // "TI"
constexpr uint16_t kDieId = 0x3220;
constexpr uint16_t kConversionReady = 0x0001;  // CVRF bit in Mask/Enable
constexpr uint8_t kChannels = 3;

constexpr float kShuntLsbV = 40e-6f;  // 40 µV per count, ±163.8 mV full scale
constexpr float kBusLsbV = 8e-3f;     // 8 mV per count
constexpr int16_t kShuntRawMax = 4095;
constexpr int16_t kShuntRawMin = -4096;

// Channel numbers are 1…3, as printed on the chip and the module.
inline uint8_t shunt_reg(uint8_t ch) { return static_cast<uint8_t>(0x01 + 2 * (ch - 1)); }
inline uint8_t bus_reg(uint8_t ch) { return static_cast<uint8_t>(0x02 + 2 * (ch - 1)); }

// Conversion times (µs) and averaging counts the chip supports.
// ct_code / avg_code return -1 for values the chip cannot do.
int ct_code(uint32_t us);
uint32_t ct_us(uint8_t code);
int avg_code(uint32_t n);
uint16_t avg_n(uint8_t code);

enum Mode : uint8_t {
  kModePowerDown = 0,
  kModeShuntContinuous = 5,
  kModeShuntBusContinuous = 7,
};

// Configuration register value. ch_mask bit0 = channel 1.
uint16_t config_word(uint8_t ch_mask, uint8_t avg_code, uint8_t bus_ct_code,
                     uint8_t shunt_ct_code, uint8_t mode);

// Shunt and bus registers keep their value in bits 15…3 (two's complement).
inline int16_t to_raw(uint16_t reg) { return static_cast<int16_t>(static_cast<int16_t>(reg) / 8); }
inline bool overflowed(int16_t shunt_raw) {
  return shunt_raw >= kShuntRawMax || shunt_raw <= kShuntRawMin;
}

// Conversion schedule in continuous mode, all three channels enabled.
// Assumed order (to be confirmed on hardware with a scope): shunt 1, bus 1,
// shunt 2, bus 2, shunt 3, bus 3; with averaging the whole pass repeats
// `avg` times and the conversion-ready flag is set at the end.
struct Timing {
  uint32_t ct_shunt_us;
  uint32_t ct_bus_us;
  uint16_t avg;
  bool bus_on;

  uint32_t slot_ns() const;   // one channel in one pass
  uint32_t cycle_ns() const;  // ready flag to ready flag
  // Middle of the time span a channel's (averaged) shunt result represents,
  // measured from the start of the cycle.
  uint32_t center_ns(uint8_t ch) const;
  // Length of that span (first to last contributing conversion).
  uint32_t window_ns() const;
};

}  // namespace ina3221

// ----------------------------------------------------------- ranges
// Range switching (docs/spec.md §3): bypass FETs short the larger shunts.
enum Range : uint8_t { kRangeLow = 0, kRangeMid = 1, kRangeHigh = 2 };

const char* range_name(uint8_t r);                // "LOW" / "MID" / "HIGH" / "?"
bool parse_range(const char* s, Range* out);      // case-insensitive
inline bool range_bypass_lo(Range r) { return r >= kRangeMid; }    // pin BYP_LO high
inline bool range_bypass_mid(Range r) { return r == kRangeHigh; }  // pin BYP_MID high
// Is this channel's shunt in the current path (not bypassed) in range r?
inline bool channel_in_circuit(uint8_t ch, Range r) {
  return ch == 1 || (ch == 2 && r <= kRangeMid) || (ch == 3 && r == kRangeLow);
}

// ------------------------------------------------------- INA_BLOCK
enum InaFlags : uint8_t {
  kInaValid = 0x01,        // not overflowed, no range switch inside the window
  kInaOverflow = 0x02,     // shunt voltage at the end of the ADC range
  kInaRangeSwitch = 0x04,  // the range changed while this value was measured
  kInaBusValid = 0x08,     // bus_raw holds a measurement
  kInaSimulated = 0x10,    // produced by the on-device simulator
};

struct InaRecord {
  int64_t t_ns;      // middle of the measurement window
  uint8_t channel;   // 1…3
  uint8_t range;     // Range at the time of the measurement
  uint8_t flags;     // InaFlags
  uint8_t cycle;     // conversion-cycle counter (wraps); groups the 3 channels
  int16_t shunt_raw; // 40 µV per count
  int16_t bus_raw;   // 8 mV per count, 0 unless kInaBusValid
};

constexpr size_t kInaBlockHeader = 12;  // i64 t0, u16 count, u16 reserved
constexpr size_t kInaRecordSize = 12;
constexpr size_t kInaMaxRecords = (kMaxPayload - kInaBlockHeader) / kInaRecordSize;

// Appends an INA_BLOCK payload to a packet that begin() has been called on.
// t0 is the earliest record time; records must not be more than ~4.29 s apart.
void write_ina_block(PacketWriter& w, const InaRecord* recs, size_t count);

}  // namespace ezpp
