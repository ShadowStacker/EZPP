// Native unit tests for lib/ezpp_core. Run: pio test -e native
// Test vectors match app/tests/test_protocol.py and docs/spec.md §2.1.
#include <string.h>
#include <unity.h>

#include "autorange.h"
#include "cmdline.h"
#include "ina3221.h"
#include "protocol.h"
#include "ringbuf.h"
#include "simwave.h"

using namespace ezpp;

void setUp() {}
void tearDown() {}

static void test_crc_check_value() {
  const char* s = "123456789";
  TEST_ASSERT_EQUAL_HEX16(0x29B1, crc16(reinterpret_cast<const uint8_t*>(s), 9));
}

static void test_golden_time_sync_packet() {
  const uint8_t expected[] = {0xa5, 0x5a, 0x01, 0x02, 0x08, 0x00, 0x01, 0x00, 0x00,
                              0xca, 0x9a, 0x3b, 0x00, 0x00, 0x00, 0x00, 0x20, 0xaa};
  uint8_t buf[64];
  PacketWriter w(buf, sizeof buf);
  w.begin(kTimeSync, 1);
  w.i64(1000000000LL);
  const size_t n = w.finish();
  TEST_ASSERT_EQUAL(sizeof expected, n);
  TEST_ASSERT_EQUAL_HEX8_ARRAY(expected, buf, n);
}

static void test_writer_overflow_returns_zero() {
  uint8_t buf[16];
  PacketWriter w(buf, sizeof buf);
  w.begin(kAcsBlock, 7);
  w.u64(1);
  w.u64(2);  // does not fit
  TEST_ASSERT_TRUE(w.overflowed());
  TEST_ASSERT_EQUAL(0, w.finish());
}

static void test_ring_fill_and_drain() {
  SpscRing<int, 4> r;
  for (int i = 0; i < 4; ++i) {
    int* s = r.write_slot();
    TEST_ASSERT_NOT_NULL(s);
    *s = i;
    r.commit();
  }
  TEST_ASSERT_NULL(r.write_slot());  // full
  for (int i = 0; i < 4; ++i) {
    const int* s = r.read_slot();
    TEST_ASSERT_NOT_NULL(s);
    TEST_ASSERT_EQUAL(i, *s);
    r.release();
  }
  TEST_ASSERT_NULL(r.read_slot());  // empty
}

static void test_line_assembler_and_parse() {
  LineAssembler a;
  const char* in = "acs:rate  50000\r\n";
  bool done = false;
  for (const char* p = in; *p; ++p) done = a.feed(*p);
  TEST_ASSERT_TRUE(done);
  char line[64];
  strcpy(line, a.line());
  Command c = parse_command(line);
  TEST_ASSERT_EQUAL_STRING("ACS:RATE", c.keyword);
  TEST_ASSERT_EQUAL(1, c.argc);
  uint32_t v = 0;
  TEST_ASSERT_TRUE(parse_u32(c.args[0], &v));
  TEST_ASSERT_EQUAL_UINT32(50000, v);
}

static void test_line_too_long() {
  LineAssembler a;
  for (size_t i = 0; i < kMaxLine + 10; ++i) a.feed('x');
  TEST_ASSERT_TRUE(a.feed('\n'));
  TEST_ASSERT_TRUE(a.overflowed());
}

static void test_parse_helpers() {
  uint32_t v;
  bool on;
  TEST_ASSERT_FALSE(parse_u32("12a", &v));
  TEST_ASSERT_FALSE(parse_u32("4294967296", &v));
  TEST_ASSERT_TRUE(parse_on_off("on", &on));
  TEST_ASSERT_TRUE(on);
  TEST_ASSERT_TRUE(keyword_is("stream?", "STREAM?"));
  TEST_ASSERT_FALSE(keyword_is("STREAM", "STREAM?"));
}

static void test_simwave_levels() {
  TEST_ASSERT_FLOAT_WITHIN(1e-9f, 12e-6f, sim_current_A(0));
  TEST_ASSERT_FLOAT_WITHIN(1e-6f, 122e-3f, sim_current_A(300));
  // Raw ADC count near 0 A is about 2069 (1.667 V of 3.3 V).
  uint32_t rng = 1;
  long sum = 0;
  for (int i = 0; i < 1000; ++i) sum += sim_acs_raw(static_cast<uint64_t>(i), 100000, &rng);
  TEST_ASSERT_INT_WITHIN(3, 2069, sum / 1000);
}


