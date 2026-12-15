#include "dut_uart.h"

#include <Arduino.h>
#include <string.h>

#include "config.h"
#include "stream.h"
#include "timebase.h"
#include "uartlog.h"

namespace dut_uart {
namespace {
bool g_on = false;
bool g_sim = false;
uint32_t g_baud = cfg::kDutUartBaudDefault;
uint32_t g_lines = 0;
uint32_t g_bytes = 0;
ezpp::UartLineBuilder g_b;
char g_last[ezpp::kUartMaxLine + 1] = {0};
uint8_t g_rx[cfg::kDutUartRxBuffer];

void open_port() {
  Serial1.addMemoryForRead(g_rx, sizeof g_rx);
  Serial1.begin(g_baud);
  // The core gives RX a 22 kΩ pull-up. Through the DUT's TX pin that would
  // feed current into the DUT from outside the measured path (or back-power
  // it while switched off), so the pad is reconfigured without any pull.
  *portControlRegister(cfg::kPinDutRx) = IOMUXC_PAD_DSE(7) | IOMUXC_PAD_HYS;
  pinMode(1, INPUT_DISABLE);  // TX1 is never driven
  g_b.clear();
}

void close_port() {
  Serial1.end();
  pinMode(cfg::kPinDutRx, INPUT_DISABLE);
  g_b.clear();
}

void finish(const char* text, size_t len, int64_t t_ns, uint8_t flags) {
  ++g_lines;
  memcpy(g_last, text, len);
  g_last[len] = 0;
  stream::uart_line(t_ns, flags, text, len);
}
}  // namespace

void begin() { pinMode(cfg::kPinDutRx, INPUT_DISABLE); }

void set_on(bool on) {
  if (on == g_on) return;
  g_on = on;
  if (g_sim) return;
  on ? open_port() : close_port();
}

bool on() { return g_on; }

bool set_baud(uint32_t baud) {
  if (baud < cfg::kDutUartBaudMin || baud > cfg::kDutUartBaudMax) return false;
  g_baud = baud;
  if (g_on && !g_sim) {
    close_port();
    open_port();
  }
  return true;
}

uint32_t baud() { return g_baud; }

void service() {
  if (!g_on || g_sim) return;
  int n = Serial1.available();
  const int64_t now = timebase::now_ns();
  if (n <= 0) {
    if (g_b.idle(now, static_cast<int64_t>(cfg::kDutUartIdleMs) * 1000000)) {
      finish(g_b.text(), g_b.length(), g_b.t_ns(), g_b.flags());
      g_b.clear();
    }
    return;
  }
  if (n > 512) n = 512;  // bounded work per pass; the rest waits in the buffer
  // The bytes waiting arrived back to back, the last one just now: estimate
  // each byte's arrival from that (10 bits per byte).
  const int64_t byte_ns = 10000000000LL / g_baud;
  for (int i = 0; i < n; ++i) {
    const int c = Serial1.read();
    if (c < 0) break;
    ++g_bytes;
    if (g_b.feed(static_cast<uint8_t>(c), now - (n - i) * byte_ns)) {
      finish(g_b.text(), g_b.length(), g_b.t_ns(), g_b.flags());
      g_b.clear();
    }
  }
}

void set_sim(bool on) {
  if (on == g_sim) return;
  g_sim = on;
  if (g_on) on ? close_port() : open_port();
}

void sim_line(const char* text, size_t len, int64_t t_ns) {
  if (!g_on || !g_sim) return;
  if (len > ezpp::kUartMaxLine) len = ezpp::kUartMaxLine;
  g_bytes += len + 2;
  finish(text, len, t_ns, ezpp::kUartSimulated);
}

uint32_t lines() { return g_lines; }
uint32_t bytes() { return g_bytes; }
const char* last_line() { return g_last; }

}  // namespace dut_uart
