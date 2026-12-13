#include "acs_sampler.h"

#include <ADC.h>
#include <Arduino.h>

#include "dut_power.h"
#include "ltc.h"
#include "ranging.h"
#include "simwave.h"
#include "timebase.h"

namespace acs {
namespace {
ADC g_adc;
Ring g_ring;

AcsBlock* volatile g_cur = nullptr;  // block being filled (ISR only)
volatile uint64_t g_index = 0;       // samples since start, including dropped ones
volatile uint16_t g_drop_in_block = 0;
volatile uint32_t g_overruns = 0;
volatile uint16_t g_supply = 0xFFFF;
volatile bool g_sim = false;
volatile float g_sim_load_A = 0;
volatile bool g_sim_wave = true;
volatile bool g_running = false;
uint32_t g_rate = cfg::kAcsRateDefault;
float g_dt_s = 1e-5f;
uint32_t g_sim_rng = 12345;
int64_t g_start_ns = 0;

void adc_isr() {
  uint16_t v = static_cast<uint16_t>(g_adc.adc0->readSingle());
  const uint64_t idx = g_index;
  if (g_sim) {
    const float wave = g_sim_wave ? ezpp::sim_current_at(idx, g_rate) : 0.0f;
    const float amps = dut::on() ? wave + g_sim_load_A : 0.0f;
    v = ezpp::sim_acs_raw_for(amps, &g_sim_rng);
    if (ltc::sim_add(amps, g_dt_s)) ltc::sim_tick(g_start_ns + timebase::ticks_to_ns(idx, g_rate));
  }
  ranging::on_acs_sample(v, idx);  // fast up-ranging, overcurrent cut-off, triggers

  AcsBlock* b = g_cur;
  if (!b) {
    b = g_ring.write_slot();
    if (b) {
      b->first_index = idx;
      b->n = 0;
      b->supply_raw = g_supply;
      g_cur = b;
      g_drop_in_block = 0;
    }
  }
  if (b) {
    b->s[b->n++] = v;
    if (b->n == cfg::kAcsBlockSamples) {
      g_ring.commit();
      g_cur = nullptr;
    }
  } else if (++g_drop_in_block >= cfg::kAcsBlockSamples) {
    // A whole block's worth of samples had nowhere to go.
    g_drop_in_block = 0;
    g_overruns = g_overruns + 1;
  }
  g_index = idx + 1;
#if defined(__IMXRT1062__)
  asm("DSB");
#endif
}
}  // namespace

void begin() {
  pinMode(cfg::kPinAcsOut, INPUT_DISABLE);
  pinMode(cfg::kPinAcsSupply, INPUT_DISABLE);
  for (auto* m : {g_adc.adc0, g_adc.adc1}) {
    m->setResolution(12);
    m->setConversionSpeed(ADC_CONVERSION_SPEED::HIGH_SPEED);
    m->setSamplingSpeed(ADC_SAMPLING_SPEED::HIGH_SPEED);
  }
  g_adc.adc1->setAveraging(16);  // supply monitor: slow, so average more
}

bool start(uint32_t rate_hz, uint8_t avg, bool simulate) {
  stop();
  g_ring.clear();
  g_cur = nullptr;
  g_index = 0;
  g_drop_in_block = 0;
  g_overruns = 0;
  g_sim = simulate;
  g_rate = rate_hz;

  g_adc.adc0->setAveraging(avg);
  g_adc.adc0->startSingleRead(cfg::kPinAcsOut);  // configures the channel
  g_adc.adc0->enableInterrupts(adc_isr);
  g_start_ns = timebase::now_ns();
  g_adc.adc0->startTimer(rate_hz);
  const uint32_t actual = g_adc.adc0->getTimerFrequency();
  if (actual == 0) {
    stop();
    return false;
  }
  g_rate = actual;
  g_dt_s = 1.0f / static_cast<float>(actual);
  g_running = true;
  return true;
}

void stop() {
  g_adc.adc0->stopTimer();
  g_adc.adc0->disableInterrupts();
  g_running = false;
}

bool running() { return g_running; }
Ring& ring() { return g_ring; }
uint32_t actual_rate_hz() { return g_rate; }
int64_t start_ns() { return g_start_ns; }
uint32_t overruns() { return g_overruns; }
uint16_t last_supply_raw() { return g_supply; }
void set_sim_load_A(float amps) { g_sim_load_A = amps; }
float sim_load_A() { return g_sim_load_A; }
void set_sim_wave(bool on) { g_sim_wave = on; }
bool sim_wave() { return g_sim_wave; }

void poll_supply() {
  if (g_sim) {
    g_supply = 3102;  // 5.00 V × ½ = 2.5 V of 3.3 V full scale
    return;
  }
  const int v = g_adc.adc1->analogRead(cfg::kPinAcsSupply);
  if (v >= 0) g_supply = static_cast<uint16_t>(v);
}

}  // namespace acs
