#include "ina_reader.h"

#include <Arduino.h>
#include <Wire.h>

#include "acs_sampler.h"
#include "config.h"
#include "dut_power.h"
#include "device.h"
#include "range.h"
#include "ranging.h"
#include "simwave.h"
#include "stream.h"
#include "timebase.h"

namespace ina {
namespace {
using namespace ezpp;
using namespace ezpp::ina3221;

constexpr size_t kBlockRecords = cfg::kInaBlockCycles * kChannels;
static_assert(kBlockRecords <= kInaMaxRecords, "INA block too large for one packet");

// One register read at 400 kHz, measured end to end (pointer write included).
constexpr int64_t kReadNs = 110000;
// Start polling this long before the cycle is expected to end.
constexpr int64_t kEarlyPollNs = 150000;

Settings g_settings{cfg::kInaCtShuntDefaultUs, cfg::kInaCtBusDefaultUs, cfg::kInaAvgDefault,
                    true};
bool g_present = false;
bool g_running = false;
bool g_sim = false;
uint8_t g_ptr = 0xFF;  // register the chip's pointer is at (0xFF = unknown)

// Cycle tracking
int64_t g_cycle_nominal = 0;
int64_t g_cycle_est = 0;     // measured from ready-to-ready intervals
int64_t g_last_ready = -1;   // estimated time of the last ready flag
int64_t g_last_not_ready = -1;
int64_t g_expect = 0;        // when the next ready flag is due
uint8_t g_cycle_no = 0;
uint32_t g_missed = 0;
uint32_t g_i2c_errors = 0;
uint32_t g_errors_reported = 0;
uint32_t g_last_error_report_ms = 0;

// Simulation
int64_t g_origin = 0;
int64_t g_sim_next = 0;
uint32_t g_rng = 12345;
SimInaModel g_model;

// Latest values
int16_t g_last_shunt[3] = {0, 0, 0};
int16_t g_last_bus[3] = {0, 0, 0};
bool g_have_last = false;

// Double buffer: fill one block while the other waits to be sent.
InaRecord g_buf[2][kBlockRecords];
size_t g_fill_n = 0, g_ready_n = 0;
uint8_t g_fill = 0;
int64_t g_fill_started = 0;

// ------------------------------------------------------------------ I2C
bool write_reg(uint8_t reg, uint16_t v) {
  Wire.beginTransmission(cfg::kInaAddress);
  Wire.write(reg);
  Wire.write(static_cast<uint8_t>(v >> 8));
  Wire.write(static_cast<uint8_t>(v & 0xFF));
  const bool ok = Wire.endTransmission() == 0;
  g_ptr = ok ? reg : 0xFF;
  return ok;
}

// Skips the pointer write when the chip already points at `reg`, which
// makes repeated polling of the ready flag about a third faster.
bool read_reg(uint8_t reg, uint16_t* out) {
  if (g_ptr != reg) {
    Wire.beginTransmission(cfg::kInaAddress);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) {
      g_ptr = 0xFF;
      return false;
    }
    g_ptr = reg;
  }
  if (Wire.requestFrom(cfg::kInaAddress, static_cast<uint8_t>(2)) != 2) {
    g_ptr = 0xFF;
    return false;
  }
  const uint8_t hi = static_cast<uint8_t>(Wire.read());
  const uint8_t lo = static_cast<uint8_t>(Wire.read());
  *out = static_cast<uint16_t>((hi << 8) | lo);
  return true;
}

// -------------------------------------------------------------- records
void finish_block() {
  if (g_fill_n == 0) return;
  if (g_ready_n != 0) {  // previous block not sent yet: drop this one
    g_missed += static_cast<uint32_t>(g_fill_n / kChannels);
    g_fill_n = 0;
    return;
  }
  g_ready_n = g_fill_n;
  g_fill ^= 1;
  g_fill_n = 0;
}

void push(const InaRecord& r) {
  if (g_fill_n == 0) g_fill_started = timebase::now_ns();
  g_buf[g_fill][g_fill_n++] = r;
}

// Turns one cycle's raw values into three records.
void emit_cycle(int64_t t_ready, int64_t cycle_ns, const int16_t shunt[3], const int16_t bus[3],
                uint8_t extra_flags) {
  const Timing tm = timing();
  const int64_t start = t_ready - cycle_ns;
  const bool switched = range::last_switch_ns() + cfg::kRangeSettleUs * 1000 > start;
  const uint8_t rng = range::current();
  InaRecord cyc[kChannels];
  for (uint8_t i = 0; i < kChannels; ++i) {
    InaRecord& r = cyc[i];
    r.t_ns = start + static_cast<int64_t>(tm.center_ns(i + 1)) * cycle_ns / g_cycle_nominal;
    r.channel = static_cast<uint8_t>(i + 1);
    r.range = rng;
    r.cycle = g_cycle_no;
    r.shunt_raw = shunt[i];
    r.bus_raw = g_settings.bus_on ? bus[i] : 0;
    uint8_t f = extra_flags;
    if (g_settings.bus_on) f |= kInaBusValid;
    if (overflowed(shunt[i])) f |= kInaOverflow;
    if (switched) f |= kInaRangeSwitch;
    if (!(f & (kInaOverflow | kInaRangeSwitch))) f |= kInaValid;
    r.flags = f;
    push(r);
  }
  ++g_cycle_no;
  ranging::on_ina_cycle(cyc, kChannels, t_ready);
  memcpy(g_last_shunt, shunt, sizeof g_last_shunt);
  memcpy(g_last_bus, bus, sizeof g_last_bus);
  g_have_last = true;
  if (g_fill_n + kChannels > kBlockRecords) finish_block();
}

// Tells the PC about I2C trouble with an ERROR packet, at most once a second.
void report_i2c_errors() {
  if (g_i2c_errors == g_errors_reported) return;
  const uint32_t ms = millis();
  if (g_errors_reported && ms - g_last_error_report_ms < 1000) return;
  char msg[64];
  snprintf(msg, sizeof msg, "INA3221 I2C error (%lu so far)",
           static_cast<unsigned long>(g_i2c_errors));
  stream::error(104, msg);
  g_errors_reported = g_i2c_errors;
  g_last_error_report_ms = ms;
}

// ------------------------------------------------------------ simulation
float sim_amps_at(int64_t t_ns) {
  const int64_t cycle = static_cast<int64_t>(kSimCycleMs) * 1000000;
  int64_t rel = (t_ns - g_origin) % cycle;
  if (rel < 0) rel += cycle;
  if (!dut::on()) return 0.0f;
  const float wave = acs::sim_wave() ? sim_current_A(static_cast<uint32_t>(rel * 1000 / cycle)) : 0.0f;
  return wave + acs::sim_load_A();
}

void sim_service(int64_t now) {
  const Timing tm = timing();
  const int64_t win = tm.window_ns();
  for (int guard = 0; now >= g_sim_next && guard < 64; ++guard) {
    const int64_t t_ready = g_sim_next;
    g_sim_next += g_cycle_nominal;
    int16_t shunt[3], bus[3];
    for (uint8_t i = 0; i < kChannels; ++i) {
      // Average the waveform over this channel's measurement window.
      const int64_t mid = t_ready - g_cycle_nominal + tm.center_ns(i + 1);
      float sum = 0;
      for (int k = 0; k < 8; ++k) sum += sim_amps_at(mid - win / 2 + win * k / 7);
      int16_t s3[3], b3[3];
      sim_ina(g_model, sum / 8, range::current(), &g_rng, s3, b3);
      shunt[i] = s3[i];
      bus[i] = b3[i];
    }
    emit_cycle(t_ready, g_cycle_nominal, shunt, bus, kInaSimulated);
  }
}

// -------------------------------------------------------------- hardware
void hw_service(int64_t now) {
  if (now < g_expect - kEarlyPollNs) return;
  uint16_t mask;
  if (!read_reg(kRegMaskEnable, &mask)) {
    ++g_i2c_errors;
    g_expect = now + g_cycle_nominal;
    return;
  }
  const int64_t t_after = timebase::now_ns();
  if (!(mask & kConversionReady)) {
    g_last_not_ready = now;
    return;
  }

  // Normally the flag was set between the previous (not ready) poll and this
  // one. If the loop was held up and the first poll already saw it, fall back
  // to when the cycle was due.
  const bool bracketed = g_last_not_ready > g_last_ready;
  const int64_t due = g_last_ready >= 0 ? g_last_ready + g_cycle_est : t_after;
  const int64_t t_ready = bracketed ? (g_last_not_ready + t_after) / 2 : (due < t_after ? due : t_after);
  const int64_t late = t_after - t_ready;

  // Track the chip's real cycle time (its oscillator is only within a few %).
  if (g_last_ready >= 0) {
    const int64_t interval = t_ready - g_last_ready;
    const int64_t n = (interval + g_cycle_est / 2) / g_cycle_est;
    if (n >= 2) {
      g_missed += static_cast<uint32_t>(n - 1);
    } else if (n == 1) {
      g_cycle_est += (interval - g_cycle_est) / 16;
      const int64_t lo = g_cycle_nominal * 85 / 100, hi = g_cycle_nominal * 115 / 100;
      g_cycle_est = g_cycle_est < lo ? lo : (g_cycle_est > hi ? hi : g_cycle_est);
    }
  }
  const bool first = g_last_ready < 0;
  g_last_ready = t_ready;
  g_expect = t_ready + g_cycle_est;

  // If we noticed the flag too late, channel 1 may already hold the next
  // cycle's value; drop the cycle rather than mislabel it. The first cycle
  // after start has no reference point, so it is dropped as well.
  const int64_t safe = static_cast<int64_t>(g_settings.ct_shunt_us) * 1000 - kReadNs - 20000;
  if (first || late > safe) {
    if (!first) ++g_missed;
    return;
  }

  int16_t shunt[3], bus[3] = {0, 0, 0};
  uint16_t v;
  for (uint8_t ch = 1; ch <= kChannels; ++ch) {
    if (!read_reg(shunt_reg(ch), &v)) goto i2c_fail;
    shunt[ch - 1] = to_raw(v);
  }
  if (g_settings.bus_on) {
    for (uint8_t ch = 1; ch <= kChannels; ++ch) {
      if (!read_reg(bus_reg(ch), &v)) goto i2c_fail;
      bus[ch - 1] = to_raw(v);
    }
  }
  emit_cycle(t_ready, g_cycle_est, shunt, bus, 0);
  return;

i2c_fail:
  ++g_i2c_errors;
  ++g_missed;
}
}  // namespace

