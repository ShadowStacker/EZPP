#include "commands.h"

#include <Arduino.h>
#include <stdio.h>

#include "acs_sampler.h"
#include "cmdline.h"
#include "config.h"
#include "device.h"
#include "dut_power.h"
#include "dut_uart.h"
#include "ina3221.h"
#include "ina_reader.h"
#include "ltc.h"
#include "markers.h"
#include "protocol.h"
#include "range.h"
#include "ranging.h"
#include "stream.h"

namespace commands {
namespace {
using ezpp::keyword_is;

ezpp::LineAssembler g_line;

void ok() { Serial.print("OK\n"); }
void ok(const char* data) {
  Serial.print("OK ");
  Serial.print(data);
  Serial.print('\n');
}
void ok(uint32_t v) {
  char b[16];
  snprintf(b, sizeof b, "%lu", static_cast<unsigned long>(v));
  ok(b);
}
void err(int code, const char* msg) {
  char b[96];
  snprintf(b, sizeof b, "ERR %d %s\n", code, msg);
  Serial.print(b);
}

bool need_args(const ezpp::Command& c, size_t n) {
  if (c.argc < n) {
    err(100, "missing argument");
    return false;
  }
  return true;
}

void handle(char* line) {
  const ezpp::Command c = ezpp::parse_command(line);
  const char* k = c.keyword;
  if (!*k) return;  // empty line: no reply
  auto& s = device::settings();
  char buf[2400];

  if (keyword_is(k, "*IDN?")) {
    snprintf(buf, sizeof buf, "EZPP,%s,%s,%s", device::board(), device::serial_number(),
             EZPP_FW_VERSION);
    ok(buf);
  } else if (keyword_is(k, "SYS:VER?")) {
    snprintf(buf, sizeof buf, "%u,%s", ezpp::kProtoVersion, EZPP_FW_VERSION);
    ok(buf);
  } else if (keyword_is(k, "SYS:DESC?")) {
    device::descriptor_json(buf, sizeof buf);
    ok(buf);
  } else if (keyword_is(k, "SYS:STATUS?")) {
    snprintf(buf, sizeof buf, "%lu,%lu,%lu,%u,%.1f,%lu",
             static_cast<unsigned long>(stream::packets_sent()),
             static_cast<unsigned long>(stream::packets_dropped()),
             static_cast<unsigned long>(acs::overruns()), stream::buffer_fill_permille(),
             static_cast<double>(device::temperature_c()),
             static_cast<unsigned long>(ina::missed_cycles()));
    ok(buf);
  } else if (keyword_is(k, "STREAM")) {
    if (!need_args(c, 1)) return;
    if (keyword_is(c.args[0], "START")) {
      stream::start() ? ok() : err(104, "sample timer did not start");
    } else if (keyword_is(c.args[0], "STOP")) {
      stream::stop();
      ok();
    } else {
      err(102, "expected START or STOP");
    }
  } else if (keyword_is(k, "STREAM?")) {
    ok(stream::active() ? "1" : "0");
  } else if (keyword_is(k, "ACS:RATE")) {
    uint32_t v;
    if (!need_args(c, 1)) return;
    if (stream::active()) return err(103, "stop the stream first");
    if (!ezpp::parse_u32(c.args[0], &v) || v < cfg::kAcsRateMin || v > cfg::kAcsRateMax)
      return err(102, "rate must be 1000..250000");
    s.acs_rate_hz = v;
    ok();
  } else if (keyword_is(k, "ACS:RATE?")) {
    ok(acs::running() ? acs::actual_rate_hz() : s.acs_rate_hz);
  } else if (keyword_is(k, "ACS:AVG")) {
    uint32_t v;
    if (!need_args(c, 1)) return;
    if (stream::active()) return err(103, "stop the stream first");
    if (!ezpp::parse_u32(c.args[0], &v) || !(v == 1 || v == 4 || v == 8 || v == 16 || v == 32))
      return err(102, "averaging must be 1, 4, 8, 16 or 32");
    s.acs_avg = static_cast<uint8_t>(v);
    ok();
  } else if (keyword_is(k, "ACS:AVG?")) {
    ok(s.acs_avg);
  } else if (keyword_is(k, "SIM")) {
    bool on;
    if (!need_args(c, 1)) return;
    if (stream::active()) return err(103, "stop the stream first");
    if (!ezpp::parse_on_off(c.args[0], &on)) return err(102, "expected ON or OFF");
    s.sim = on;
    ok();
  } else if (keyword_is(k, "SIM?")) {
    ok(s.sim ? "1" : "0");
  } else if (keyword_is(k, "RANGE")) {
    ezpp::Range r;
    if (!need_args(c, 1)) return;
    if (keyword_is(c.args[0], "AUTO")) {
      if (!ina::present() && !s.sim) return err(103, "auto-ranging needs the INA3221");
      range::set_auto(true);
    } else if (ezpp::parse_range(c.args[0], &r)) {
      range::set(r);  // manual: auto-ranging off
    } else {
      return err(102, "expected AUTO, LOW, MID or HIGH");
    }
    ranging::refresh_limits();
    ok();
  } else if (keyword_is(k, "RANGE?")) {
    ok(ezpp::range_name(range::current()));
  } else if (keyword_is(k, "RANGE:AUTO?")) {
    ok(range::is_auto() ? "1" : "0");
  } else if (keyword_is(k, "DUT:PWR")) {
    uint32_t ms = cfg::kDutCycleDefaultMs;
    bool on;
    if (!need_args(c, 1)) return;
    if (keyword_is(c.args[0], "CYCLE")) {
      if (c.argc > 1 && (!ezpp::parse_u32(c.args[1], &ms) || ms < 10 || ms > 60000))
        return err(102, "off time must be 10..60000 ms");
      dut::cycle(ms);
    } else if (ezpp::parse_on_off(c.args[0], &on)) {
      dut::set(on);
    } else {
      return err(102, "expected ON, OFF or CYCLE");
    }
    ok();
  } else if (keyword_is(k, "DUT:PWR?")) {
    ok(dut::on() ? "1" : "0");
  } else if (keyword_is(k, "DUT:LIMIT")) {
    uint32_t v;
    if (!need_args(c, 1)) return;
    if (!ezpp::parse_u32(c.args[0], &v) || v < cfg::kDutLimitMinMa || v > cfg::kDutLimitMaxMa)
      return err(102, "limit must be 50..3000 mA");
    dut::set_limit_mA(v);
    ranging::refresh_limits();
    ok();
  } else if (keyword_is(k, "DUT:LIMIT?")) {
    ok(dut::limit_mA());
  } else if (keyword_is(k, "DUT:FAULT?")) {
    if (!dut::fault()) return ok("0");
    snprintf(buf, sizeof buf, "1,%ld", static_cast<long>(dut::fault_milliamps()));
    ok(buf);
  } else if (keyword_is(k, "SIM:LOAD")) {
    uint32_t v;
    if (!need_args(c, 1)) return;
    if (!ezpp::parse_u32(c.args[0], &v) || v > 3000) return err(102, "load must be 0..3000 mA");
    acs::set_sim_load_A(v * 1e-3f);
    ok();
  } else if (keyword_is(k, "SIM:LOAD?")) {
    ok(static_cast<uint32_t>(lroundf(acs::sim_load_A() * 1000)));
  } else if (keyword_is(k, "INA?")) {
    snprintf(buf, sizeof buf, "%d,%lu,%lu", ina::present() ? 1 : 0,
             static_cast<unsigned long>(ina::missed_cycles()),
             static_cast<unsigned long>(ina::i2c_errors()));
    ok(buf);
  } else if (keyword_is(k, "INA:READ?")) {
    int16_t sh[3], bus[3];
    if (!ina::read_now(sh, bus)) return err(104, "INA3221 not found or not answering");
    snprintf(buf, sizeof buf, "%.3f,%.3f,%.3f,%.3f,%.3f,%.3f", sh[0] * 0.04, sh[1] * 0.04,
             sh[2] * 0.04, bus[0] * 0.008, bus[1] * 0.008, bus[2] * 0.008);
    ok(buf);
  } else if (keyword_is(k, "INA:CT") || keyword_is(k, "INA:AVG") || keyword_is(k, "INA:BUS")) {
    if (!need_args(c, 1)) return;
    if (stream::active()) return err(103, "stop the stream first");
    ina::Settings& is = ina::settings();
    uint32_t v, v2;
    bool on;
    if (keyword_is(k, "INA:CT")) {
      if (!ezpp::parse_u32(c.args[0], &v) || ezpp::ina3221::ct_code(v) < 0)
        return err(102, "conversion time must be 140, 204, 332, 588, 1100, 2116, 4156 or 8244");
      if (v < cfg::kInaCtShuntMinUs) return err(102, "shunt conversion time must be at least 332");
      v2 = is.ct_bus_us;
      if (c.argc > 1 && (!ezpp::parse_u32(c.args[1], &v2) || ezpp::ina3221::ct_code(v2) < 0))
        return err(102, "bus conversion time must be 140, 204, 332, 588, 1100, 2116, 4156 or 8244");
      is.ct_shunt_us = v;
      is.ct_bus_us = v2;
    } else if (keyword_is(k, "INA:AVG")) {
      if (!ezpp::parse_u32(c.args[0], &v) || ezpp::ina3221::avg_code(v) < 0)
        return err(102, "averaging must be 1, 4, 16, 64, 128, 256, 512 or 1024");
      is.avg = static_cast<uint16_t>(v);
    } else {
      if (!ezpp::parse_on_off(c.args[0], &on)) return err(102, "expected ON or OFF");
      is.bus_on = on;
    }
    if (ina::present() && !ina::configure()) return err(104, "INA3221 did not accept the setting");
    ok();
  } else if (keyword_is(k, "INA:CT?")) {
    snprintf(buf, sizeof buf, "%lu,%lu", static_cast<unsigned long>(ina::settings().ct_shunt_us),
             static_cast<unsigned long>(ina::settings().ct_bus_us));
    ok(buf);
  } else if (keyword_is(k, "INA:AVG?")) {
    ok(ina::settings().avg);
  } else if (keyword_is(k, "INA:BUS?")) {
    ok(ina::settings().bus_on ? "1" : "0");
  } else if (keyword_is(k, "LTC?")) {
    const ezpp::LtcCounts lc = ltc::counts();
    snprintf(buf, sizeof buf, "%ld,%lu,%lu", static_cast<long>(lc.net),
             static_cast<unsigned long>(lc.discharge), static_cast<unsigned long>(lc.charge));
    ok(buf);
  } else if (keyword_is(k, "MARK:EN")) {
    uint32_t v;
    if (!need_args(c, 1)) return;
    if (!ezpp::parse_u32(c.args[0], &v) || v > 15) return err(102, "mask must be 0..15 (bit i = Mi)");
    markers::set_enabled(static_cast<uint8_t>(v));
    ok();
  } else if (keyword_is(k, "MARK:EN?")) {
    ok(markers::enabled());
  } else if (keyword_is(k, "MARK?")) {
    char* p = buf;
    for (uint8_t i = 0; i < markers::kCount; ++i) {
      const int l = markers::level(i);
      if (i) *p++ = ',';
      *p++ = l < 0 ? '-' : static_cast<char>('0' + l);
    }
    *p = 0;
    ok(buf);
  } else if (keyword_is(k, "UART")) {
    bool on;
    if (!need_args(c, 1)) return;
    if (!ezpp::parse_on_off(c.args[0], &on)) return err(102, "expected ON or OFF");
    dut_uart::set_on(on);
    ok();
  } else if (keyword_is(k, "UART?")) {
    snprintf(buf, sizeof buf, "%d,%lu,%lu,%lu", dut_uart::on() ? 1 : 0,
             static_cast<unsigned long>(dut_uart::baud()),
             static_cast<unsigned long>(dut_uart::lines()),
             static_cast<unsigned long>(dut_uart::bytes()));
    ok(buf);
  } else if (keyword_is(k, "UART:BAUD")) {
    uint32_t v;
    if (!need_args(c, 1)) return;
    if (!ezpp::parse_u32(c.args[0], &v) || !dut_uart::set_baud(v))
      return err(102, "baud must be 300..3000000");
    ok();
  } else if (keyword_is(k, "UART:BAUD?")) {
    ok(dut_uart::baud());
  } else if (keyword_is(k, "UART:LAST?")) {
    const char* last = dut_uart::last_line();
    *last ? ok(last) : ok();
  } else if (keyword_is(k, "CAL:ZERO")) {
    err(105, "not implemented yet");
  } else {
    err(101, "unknown command");
  }
}
}  // namespace

void begin() { Serial.begin(0); }

void poll() {
  while (Serial.available() > 0) {
    const char ch = static_cast<char>(Serial.read());
    if (g_line.feed(ch)) {
      if (g_line.overflowed()) {
        err(100, "line too long");
      } else {
        handle(const_cast<char*>(g_line.line()));
      }
      g_line.reset();
    }
  }
}

}  // namespace commands
