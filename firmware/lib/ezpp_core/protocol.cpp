#include "protocol.h"

#include <string.h>

namespace ezpp {

uint16_t crc16(const uint8_t* data, size_t len, uint16_t crc) {
  for (size_t i = 0; i < len; ++i) {
    crc ^= static_cast<uint16_t>(data[i]) << 8;
    for (int b = 0; b < 8; ++b) {
      crc = (crc & 0x8000) ? static_cast<uint16_t>((crc << 1) ^ 0x1021)
                           : static_cast<uint16_t>(crc << 1);
    }
  }
  return crc;
}

void PacketWriter::begin(uint8_t type, uint16_t seq) {
  pos_ = 0;
  overflow_ = cap_ < kHeaderSize + kCrcSize;
  if (overflow_) return;
  buf_[0] = kSync0;
  buf_[1] = kSync1;
  buf_[2] = kProtoVersion;
  buf_[3] = type;
  buf_[4] = 0;  // length, filled in by finish()
  buf_[5] = 0;
  buf_[6] = static_cast<uint8_t>(seq);
  buf_[7] = static_cast<uint8_t>(seq >> 8);
  pos_ = kHeaderSize;
}

bool PacketWriter::room(size_t n) {
  if (overflow_ || pos_ + n + kCrcSize > cap_ || payload_size() + n > kMaxPayload) {
    overflow_ = true;
    return false;
  }
  return true;
}

void PacketWriter::u8(uint8_t v) {
  if (room(1)) buf_[pos_++] = v;
}

void PacketWriter::u16(uint16_t v) {
  if (!room(2)) return;
  buf_[pos_++] = static_cast<uint8_t>(v);
  buf_[pos_++] = static_cast<uint8_t>(v >> 8);
}

void PacketWriter::u32(uint32_t v) {
  if (!room(4)) return;
  for (int i = 0; i < 4; ++i) buf_[pos_++] = static_cast<uint8_t>(v >> (8 * i));
}

void PacketWriter::u64(uint64_t v) {
  if (!room(8)) return;
  for (int i = 0; i < 8; ++i) buf_[pos_++] = static_cast<uint8_t>(v >> (8 * i));
}

void PacketWriter::bytes(const void* data, size_t len) {
  if (!room(len)) return;
  memcpy(buf_ + pos_, data, len);
  pos_ += len;
}

void PacketWriter::u16_array(const uint16_t* data, size_t count) {
  if (!room(count * 2)) return;
  for (size_t i = 0; i < count; ++i) {
    buf_[pos_++] = static_cast<uint8_t>(data[i]);
    buf_[pos_++] = static_cast<uint8_t>(data[i] >> 8);
  }
}

size_t PacketWriter::finish() {
  if (overflow_) return 0;
  const size_t len = payload_size();
  buf_[4] = static_cast<uint8_t>(len);
  buf_[5] = static_cast<uint8_t>(len >> 8);
  const uint16_t crc = crc16(buf_, pos_);
  buf_[pos_++] = static_cast<uint8_t>(crc);
  buf_[pos_++] = static_cast<uint8_t>(crc >> 8);
  return pos_;
}

}  // namespace ezpp
