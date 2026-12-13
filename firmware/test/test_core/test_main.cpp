// Native unit tests for lib/ezpp_core. Run: pio test -e native
// Test vectors match app/tests/test_protocol.py and docs/spec.md §2.1.
#include <string.h>
#include <unity.h>

#include "autorange.h"
#include "calibration.h"
#include "cmdline.h"
#include "ina3221.h"
#include "ltc4150.h"
#include "protocol.h"
#include "ringbuf.h"
#include "simwave.h"
#include "trigger.h"
#include "uartlog.h"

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

static void test_uart_line_builder() {
  UartLineBuilder b;
  const char* in = "\0\0DEBUG | hello\r\n\r\nnext";
  int64_t t = 1000;
  int lines = 0;
  for (size_t i = 0; i < 23; ++i, t += 87) {
    if (b.feed(static_cast<uint8_t>(in[i]), t)) {
      ++lines;
      TEST_ASSERT_EQUAL_STRING("DEBUG | hello", b.text());
      TEST_ASSERT_EQUAL(13, b.length());
      TEST_ASSERT_EQUAL_INT64(1000 + 2 * 87, b.t_ns());  // first non-NUL byte
      TEST_ASSERT_EQUAL_UINT8(0, b.flags());
      b.clear();
    }
  }
  TEST_ASSERT_EQUAL(1, lines);  // the empty line is skipped
  TEST_ASSERT_TRUE(b.pending());
  TEST_ASSERT_FALSE(b.idle(t + 1000, 200000000));
  TEST_ASSERT_TRUE(b.idle(t + 300000000, 200000000));  // "next", unfinished
  TEST_ASSERT_EQUAL_STRING("next", b.text());
  TEST_ASSERT_EQUAL_UINT8(kUartPartial, b.flags());
  b.clear();
  // A line longer than the limit is cut, then continues
  size_t cuts = 0;
  for (size_t i = 0; i < kUartMaxLine + 10; ++i) {
    if (b.feed('x', i)) {
      ++cuts;
      TEST_ASSERT_EQUAL(kUartMaxLine, b.length());
      TEST_ASSERT_EQUAL_UINT8(kUartPartial, b.flags());
      b.clear();
    }
  }
  TEST_ASSERT_EQUAL(1, cuts);
  TEST_ASSERT_TRUE(b.feed('\n', 0));
  TEST_ASSERT_EQUAL(10, b.length());
  TEST_ASSERT_EQUAL_INT64(kUartMaxLine, b.t_ns());
}

static void test_uart_line_golden_packet() {
  // Same bytes as app/tests/test_protocol.py::test_uart_line_golden_bytes
  const uint8_t expected[] = {0xa5, 0x5a, 0x01, 0x30, 0x0c, 0x00, 0x05, 0x00, 0x00, 0xca,
                              0x9a, 0x3b, 0x00, 0x00, 0x00, 0x00, 0x02, 0x00, 0x48, 0x69};
  uint8_t buf[64];
  PacketWriter w(buf, sizeof buf);
  w.begin(kUartLine, 5);
  write_uart_line(w, 1000000000LL, kUartSimulated, "Hi", 2);
  const size_t n = w.finish();
  TEST_ASSERT_EQUAL(sizeof expected + 2, n);
  TEST_ASSERT_EQUAL_HEX8_ARRAY(expected, buf, sizeof expected);
  TEST_ASSERT_EQUAL_HEX16(crc16(buf, sizeof expected), buf[n - 2] | (buf[n - 1] << 8));
}

static void test_ltc4150() {
  const double per_tick = ltc_coulombs_per_tick(0.05);
  TEST_ASSERT_DOUBLE_WITHIN(1e-4, 0.61444, per_tick);
  TEST_ASSERT_DOUBLE_WITHIN(1e-4, 0.17068, per_tick / 3.6);  // mAh
  LtcSim sim(per_tick);
  // 1 A for 2 s at 1 kHz: 3 ticks (3.25 expected)
  int ticks = 0;
  for (int i = 0; i < 2000; ++i) ticks += sim.add(1.0, 1e-3);
  TEST_ASSERT_EQUAL(3, ticks);
  TEST_ASSERT_DOUBLE_WITHIN(1e-6, 2.0 - 3 * per_tick, sim.accumulated());
  LtcCounts c;
  c.tick(true);
  c.tick(true);
  c.tick(false);
  TEST_ASSERT_EQUAL_INT32(1, c.net);
  TEST_ASSERT_EQUAL_UINT32(2, c.discharge);
  TEST_ASSERT_EQUAL_UINT32(1, c.charge);
}