Settings& settings() { return g_settings; }
bool present() { return g_present; }
bool running() { return g_running; }

Timing timing() {
  return Timing{g_settings.ct_shunt_us, g_settings.ct_bus_us, g_settings.avg, g_settings.bus_on};
}

bool begin() {
  for (uint8_t i = 0; i < 3; ++i) g_model.shunt_ohm[i] = cfg::kInaShuntOhm[i];
  Wire.begin();
  Wire.setClock(cfg::kInaI2cHz);
  uint16_t man = 0, die = 0;
  g_present = read_reg(kRegManufacturerId, &man) && read_reg(kRegDieId, &die) &&
              man == kManufacturerId && die == kDieId;
  if (g_present) g_present = configure();
  return g_present;
}

bool configure() {
  if (!g_present) return false;
  const uint16_t w = config_word(0x7, static_cast<uint8_t>(avg_code(g_settings.avg)),
                                 static_cast<uint8_t>(ct_code(g_settings.ct_bus_us)),
                                 static_cast<uint8_t>(ct_code(g_settings.ct_shunt_us)),
                                 g_settings.bus_on ? kModeShuntBusContinuous
                                                   : kModeShuntContinuous);
  return write_reg(kRegConfig, w);  // also restarts the conversion cycle
}

void start(bool simulate, int64_t origin_ns) {
  g_sim = simulate;
  g_origin = origin_ns;
  g_cycle_nominal = g_cycle_est = timing().cycle_ns();
  g_last_ready = g_last_not_ready = -1;
  g_fill_n = g_ready_n = 0;
  g_cycle_no = 0;
  g_missed = g_i2c_errors = g_errors_reported = 0;
  const int64_t now = timebase::now_ns();
  if (simulate) {
    g_sim_next = now + g_cycle_nominal;
    g_running = true;
    return;
  }
  if (!g_present) return;
  if (!configure()) ++g_i2c_errors;
  g_expect = now;  // poll right away; the first cycle is only used as a reference
  g_running = true;
}

