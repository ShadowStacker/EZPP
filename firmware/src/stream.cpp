#include "stream.h"

#include <Arduino.h>

#include "acs_sampler.h"
#include "config.h"
#include "device.h"
#include "protocol.h"
#include "timebase.h"

namespace stream {
namespace {
using namespace ezpp;

bool g_active = false;
uint16_t g_seq = 0;
uint32_t g_sent = 0;
uint32_t g_dropped = 0;
uint32_t g_last_status_ms = 0;
uint32_t g_last_supply_ms = 0;

uint8_t g_buf[kHeaderSize + kMaxPayload + kCrcSize];

// Sends a finished packet if the USB buffer has room; otherwise drops it and
// counts the drop (the sequence number still advances, so the PC sees a gap).
bool send(size_t len, bool must_send = false) {
  if (len == 0) return false;
  ++g_seq;
  if (!must_send && SerialUSB1.availableForWrite() < static_cast<int>(len)) {
    ++g_dropped;
    return false;
  }
  SerialUSB1.write(g_buf, len);
  ++g_sent;
  return true;
}

PacketWriter writer() { return PacketWriter(g_buf, sizeof g_buf); }

void send_event(uint8_t kind, uint8_t a, uint16_t b, int32_t value) {
  PacketWriter w = writer();
  w.begin(kEvent, g_seq + 1);
  w.i64(timebase::now_ns());
  w.u8(kind);
  w.u8(a);
  w.u16(b);
  w.i32(value);
  send(w.finish(), true);
}

void send_hello() {
  PacketWriter w = writer();
  w.begin(kHello, g_seq + 1);
  w.u16(kProtoVersion);
  w.u16(0);
  char json[512];
  const size_t n = device::descriptor_json(json, sizeof json);
  w.bytes(json, n);
  send(w.finish(), true);
}

void send_time_sync() {
  PacketWriter w = writer();
  w.begin(kTimeSync, g_seq + 1);
  w.i64(timebase::now_ns());
  send(w.finish());
}

void send_status() {
  PacketWriter w = writer();
  w.begin(kStatus, g_seq + 1);
  w.i64(timebase::now_ns());
  w.u32(g_sent);
  w.u32(g_dropped);
  w.u32(acs::overruns());
  w.u16(buffer_fill_permille());
  w.i16(static_cast<int16_t>(device::temperature_c() * 100.0f));
  w.u32(acs::actual_rate_hz());
  send(w.finish());
}

// One ACS_BLOCK per call, if the USB buffer can take it. Leaves the block in
// the ring otherwise, so short USB stalls cost nothing.
bool send_one_acs_block() {
  const AcsBlock* b = acs::ring().read_slot();
  if (!b) return false;
  const uint32_t rate = acs::actual_rate_hz();
  const size_t need = kHeaderSize + 16 + 2 * b->n + kCrcSize;
  if (SerialUSB1.availableForWrite() < static_cast<int>(need)) return false;

  PacketWriter w = writer();
  w.begin(kAcsBlock, g_seq + 1);
  w.i64(acs::start_ns() + timebase::ticks_to_ns(b->first_index, rate));
  w.u32(static_cast<uint32_t>(1000000000ull / rate));
  w.u16(b->n);
  w.u16(b->supply_raw);
  w.u16_array(b->s, b->n);
  const size_t len = w.finish();
  acs::ring().release();
  send(len, true);
  return true;
}
}  // namespace

void begin() { SerialUSB1.begin(0); }  // baud is ignored for USB serial

bool start() {
  if (g_active) return true;
  g_sent = 0;
  g_dropped = 0;
  send_hello();
  const auto& s = device::settings();
  if (!acs::start(s.acs_rate_hz, s.acs_avg, s.sim)) return false;
  g_active = true;
  send_event(kEvStream, 1, 0, 0);
  g_last_status_ms = millis();
  return true;
}

void stop() {
  if (!g_active) return;
  acs::stop();
  g_active = false;
  send_event(kEvStream, 0, 0, 0);
}

bool active() { return g_active; }

void poll() {
  const uint32_t ms = millis();
  if (ms - g_last_supply_ms >= cfg::kSupplyPeriodMs) {
    g_last_supply_ms = ms;
    acs::poll_supply();
  }
  if (!g_active) return;

  // Drain several blocks per pass so we keep up at high sample rates.
  for (int i = 0; i < 8 && send_one_acs_block(); ++i) {
  }

  if (ms - g_last_status_ms >= cfg::kStatusPeriodMs) {
    g_last_status_ms = ms;
    send_time_sync();
    send_status();
  }
}

uint32_t packets_sent() { return g_sent; }
uint32_t packets_dropped() { return g_dropped; }
uint16_t buffer_fill_permille() {
  return static_cast<uint16_t>(acs::ring().size() * 1000 / acs::Ring::capacity());
}

}  // namespace stream
