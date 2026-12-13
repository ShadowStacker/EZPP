// DUT serial-log capture: turns the bytes the DUT prints into time-stamped
// lines (docs/spec.md §2.3, UART_LINE). Hardware-independent.
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "protocol.h"

namespace ezpp {

enum UartFlags : uint8_t {
  kUartPartial   = 0x01,  // no line end: cut at kUartMaxLine, or the DUT went quiet mid-line
  kUartSimulated = 0x02,  // produced by the on-device simulator (SIM ON)
};

constexpr size_t kUartMaxLine = 480;

// Assembles bytes into lines. Each line is stamped with the arrival time of
// its first byte. CR and NUL bytes are dropped (a powered-off DUT's TX line
// sits low, which a UART reads as NUL bytes); empty lines are skipped.
//
//   if (b.feed(byte, t)) { send(b.t_ns(), b.flags(), b.text(), b.length()); b.clear(); }
class UartLineBuilder {
 public:
  // True when a line is complete (line end, or kUartMaxLine bytes).
  bool feed(uint8_t byte, int64_t t_ns);
  // True when an unfinished line has had no new byte for idle_ns: it is then
  // complete, with kUartPartial set.
  bool idle(int64_t now_ns, int64_t idle_ns);

  const char* text() const { return buf_; }  // NUL-terminated
  size_t length() const { return len_; }
  int64_t t_ns() const { return t_first_; }
  uint8_t flags() const { return flags_; }
  bool pending() const { return len_ > 0; }
  void clear();

 private:
  char buf_[kUartMaxLine + 1] = {0};
  size_t len_ = 0;
  int64_t t_first_ = 0;
  int64_t t_last_ = 0;
  uint8_t flags_ = 0;
};

// UART_LINE payload: i64 t_ns, u8 flags, u8 reserved, then the text bytes.
void write_uart_line(PacketWriter& w, int64_t t_ns, uint8_t flags, const char* text, size_t len);

}  // namespace ezpp
