// EZPP protocol v1 — packet framing (see docs/spec.md §2).
// Hardware-independent: used by the firmware and by the native unit tests.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace ezpp {

constexpr uint8_t  kProtoVersion = 1;
constexpr uint8_t  kSync0 = 0xA5;
constexpr uint8_t  kSync1 = 0x5A;
constexpr size_t   kHeaderSize = 8;
constexpr size_t   kCrcSize = 2;
constexpr size_t   kMaxPayload = 4096;

enum PacketType : uint8_t {
  kHello     = 0x01,
  kTimeSync  = 0x02,
  kAcsBlock  = 0x10,
  kInaBlock  = 0x11,
  kEvent     = 0x20,
  kUartLine  = 0x30,
  kStatus    = 0x40,
  kError     = 0x7F,
};

enum EventKind : uint8_t {
  kEvRange    = 1,
  kEvMarker   = 2,
  kEvLtcTick  = 3,
  kEvTrigger  = 4,
  kEvDutPower = 5,
  kEvFault    = 6,
  kEvStream   = 7,
};

// EVENT FAULT codes (value carries the detail).
enum FaultCode : uint8_t {
  kFaultOvercurrent = 1,  // value: current in mA when the DUT was switched off
};

// CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no final XOR.
uint16_t crc16(const uint8_t* data, size_t len, uint16_t crc = 0xFFFF);

// Builds one packet into a caller-supplied buffer.
//   PacketWriter w(buf, sizeof buf);
//   w.begin(kTimeSync, seq); w.i64(t); size_t n = w.finish();
// finish() returns the total packet size, or 0 if the buffer was too small.
class PacketWriter {
 public:
  PacketWriter(uint8_t* buf, size_t capacity) : buf_(buf), cap_(capacity) {}

  void begin(uint8_t type, uint16_t seq);
  void u8(uint8_t v);
  void u16(uint16_t v);
  void u32(uint32_t v);
  void u64(uint64_t v);
  void i16(int16_t v) { u16(static_cast<uint16_t>(v)); }
  void i32(int32_t v) { u32(static_cast<uint32_t>(v)); }
  void i64(int64_t v) { u64(static_cast<uint64_t>(v)); }
  void bytes(const void* data, size_t len);
  void u16_array(const uint16_t* data, size_t count);
  size_t finish();

  size_t payload_size() const { return pos_ - kHeaderSize; }
  bool overflowed() const { return overflow_; }

 private:
  bool room(size_t n);
  uint8_t* buf_;
  size_t cap_;
  size_t pos_ = 0;
  bool overflow_ = false;
};

}  // namespace ezpp
