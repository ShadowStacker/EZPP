// Calibration (docs/spec.md §5): what the calibration wizard measured, kept
// in the Teensy's EEPROM. Hardware-independent: encoding, checks, JSON.
//
// The device keeps sending raw values; the PC applies the calibration, so a
// recording can be reprocessed with a better one later. The firmware uses it
// only for its own decisions (auto-ranging, overcurrent cut-off).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace ezpp {

constexpr uint32_t kCalMagic = 0x4C435A45;  // "EZCL"
constexpr uint16_t kCalVersion = 1;
constexpr size_t kCalNoteLen = 32;          // bytes, including the NUL

struct CalData {
  uint32_t date_unix = 0;        // when it was saved (PC clock); 0 = never
  // INA3221 per channel (CH1..CH3): amps = raw_amps · gain − offset_A
  float ina_gain[3] = {1.0f, 1.0f, 1.0f};
  float ina_offset_A[3] = {0.0f, 0.0f, 0.0f};
  // ACS724 transfer at a 5.000 V supply (ratiometric): V = zero_V + sens · A
  float acs_zero_V = 2.5f;
  float acs_sens_V_per_A = 0.4f;
  // INA3221 bus voltage (V_DUT): volts = raw_volts · gain
  float vbus_gain = 1.0f;
  char note[kCalNoteLen] = {0};  // e.g. the reference meter used
};

// Encoded size: magic u32, version u16, size u16, date u32, 9 floats, note,
// CRC-16/CCITT-FALSE over everything before it. Little-endian.
constexpr size_t kCalBytes = 4 + 2 + 2 + 4 + 9 * 4 + kCalNoteLen + 2;  // 82

size_t cal_encode(const CalData& c, uint8_t* out, size_t cap);  // returns kCalBytes or 0

enum CalLoad : uint8_t {
  kCalOk = 0,
  kCalBlank,       // nothing saved yet (erased EEPROM)
  kCalBadMagic,
  kCalBadVersion,
  kCalBadCrc,
  kCalImplausible,  // decoded, but a value is out of range
};
// Decodes and checks. On anything but kCalOk, *out is left unchanged.
CalLoad cal_decode(const uint8_t* in, size_t len, CalData* out);
const char* cal_load_name(CalLoad r);

// Plausible ranges. Values outside are refused by the commands and on load.
bool cal_gain_ok(float g);          // 0.8 … 1.25
bool cal_offset_ok(float amps);     // |offset| ≤ 50 mA
bool cal_acs_ok(float zero_V, float sens_V_per_A);  // 2.3…2.7 V, 0.3…0.5 V/A
bool cal_vbus_gain_ok(float g);     // 0.9 … 1.1
bool cal_valid(const CalData& c);

// One-line JSON for CAL:GET?; `source` is "eeprom", "default" or "unsaved";
// `eeprom` is what power-up found there (cal_load_name).
size_t cal_to_json(const CalData& c, const char* source, const char* eeprom, char* out,
                   size_t cap);

// Copies a note, dropping characters that would break the JSON.
void cal_set_note(CalData* c, const char* text);

}  // namespace ezpp
