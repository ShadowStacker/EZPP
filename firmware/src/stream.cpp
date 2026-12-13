#include "stream.h"

#include <Arduino.h>

#include "acs_sampler.h"
#include "config.h"
#include "dut_uart.h"
#include "device.h"
#include "events.h"
#include "ina_reader.h"
#include "ltc.h"
#include "markers.h"
#include "ranging.h"
#include "protocol.h"
#include "sim_activity.h"
#include "timebase.h"
#include "triggers.h"
#include "uartlog.h"

namespace stream {
namespace {
using namespace ezpp;

bool g_active = false;
uint16_t g_seq = 0;
uint32_t g_sent = 0;
uint32_t g_dropped = 0;
uint32_t g_last_status_ms = 0;
uint32_t g_last_supply_ms = 0;
uint32_t g_events_lost_base = 0;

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

void send_event(uint8_t kind, uint8_t a, uint16_t b, int32_t value, int64_t t_ns) {
  PacketWriter w = writer();
  w.begin(kEvent, g_seq + 1);
  w.i64(t_ns);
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
  char json[2048];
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
  w.u32(ina::missed_cycles());
  w.u32(events::lost() - g_events_lost_base);
  send(w.finish());
}

// INA records are few and small; if USB has no room the block is dropped
// (and counted), so a stall never delays the next readout.
void send_ina_block() {
  const InaRecord* recs;
  const size_t n = ina::take_block(&recs);
  if (!n) return;
  PacketWriter w = writer();
  w.begin(kInaBlock, g_seq + 1);
  write_ina_block(w, recs, n);
  send(w.finish());
  ina::release_block();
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
  events::Event e;
  while (events::pop(&e)) {
  }  // older than this stream
  g_events_lost_base = events::lost();
  ranging::reset();
  ltc::set_sim(s.sim);
  ltc::reset();
  markers::set_sim(s.sim);
  dut_uart::set_sim(s.sim);
  if (!acs::start(s.acs_rate_hz, s.acs_avg, s.sim)) return false;
  ina::start(s.sim, acs::start_ns());
  if (s.sim) simact::start(acs::start_ns());
  trigger::start(acs::start_ns(), acs::actual_rate_hz());
  g_active = true;
  send_event(kEvStream, 1, 0, 0, timebase::now_ns());
  markers::reset();  // reports the level of each enabled marker input
  g_last_status_ms = millis();
  return true;
}

void stop() {
  if (!g_active) return;
  acs::stop();
  ina::stop();
  simact::stop();
  trigger::stop();
  ltc::set_sim(false);
  markers::set_sim(false);
  dut_uart::set_sim(false);
  g_active = false;
  send_event(kEvStream, 0, 0, 0, timebase::now_ns());
}

bool active() { return g_active; }

void poll() {
  const uint32_t ms = millis();
  if (ms - g_last_supply_ms >= cfg::kSupplyPeriodMs) {
    g_last_supply_ms = ms;
    acs::poll_supply();
  }
  events::Event e;
  while (events::pop(&e)) {
    if (g_active) send_event(e.kind, e.a, e.b, e.value, e.t_ns);
  }
  if (!g_active) return;

  // Drain several blocks per pass so we keep up at high sample rates, and
  // look after the INA3221 between them: its readout is time-critical.
  ina::service();
  send_ina_block();
  for (int i = 0; i < 8 && send_one_acs_block(); ++i) {
    ina::service();
  }
  send_ina_block();

  if (ms - g_last_status_ms >= cfg::kStatusPeriodMs) {
    g_last_status_ms = ms;
    send_time_sync();
    send_status();
  }
}

void error(uint16_t code, const char* message) {
  if (!g_active) return;
  PacketWriter w = writer();
  w.begin(kError, g_seq + 1);
  w.u16(code);
  w.bytes(message, strlen(message));
  send(w.finish(), true);
}

void uart_line(int64_t t_ns, uint8_t flags, const char* text, size_t len) {
  if (!g_active) return;
  PacketWriter w = writer();
  w.begin(kUartLine, g_seq + 1);
  write_uart_line(w, t_ns, flags, text, len);
  send(w.finish());
}

uint32_t packets_sent() { return g_sent; }
uint32_t packets_dropped() { return g_dropped; }
uint16_t buffer_fill_permille() {
  return static_cast<uint16_t>(acs::ring().size() * 1000 / acs::Ring::capacity());
}

}  // namespace stream
