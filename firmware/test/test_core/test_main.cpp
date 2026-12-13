// Native unit tests for lib/ezpp_core. Run: pio test -e native
// Test vectors match app/tests/test_protocol.py and docs/spec.md §2.1.
#include <string.h>
#include <unity.h>

#include "cmdline.h"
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
  return UNITY_END();
}