static void test_sim_activity() {
  // Sorted, and markers line up with the current waveform.
  for (size_t i = 1; i < sim_activity_count(); ++i)
    TEST_ASSERT_TRUE(sim_activity(i - 1).ms <= sim_activity(i).ms);
  int tx_up = -1, tx_down = -1;
  for (size_t i = 0; i < sim_activity_count(); ++i) {
    const SimActivity& a = sim_activity(i);
    if (a.kind == kSimActMarker && a.arg == 0) (a.level ? tx_up : tx_down) = a.ms;
  }
  TEST_ASSERT_EQUAL(864, tx_up);
  TEST_ASSERT_EQUAL(1784, tx_down);
  TEST_ASSERT_EQUAL_FLOAT(122e-3f, sim_current_A(tx_up / 4));
  TEST_ASSERT_EQUAL_FLOAT(9e-3f, sim_current_A(tx_down / 4));
  // Golden lines, shared with app/tests/test_uartlog.py
  char line[160];
  sim_log_line(kSimLineStartTx, 3, 3723456, line, sizeof line);
  TEST_ASSERT_EQUAL_STRING("DEBUG | 01:02:03 3723 [RadioIf] Started Tx (id=0xe58cf102 len=48)", line);
  sim_log_line(kSimLineRx, 3, 3725000, line, sizeof line);
  TEST_ASSERT_EQUAL_STRING(
      "INFO  | 01:02:05 3725 [RadioIf] Lora RX (id=0xbfd6ab58 from=!a3f2c1d0 hop_lim=2 rssi=-93)",
      line);
}

static void test_calibration_round_trip() {
  CalData c;
  c.date_unix = 1765584000;
  c.ina_gain[2] = 0.99547f;
  c.ina_offset_A[2] = 3.8e-6f;
  c.acs_sens_V_per_A = 0.4028f;
  c.acs_zero_V = 2.4973f;
  c.vbus_gain = 1.003f;
  cal_set_note(&c, "Fluke 87V \"x\"\n");
  TEST_ASSERT_EQUAL_STRING("Fluke 87V x", c.note);
  uint8_t buf[kCalBytes];
  TEST_ASSERT_EQUAL(82, kCalBytes);
  TEST_ASSERT_EQUAL(kCalBytes, cal_encode(c, buf, sizeof buf));
  TEST_ASSERT_EQUAL_HEX8_ARRAY("EZCL", buf, 4);  // magic, little-endian
  CalData d;
  TEST_ASSERT_EQUAL(kCalOk, cal_decode(buf, sizeof buf, &d));
  TEST_ASSERT_EQUAL_UINT32(1765584000u, d.date_unix);
  TEST_ASSERT_EQUAL_FLOAT(0.99547f, d.ina_gain[2]);
  TEST_ASSERT_EQUAL_FLOAT(3.8e-6f, d.ina_offset_A[2]);
  TEST_ASSERT_EQUAL_FLOAT(0.4028f, d.acs_sens_V_per_A);
  TEST_ASSERT_EQUAL_STRING("Fluke 87V x", d.note);
  // Corruption, erased EEPROM, other versions and nonsense are refused
  CalData keep;
  buf[20] ^= 1;
  TEST_ASSERT_EQUAL(kCalBadCrc, cal_decode(buf, sizeof buf, &keep));
  TEST_ASSERT_EQUAL_FLOAT(1.0f, keep.ina_gain[0]);  // unchanged
  uint8_t blank[kCalBytes];
  memset(blank, 0xFF, sizeof blank);
  TEST_ASSERT_EQUAL(kCalBlank, cal_decode(blank, sizeof blank, &keep));
  cal_encode(c, buf, sizeof buf);
  buf[4] = 2;  // version 2
  TEST_ASSERT_EQUAL(kCalBadVersion, cal_decode(buf, sizeof buf, &keep));
  c.ina_gain[0] = 1.5f;
  cal_encode(c, buf, sizeof buf);
  TEST_ASSERT_EQUAL(kCalImplausible, cal_decode(buf, sizeof buf, &keep));
  TEST_ASSERT_FALSE(cal_acs_ok(2.5f, 0.2f));
  TEST_ASSERT_FALSE(cal_offset_ok(0.1f));
  TEST_ASSERT_TRUE(cal_valid(CalData()));
}

static void test_calibration_json_and_floats() {
  CalData c;
  c.ina_gain[1] = 0.99307f;
  cal_set_note(&c, "bench");
  char json[512];
  cal_to_json(c, "eeprom", "ok", json, sizeof json);
  TEST_ASSERT_NOT_NULL(strstr(json, "\"eeprom\":\"ok\""));
  TEST_ASSERT_NOT_NULL(strstr(json, "\"source\":\"eeprom\""));
  TEST_ASSERT_NOT_NULL(strstr(json, "{\"ch\":2,\"gain\":0.99307,\"offset_A\":0}"));
  TEST_ASSERT_NOT_NULL(strstr(json, "\"acs\":{\"zero_V\":2.5,\"sens_V_per_A\":0.4}"));
  TEST_ASSERT_NOT_NULL(strstr(json, "\"note\":\"bench\""));
  float f = 0;
  TEST_ASSERT_TRUE(parse_float("-1.5e-3", &f));
  TEST_ASSERT_EQUAL_FLOAT(-1.5e-3f, f);
  TEST_ASSERT_TRUE(parse_float("2", &f));
  TEST_ASSERT_FALSE(parse_float("2x", &f));
  TEST_ASSERT_FALSE(parse_float("nan", &f));
  TEST_ASSERT_FALSE(parse_float("", &f));
}