static void test_ina_config_word_and_codes() {
  using namespace ina3221;
  // Power-on default from the datasheet: all channels, 1.1 ms, shunt+bus continuous.
  TEST_ASSERT_EQUAL_HEX16(0x7127, config_word(7, 0, 4, 4, kModeShuntBusContinuous));
  TEST_ASSERT_EQUAL(3, ct_code(588));
  TEST_ASSERT_EQUAL(-1, ct_code(500));
  TEST_ASSERT_EQUAL(8244u, ct_us(7));
  TEST_ASSERT_EQUAL(2, avg_code(16));
  TEST_ASSERT_EQUAL(-1, avg_code(2));
  TEST_ASSERT_EQUAL_HEX8(0x05, shunt_reg(3));
  TEST_ASSERT_EQUAL_HEX8(0x04, bus_reg(2));
}

static void test_ina_raw_values() {
  using namespace ina3221;
  TEST_ASSERT_EQUAL_INT16(4095, to_raw(0x7FF8));
  TEST_ASSERT_EQUAL_INT16(-4096, to_raw(0x8000));
  TEST_ASSERT_EQUAL_INT16(-1, to_raw(0xFFF8));
  TEST_ASSERT_EQUAL_INT16(1, to_raw(0x0008));
  TEST_ASSERT_TRUE(overflowed(4095));
  TEST_ASSERT_TRUE(overflowed(-4096));
  TEST_ASSERT_FALSE(overflowed(4094));
}

static void test_ina_timing() {
  using namespace ina3221;
  Timing t{588, 140, 1, true};
  TEST_ASSERT_EQUAL_UINT32(2184000, t.cycle_ns());
  TEST_ASSERT_EQUAL_UINT32(294000, t.center_ns(1));
  TEST_ASSERT_EQUAL_UINT32(1022000, t.center_ns(2));
  TEST_ASSERT_EQUAL_UINT32(1750000, t.center_ns(3));
  TEST_ASSERT_EQUAL_UINT32(588000, t.window_ns());
  Timing a{588, 140, 4, true};
  TEST_ASSERT_EQUAL_UINT32(8736000, a.cycle_ns());
  TEST_ASSERT_EQUAL_UINT32(3276000 + 294000, a.center_ns(1));
  Timing s{1100, 8244, 1, false};  // bus off: bus conversion time does not count
  TEST_ASSERT_EQUAL_UINT32(3300000, s.cycle_ns());
}

static void test_ranges() {
  Range r;
  TEST_ASSERT_TRUE(parse_range("mid", &r));
  TEST_ASSERT_EQUAL(kRangeMid, r);
  TEST_ASSERT_FALSE(parse_range("MIDDLE", &r));
  TEST_ASSERT_FALSE(parse_range("", &r));
  TEST_ASSERT_EQUAL_STRING("HIGH", range_name(kRangeHigh));
  TEST_ASSERT_FALSE(range_bypass_lo(kRangeLow));
  TEST_ASSERT_TRUE(range_bypass_lo(kRangeMid));
  TEST_ASSERT_FALSE(range_bypass_mid(kRangeMid));
  TEST_ASSERT_TRUE(range_bypass_mid(kRangeHigh));
  TEST_ASSERT_TRUE(channel_in_circuit(1, kRangeHigh));
  TEST_ASSERT_FALSE(channel_in_circuit(2, kRangeHigh));
  TEST_ASSERT_TRUE(channel_in_circuit(2, kRangeMid));
  TEST_ASSERT_FALSE(channel_in_circuit(3, kRangeMid));
  TEST_ASSERT_TRUE(channel_in_circuit(3, kRangeLow));
}

static void test_ina_block_encoding() {
  InaRecord recs[2] = {
      {1000, 1, kRangeHigh, kInaValid | kInaBusValid, 7, -2, 500},
      {900, 2, kRangeHigh, kInaOverflow, 7, 4095, 0},
  };
  uint8_t buf[128];
  PacketWriter w(buf, sizeof buf);
  w.begin(kInaBlock, 3);
  write_ina_block(w, recs, 2);
  TEST_ASSERT_EQUAL(kInaBlockHeader + 2 * kInaRecordSize, w.payload_size());
  TEST_ASSERT_TRUE(w.finish() > 0);
  const uint8_t* p = buf + kHeaderSize;
  TEST_ASSERT_EQUAL_HEX8(0x84, p[0]);  // t0 = 900 = 0x384 (earliest record)
  TEST_ASSERT_EQUAL_HEX8(0x03, p[1]);
  TEST_ASSERT_EQUAL(2, p[8]);           // count
  const uint8_t rec0[12] = {100, 0, 0, 0, 1, 2, 0x09, 7, 0xFE, 0xFF, 0xF4, 0x01};
  TEST_ASSERT_EQUAL_HEX8_ARRAY(rec0, p + 12, 12);
  TEST_ASSERT_EQUAL(0, p[24]);          // second record dt = 0
}

