#include "commands.h"

#include <Arduino.h>
#include <stdio.h>

#include "acs_sampler.h"
#include "cmdline.h"
#include "config.h"
#include "device.h"
#include "protocol.h"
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
  char buf[600];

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
    snprintf(buf, sizeof buf, "%lu,%lu,%lu,%u,%.1f",
             static_cast<unsigned long>(stream::packets_sent()),
             static_cast<unsigned long>(stream::packets_dropped()),
             static_cast<unsigned long>(acs::overruns()), stream::buffer_fill_permille(),
             static_cast<double>(device::temperature_c()));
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
  } else if (keyword_is(k, "RANGE") || keyword_is(k, "RANGE?") || keyword_is(k, "DUT:PWR") ||
             keyword_is(k, "INA:MODE") || keyword_is(k, "CAL:ZERO") ||
             keyword_is(k, "UART:BAUD")) {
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