static void test_trigger_rise_hysteresis_holdoff() {
  TriggerDetector d;
  d.configure(kTrigRise, 0.050f, 0.005f, 0, 100, kTrigNormal);
  d.arm();
  const float v[] = {0.060f, 0.0f, 0.051f, 0.047f, 0.052f, 0.040f, 0.060f, 0.0f, 0.06f};
  // already high at the start: no edge; then rise at t=2; 0.047 is inside the
  // hysteresis, so 0.052 at t=4 is no new edge; 0.040 resets; t=6 is inside
  // the 100-unit hold-off; t=208 fires again.
  const int64_t t[] = {0, 1, 2, 3, 4, 5, 6, 7, 208};
  int fires = 0;
  int64_t when[4];
  for (int i = 0; i < 9; ++i) {
    TrigFire f = d.feed(v[i], t[i]);
    if (f.fired) when[fires++] = f.t;
  }
  TEST_ASSERT_EQUAL(2, fires);
  TEST_ASSERT_EQUAL_INT64(2, when[0]);
  TEST_ASSERT_EQUAL_INT64(208, when[1]);
  TEST_ASSERT_EQUAL_UINT32(2, d.count());
}

static void test_trigger_fall_single_and_disarmed() {
  TriggerDetector d;
  d.configure(kTrigFall, 3.0f, 0.05f, 0, 0, kTrigSingle);
  TEST_ASSERT_FALSE(d.feed(3.3f, 0).fired);
  TEST_ASSERT_FALSE(d.feed(2.9f, 1).fired);  // not armed
  d.arm();
  TEST_ASSERT_FALSE(d.feed(3.2f, 2).fired);
  TrigFire f = d.feed(2.95f, 3);
  TEST_ASSERT_TRUE(f.fired);
  TEST_ASSERT_EQUAL_INT64(3, f.t);
  TEST_ASSERT_FALSE(d.armed());              // SINGLE: disarmed after one
  d.feed(3.3f, 4);
  TEST_ASSERT_FALSE(d.feed(2.0f, 5).fired);
}

static void test_trigger_pulse_width() {
  TriggerDetector longer, shorter;
  longer.configure(kTrigLonger, 0.5f, 0.0f, 10, 0, kTrigNormal);
  shorter.configure(kTrigShorter, 0.5f, 0.0f, 10, 0, kTrigNormal);
  longer.arm();
  shorter.arm();
  // pulses (digital 0/1): 5 units wide at t=100, 20 units wide at t=200
  const int64_t t[] = {0, 100, 105, 200, 220};
  const float v[] = {0, 1, 0, 1, 0};
  int nl = 0, ns = 0;
  TrigFire fl, fs;
  for (int i = 0; i < 5; ++i) {
    TrigFire a = longer.feed(v[i], t[i]);
    TrigFire b = shorter.feed(v[i], t[i]);
    if (i == 3) {  // between values: the long pulse is recognised by poll()
      TrigFire p = longer.poll(212);
      if (p.fired) { ++nl; fl = p; }
      shorter.poll(212);
    }
    if (a.fired) { ++nl; fl = a; }
    if (b.fired) { ++ns; fs = b; }
  }
  TEST_ASSERT_EQUAL(1, nl);
  TEST_ASSERT_EQUAL_INT64(200, fl.t);   // the pulse's start
  TEST_ASSERT_EQUAL_INT64(10, fl.width);
  TEST_ASSERT_EQUAL(1, ns);
  TEST_ASSERT_EQUAL_INT64(100, fs.t);
  TEST_ASSERT_EQUAL_INT64(5, fs.width);
  uint8_t c = 9;
  TEST_ASSERT_TRUE(parse_trig_cond("longer", &c));
  TEST_ASSERT_EQUAL_UINT8(kTrigLonger, c);
  TEST_ASSERT_EQUAL_STRING("SHORTER", trig_cond_name(kTrigShorter));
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
  RUN_TEST(test_uart_line_builder);
  RUN_TEST(test_uart_line_golden_packet);
  RUN_TEST(test_ltc4150);
  RUN_TEST(test_sim_activity);
  RUN_TEST(test_calibration_round_trip);
  RUN_TEST(test_calibration_json_and_floats);
  RUN_TEST(test_trigger_rise_hysteresis_holdoff);
  RUN_TEST(test_trigger_fall_single_and_disarmed);
  RUN_TEST(test_trigger_pulse_width);
  return UNITY_END();
}