static void test_sim_ina_model() {
  SimInaModel m;
  uint32_t rng = 1;
  int16_t sh[3], bus[3];
  sim_ina(m, 0.122f, kRangeHigh, &rng, sh, bus);
  TEST_ASSERT_INT_WITHIN(1, 305, sh[0]);   // 12.2 mV on 0.1 Ω
  TEST_ASSERT_INT_WITHIN(2, 173, sh[1]);   // 1 Ω bypassed by 60 mΩ
  sim_ina(m, 0.122f, kRangeLow, &rng, sh, bus);
  TEST_ASSERT_INT_WITHIN(1, 3050, sh[1]);  // 122 mV on 1 Ω
  TEST_ASSERT_EQUAL_INT16(4095, sh[2]);    // 10 Ω clamped at 0.35 V: ADC overflow
  TEST_ASSERT_INT_WITHIN(1, 439, bus[2]);  // 4.0 − drops ≈ 3.51 V
  sim_ina(m, 12e-6f, kRangeLow, &rng, sh, bus);
  TEST_ASSERT_INT_WITHIN(1, 3, sh[2]);     // 12 µA on 10 Ω = 120 µV = 3 counts
}

// ---- auto-ranging (same scenarios as app/tests/test_autorange.py)
static const float kOhm[3] = {0.1f, 1.0f, 10.0f};

static void make_cycle(InaRecord* r, Range rg, int16_t s1, int16_t s2, int16_t s3,
                       uint8_t extra = 0) {
  const int16_t s[3] = {s1, s2, s3};
  for (uint8_t i = 0; i < 3; ++i) {
    uint8_t f = kInaBusValid | extra;
    if (ina3221::overflowed(s[i])) f |= kInaOverflow;
    if (!(f & (kInaOverflow | kInaRangeSwitch))) f |= kInaValid;
    r[i] = InaRecord{0, static_cast<uint8_t>(i + 1), rg, f, 0, s[i], 0};
  }
}

static void test_join_cycle() {
  InaRecord r[3];
  make_cycle(r, kRangeLow, 3, 30, 300);  // 1.2 mA
  JoinResult j = join_cycle(r, 3, kOhm);
  TEST_ASSERT_TRUE(j.ok);
  TEST_ASSERT_EQUAL(3, j.ch);
  TEST_ASSERT_FLOAT_WITHIN(1e-6f, 1.2e-3f, j.amps);
  TEST_ASSERT_FALSE(j.overflow);
  make_cycle(r, kRangeLow, 305, 3050, 4095);  // 122 mA: CH3 overflows, CH2 takes over
  j = join_cycle(r, 3, kOhm);
  TEST_ASSERT_TRUE(j.ok && j.overflow);
  TEST_ASSERT_EQUAL(2, j.ch);
  TEST_ASSERT_FLOAT_WITHIN(1e-5f, 0.122f, j.amps);
  make_cycle(r, kRangeHigh, 305, 173, 182);  // bypassed channels are ignored
  j = join_cycle(r, 3, kOhm);
  TEST_ASSERT_EQUAL(1, j.ch);
  make_cycle(r, kRangeMid, 30, 300, 100, kInaRangeSwitch);
  j = join_cycle(r, 3, kOhm);
  TEST_ASSERT_FALSE(j.ok);
  TEST_ASSERT_TRUE(j.switching);
}

static void test_fast_target() {
  AutoRangeConfig c;
  TEST_ASSERT_EQUAL(kRangeLow, fast_target(c, kRangeLow, 0.011f));
  TEST_ASSERT_EQUAL(kRangeMid, fast_target(c, kRangeLow, 0.012f));
  TEST_ASSERT_EQUAL(kRangeHigh, fast_target(c, kRangeLow, 0.200f));
  TEST_ASSERT_EQUAL(kRangeMid, fast_target(c, kRangeMid, 0.100f));
  TEST_ASSERT_EQUAL(kRangeHigh, fast_target(c, kRangeMid, 0.140f));
  TEST_ASSERT_EQUAL(kRangeHigh, fast_target(c, kRangeHigh, 0.0f));  // never down
}

