#include "calibration.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#include "protocol.h"

namespace ezpp {
namespace {

struct Writer {
  uint8_t* p;
  void u16(uint16_t v) {
    *p++ = static_cast<uint8_t>(v);
    *p++ = static_cast<uint8_t>(v >> 8);
  }
  void u32(uint32_t v) {
    for (int i = 0; i < 4; ++i) *p++ = static_cast<uint8_t>(v >> (8 * i));
  }
  void f32(float f) {
    uint32_t v;
    memcpy(&v, &f, 4);
    u32(v);
  }
};

struct Reader {
  const uint8_t* p;
  uint16_t u16() {
    const uint16_t v = static_cast<uint16_t>(p[0] | (p[1] << 8));
    p += 2;
    return v;
  }
  uint32_t u32() {
    uint32_t v = 0;
    for (int i = 0; i < 4; ++i) v |= static_cast<uint32_t>(p[i]) << (8 * i);
    p += 4;
    return v;
  }
  float f32() {
    const uint32_t v = u32();
    float f;
    memcpy(&f, &v, 4);
    return f;
  }
};

bool finite_in(float x, float lo, float hi) { return isfinite(x) && x >= lo && x <= hi; }

}  // namespace

size_t cal_encode(const CalData& c, uint8_t* out, size_t cap) {
  if (cap < kCalBytes) return 0;
  Writer w{out};
  w.u32(kCalMagic);
  w.u16(kCalVersion);
  w.u16(static_cast<uint16_t>(kCalBytes));
  w.u32(c.date_unix);
  for (float g : c.ina_gain) w.f32(g);
  for (float o : c.ina_offset_A) w.f32(o);
  w.f32(c.acs_zero_V);
  w.f32(c.acs_sens_V_per_A);
  w.f32(c.vbus_gain);
  memcpy(w.p, c.note, kCalNoteLen);
  w.p[kCalNoteLen - 1] = 0;
  w.p += kCalNoteLen;
  w.u16(crc16(out, kCalBytes - 2));
  return kCalBytes;
}

CalLoad cal_decode(const uint8_t* in, size_t len, CalData* out) {
  if (len < kCalBytes) return kCalBadMagic;
  bool blank = true;
  for (size_t i = 0; i < 8; ++i) blank = blank && (in[i] == 0xFF || in[i] == 0x00);
  Reader r{in};
  const uint32_t magic = r.u32();
  if (magic != kCalMagic) return blank ? kCalBlank : kCalBadMagic;
  const uint16_t version = r.u16();
  const uint16_t size = r.u16();
  if (version != kCalVersion || size != kCalBytes) return kCalBadVersion;
  const uint16_t crc = static_cast<uint16_t>(in[kCalBytes - 2] | (in[kCalBytes - 1] << 8));
  if (crc16(in, kCalBytes - 2) != crc) return kCalBadCrc;
  CalData c;
  c.date_unix = r.u32();
  for (float& g : c.ina_gain) g = r.f32();
  for (float& o : c.ina_offset_A) o = r.f32();
  c.acs_zero_V = r.f32();
  c.acs_sens_V_per_A = r.f32();
  c.vbus_gain = r.f32();
  memcpy(c.note, r.p, kCalNoteLen);
  c.note[kCalNoteLen - 1] = 0;
  if (!cal_valid(c)) return kCalImplausible;
  *out = c;
  return kCalOk;
}

const char* cal_load_name(CalLoad r) {
  switch (r) {
    case kCalOk: return "ok";
    case kCalBlank: return "blank";
    case kCalBadMagic: return "bad magic";
    case kCalBadVersion: return "unknown version";
    case kCalBadCrc: return "bad CRC";
    case kCalImplausible: return "implausible values";
  }
  return "?";
}

bool cal_gain_ok(float g) { return finite_in(g, 0.8f, 1.25f); }
bool cal_offset_ok(float a) { return finite_in(a, -0.05f, 0.05f); }
bool cal_acs_ok(float z, float s) { return finite_in(z, 2.3f, 2.7f) && finite_in(s, 0.3f, 0.5f); }
bool cal_vbus_gain_ok(float g) { return finite_in(g, 0.9f, 1.1f); }

bool cal_valid(const CalData& c) {
  for (int i = 0; i < 3; ++i)
    if (!cal_gain_ok(c.ina_gain[i]) || !cal_offset_ok(c.ina_offset_A[i])) return false;
  return cal_acs_ok(c.acs_zero_V, c.acs_sens_V_per_A) && cal_vbus_gain_ok(c.vbus_gain);
}

size_t cal_to_json(const CalData& c, const char* source, const char* eeprom, char* out,
                   size_t cap) {
  const int n = snprintf(
      out, cap,
      "{\"version\":%u,\"source\":\"%s\",\"eeprom\":\"%s\",\"date\":%lu,\"note\":\"%s\","
      "\"ina\":[{\"ch\":1,\"gain\":%.7g,\"offset_A\":%.7g},"
      "{\"ch\":2,\"gain\":%.7g,\"offset_A\":%.7g},"
      "{\"ch\":3,\"gain\":%.7g,\"offset_A\":%.7g}],"
      "\"acs\":{\"zero_V\":%.7g,\"sens_V_per_A\":%.7g},\"vbus_gain\":%.7g}",
      kCalVersion, source, eeprom, static_cast<unsigned long>(c.date_unix), c.note,
      static_cast<double>(c.ina_gain[0]), static_cast<double>(c.ina_offset_A[0]),
      static_cast<double>(c.ina_gain[1]), static_cast<double>(c.ina_offset_A[1]),
      static_cast<double>(c.ina_gain[2]), static_cast<double>(c.ina_offset_A[2]),
      static_cast<double>(c.acs_zero_V), static_cast<double>(c.acs_sens_V_per_A),
      static_cast<double>(c.vbus_gain));
  if (n < 0) return 0;
  return static_cast<size_t>(n) < cap ? static_cast<size_t>(n) : cap - 1;
}

void cal_set_note(CalData* c, const char* text) {
  size_t k = 0;
  for (const char* p = text; *p && k < kCalNoteLen - 1; ++p) {
    const unsigned char ch = static_cast<unsigned char>(*p);
    if (ch < 0x20 || ch == '"' || ch == '\\' || ch >= 0x7F) continue;  // printable ASCII only
    c->note[k++] = static_cast<char>(ch);
  }
  c->note[k] = 0;
}

}  // namespace ezpp
