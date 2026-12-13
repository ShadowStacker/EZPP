#include "dut_power.h"

#include <Arduino.h>

#include "config.h"
#include "events.h"
#include "protocol.h"
#include "timebase.h"

namespace dut {
namespace {
volatile bool g_on = true;
volatile bool g_fault = false;
volatile int32_t g_fault_ma = 0;
uint32_t g_limit_ma = cfg::kDutLimitDefaultMa;
uint32_t g_on_at_ms = 0;
bool g_cycling = false;

void drive(bool on) {
  digitalWriteFast(cfg::kPinDutPower, on ? HIGH : LOW);
  g_on = on;
  events::push(ezpp::kEvDutPower, on ? 1 : 0, 0, 0, timebase::now_ns());
}
}  // namespace

void begin() {
  pinMode(cfg::kPinDutPower, OUTPUT);
  digitalWriteFast(cfg::kPinDutPower, HIGH);
  g_on = true;
}

bool on() { return g_on; }

void set(bool on) {
  g_cycling = false;
  if (on) g_fault = false;
  if (on != g_on) drive(on);
}

void cycle(uint32_t off_ms) {
  set(false);
  g_cycling = true;
  g_on_at_ms = millis() + off_ms;
}

void service() {
  if (g_cycling && static_cast<int32_t>(millis() - g_on_at_ms) >= 0) set(true);
}

void trip_overcurrent(int32_t milliamps) {
  if (!g_on) return;
  digitalWriteFast(cfg::kPinDutPower, LOW);  // first, before anything else
  g_on = false;
  g_fault = true;
  g_fault_ma = milliamps;
  g_cycling = false;
  const int64_t t = timebase::now_ns();
  events::push(ezpp::kEvFault, ezpp::kFaultOvercurrent, 0, milliamps, t);
  events::push(ezpp::kEvDutPower, 0, 0, 0, t);
}

bool fault() { return g_fault; }
int32_t fault_milliamps() { return g_fault_ma; }
uint32_t limit_mA() { return g_limit_ma; }
void set_limit_mA(uint32_t ma) { g_limit_ma = ma; }

}  // namespace dut
