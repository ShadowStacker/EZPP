#include "uartlog.h"

namespace ezpp {

bool UartLineBuilder::feed(uint8_t byte, int64_t t_ns) {
  if (byte == '\n') {
    if (len_ == 0) return false;  // empty line (or CR LF after a cut line)
    return true;
  }
  if (byte == '\r' || byte == 0) return false;
  if (len_ == 0) {
    t_first_ = t_ns;
    flags_ = 0;
  }
  t_last_ = t_ns;
  buf_[len_++] = static_cast<char>(byte);
  buf_[len_] = 0;
  if (len_ >= kUartMaxLine) {
    flags_ |= kUartPartial;
    return true;
  }
  return false;
}

bool UartLineBuilder::idle(int64_t now_ns, int64_t idle_ns) {
  if (len_ == 0 || now_ns - t_last_ < idle_ns) return false;
  flags_ |= kUartPartial;
  return true;
}

void UartLineBuilder::clear() {
  len_ = 0;
  buf_[0] = 0;
  flags_ = 0;
}

void write_uart_line(PacketWriter& w, int64_t t_ns, uint8_t flags, const char* text, size_t len) {
  w.i64(t_ns);
  w.u8(flags);
  w.u8(0);
  w.bytes(text, len);
}

}  // namespace ezpp
