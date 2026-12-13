#include "ina3221.h"

#include <ctype.h>

namespace ezpp {
namespace ina3221 {
namespace {
constexpr uint32_t kCt[8] = {140, 204, 332, 588, 1100, 2116, 4156, 8244};
constexpr uint16_t kAvg[8] = {1, 4, 16, 64, 128, 256, 512, 1024};
}  // namespace

int ct_code(uint32_t us) {
  for (int i = 0; i < 8; ++i)
    if (kCt[i] == us) return i;
  return -1;
}
uint32_t ct_us(uint8_t code) { return kCt[code & 7]; }

int avg_code(uint32_t n) {
  for (int i = 0; i < 8; ++i)
    if (kAvg[i] == n) return i;
  return -1;
}
uint16_t avg_n(uint8_t code) { return kAvg[code & 7]; }

uint16_t config_word(uint8_t ch_mask, uint8_t avg, uint8_t bus_ct, uint8_t shunt_ct,
                     uint8_t mode) {
  uint16_t w = 0;
  if (ch_mask & 1) w |= 1u << 14;
  if (ch_mask & 2) w |= 1u << 13;
  if (ch_mask & 4) w |= 1u << 12;
  w |= static_cast<uint16_t>((avg & 7) << 9);
  w |= static_cast<uint16_t>((bus_ct & 7) << 6);
  w |= static_cast<uint16_t>((shunt_ct & 7) << 3);
  w |= static_cast<uint16_t>(mode & 7);
  return w;
}

uint32_t Timing::slot_ns() const { return (ct_shunt_us + (bus_on ? ct_bus_us : 0)) * 1000u; }

uint32_t Timing::cycle_ns() const { return slot_ns() * kChannels * avg; }

uint32_t Timing::center_ns(uint8_t ch) const {
  const uint32_t pass = slot_ns() * kChannels;
  return (avg - 1) * pass / 2 + (ch - 1) * slot_ns() + ct_shunt_us * 500u;
}

uint32_t Timing::window_ns() const {
  return (avg - 1) * slot_ns() * kChannels + ct_shunt_us * 1000u;
}

}  // namespace ina3221

const char* range_name(uint8_t r) {
  switch (r) {
    case kRangeLow: return "LOW";
    case kRangeMid: return "MID";
    case kRangeHigh: return "HIGH";
    default: return "?";
  }
}

bool parse_range(const char* s, Range* out) {
  for (uint8_t r = 0; r <= kRangeHigh; ++r) {
    const char* n = range_name(r);
    size_t i = 0;
    while (s[i] && n[i] && toupper(static_cast<unsigned char>(s[i])) == n[i]) ++i;
    if (!s[i] && !n[i]) {
      *out = static_cast<Range>(r);
      return true;
    }
  }
  return false;
}

void write_ina_block(PacketWriter& w, const InaRecord* recs, size_t count) {
  int64_t t0 = count ? recs[0].t_ns : 0;
  for (size_t i = 1; i < count; ++i)
    if (recs[i].t_ns < t0) t0 = recs[i].t_ns;
  w.i64(t0);
  w.u16(static_cast<uint16_t>(count));
  w.u16(0);
  for (size_t i = 0; i < count; ++i) {
    const InaRecord& r = recs[i];
    w.u32(static_cast<uint32_t>(r.t_ns - t0));
    w.u8(r.channel);
    w.u8(r.range);
    w.u8(r.flags);
    w.u8(r.cycle);
    w.i16(r.shunt_raw);
    w.i16(r.bus_raw);
  }
}

}  // namespace ezpp