void stop() {
  g_running = false;
  g_fill_n = g_ready_n = 0;
}

void service() {
  if (!g_running) return;
  const int64_t now = timebase::now_ns();
  if (g_fill_n && now - g_fill_started > static_cast<int64_t>(cfg::kInaBlockMaxAgeMs) * 1000000)
    finish_block();
  if (g_sim) {
    sim_service(now);
  } else {
    hw_service(now);
    report_i2c_errors();
  }
}

size_t take_block(const InaRecord** recs) {
  if (!g_ready_n) return 0;
  *recs = g_buf[g_fill ^ 1];
  return g_ready_n;
}

void release_block() { g_ready_n = 0; }

bool read_now(int16_t shunt[3], int16_t bus[3]) {
  if (g_running && g_have_last) {
    memcpy(shunt, g_last_shunt, sizeof g_last_shunt);
    memcpy(bus, g_last_bus, sizeof g_last_bus);
    return true;
  }
  if (device::settings().sim) {  // a one-off simulated reading at the current time
    const float amps = sim_amps_at(timebase::now_ns());
    sim_ina(g_model, amps, range::current(), &g_rng, shunt, bus);
    return true;
  }
  if (!g_present) return false;
  uint16_t v;
  for (uint8_t ch = 1; ch <= kChannels; ++ch) {
    if (!read_reg(shunt_reg(ch), &v)) return false;
    shunt[ch - 1] = to_raw(v);
    if (!read_reg(bus_reg(ch), &v)) return false;
    bus[ch - 1] = to_raw(v);
  }
  return true;
}

uint32_t missed_cycles() { return g_missed; }
uint32_t i2c_errors() { return g_i2c_errors; }

}  // namespace ina