static JoinResult joined(float amps, bool ok = true, bool overflow = false) {
  return JoinResult{ok, static_cast<uint8_t>(ok ? 1 : 0), amps, overflow, false};
}

static void test_autoranger_up_and_down_with_hold() {
  AutoRanger a;
  const int64_t ms = 1000000;
  TEST_ASSERT_EQUAL(kRangeLow, a.on_cycle(kRangeLow, joined(5e-3f), 0));
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeLow, joined(7e-3f), 2 * ms));
  TEST_ASSERT_EQUAL(kRangeHigh, a.on_cycle(kRangeLow, joined(0.122f), 2 * ms));  // straight up
  a.note_switch(3 * ms);
  // Below 60 mA in HIGH: down to MID only after 5 ms below and 5 ms since the switch.
  TEST_ASSERT_EQUAL(kRangeHigh, a.on_cycle(kRangeHigh, joined(0.01f), 4 * ms));
  TEST_ASSERT_EQUAL(kRangeHigh, a.on_cycle(kRangeHigh, joined(0.01f), 8 * ms));
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeHigh, joined(0.01f), 9 * ms));
  a.note_switch(9 * ms);
  // A sample above the down threshold restarts the hold.
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeMid, joined(1e-3f), 12 * ms));
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeMid, joined(5e-3f), 15 * ms));
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeMid, joined(1e-3f), 16 * ms));
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeMid, joined(1e-3f), 20 * ms));
  TEST_ASSERT_EQUAL(kRangeLow, a.on_cycle(kRangeMid, joined(1e-3f), 21 * ms));
}

static void test_autoranger_overflow_and_switching() {
  AutoRanger a;
  // Overflow of the range's own shunt moves up even if the fallback reads low.
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeLow, joined(0.005f, true, true), 0));
  // Nothing usable in HIGH (over 1.6 A): stay.
  TEST_ASSERT_EQUAL(kRangeHigh, a.on_cycle(kRangeHigh, joined(0, false, true), 0));
  // A cycle measured during a switch carries no information.
  JoinResult sw{false, 0, 0, false, true};
  TEST_ASSERT_EQUAL(kRangeMid, a.on_cycle(kRangeMid, sw, 100000000));
}

static void test_acs_zero_tracker() {
  AcsZeroTracker z(2068.2f, 330.9f);
  TEST_ASSERT_FALSE(z.converged());
  for (int i = 0; i < 40; ++i) z.update(2080.0f + 0.01f * 330.9f, 0.01f);  // offset +11.8 counts
  TEST_ASSERT_TRUE(z.converged());
  TEST_ASSERT_FLOAT_WITHIN(0.01f, 2080.0f, z.zero_counts());
  z.update(2080.0f + 50.0f, 0.0f);  // wild outlier ignored once settled
  TEST_ASSERT_FLOAT_WITHIN(0.01f, 2080.0f, z.zero_counts());
  TEST_ASSERT_FLOAT_WITHIN(0.01f, 2080.0f + 0.012f * 330.9f, z.counts_for(0.012f));
}

int main(int, char**) {
  UNITY_BEGIN();
  RUN_TEST(test_crc_check_value);
  RUN_TEST(test_golden_time_sync_packet);
  RUN_TEST(test_writer_overflow_returns_zero);
  RUN_TEST(test_ring_fill_and_drain);
  RUN_TEST(test_line_assembler_and_parse);
  RUN_TEST(test_line_too_long);
  RUN_TEST(test_parse_helpers);
  RUN_TEST(test_simwave_levels);
  RUN_TEST(test_ina_config_word_and_codes);
  RUN_TEST(test_ina_raw_values);
  RUN_TEST(test_ina_timing);
  RUN_TEST(test_ranges);
  RUN_TEST(test_ina_block_encoding);
  RUN_TEST(test_sim_ina_model);
  RUN_TEST(test_join_cycle);
  RUN_TEST(test_fast_target);
  RUN_TEST(test_autoranger_up_and_down_with_hold);
  RUN_TEST(test_autoranger_overflow_and_switching);
  RUN_TEST(test_acs_zero_tracker);
  return UNITY_END();
}
