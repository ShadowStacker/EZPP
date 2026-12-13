// Native unit tests for lib/ezpp_core. Run: pio test -e native
// Test vectors match app/tests/test_protocol.py and docs/spec.md §2.1.
#include <string.h>
#include <unity.h>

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
  return UNITY_END();
}
