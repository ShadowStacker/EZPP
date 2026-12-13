#include "device.h"

#include <stdio.h>

#include "acs_sampler.h"
#include "config.h"
#include "dut_power.h"
#include "dut_uart.h"
#include "ltc.h"
#include "markers.h"
#include "ranging.h"
#include "ina_reader.h"
#include "protocol.h"
#include "uartlog.h"

namespace device {
namespace {
Settings g_settings{cfg::kAcsRateDefault, cfg::kAcsAvgDefault, false};
char g_serial[16] = {0};
}  // namespace

Settings& settings() { return g_settings; }

const char* board() { return "teensy40"; }

const char* serial_number() {
  if (!g_serial[0]) {
    // Same number the Teensy core reports as its USB serial number.
    uint32_t num = HW_OCOTP_MAC0 & 0xFFFFFF;
    if (num < 10000000) num *= 10;
    snprintf(g_serial, sizeof g_serial, "%lu", static_cast<unsigned long>(num));
  }
  return g_serial;
}

float temperature_c() { return tempmonGetTemp(); }

size_t descriptor_json(char* out, size_t cap) {
  const uint32_t rate = acs::running() ? acs::actual_rate_hz() : g_settings.acs_rate_hz;
  const ina::Settings& is = ina::settings();
  const ezpp::ina3221::Timing tm = ina::timing();
  const bool ina_present = ina::present() || g_settings.sim;
  const ezpp::AutoRangeConfig& ar = ranging::config();
  const int n = snprintf(
      out, cap,
      "{\"proto\":%u,\"fw\":\"%s\",\"board\":\"%s\",\"serial\":\"%s\","
      "\"ranges\":[\"LOW\",\"MID\",\"HIGH\"],"
      "\"sensors\":[{\"id\":\"acs724\",\"kind\":\"fast_current\",\"pin\":\"A0\","
      "\"adc_bits\":12,\"vref_V\":3.3,\"divider\":0.6667,\"sens_V_per_A\":0.400,"
      "\"zero_V\":2.5,\"ratiometric\":true,\"supply_pin\":\"A1\",\"supply_divider\":0.5,"
      "\"rate_hz\":%lu,\"avg\":%u},"
      "{\"id\":\"ina3221\",\"kind\":\"precise_current\",\"present\":%s,\"addr\":%u,"
      "\"shunt_lsb_V\":4e-05,\"bus_lsb_V\":0.008,\"shunt_raw_max\":4095,"
      "\"ct_shunt_us\":%lu,\"ct_bus_us\":%lu,\"avg\":%u,\"bus_on\":%s,"
      "\"cycle_us\":%lu,\"window_us\":%lu,\"vdut_ch\":%u,\"channels\":["
      "{\"ch\":1,\"shunt_ohm\":%g,\"ranges\":[0,1,2]},"
      "{\"ch\":2,\"shunt_ohm\":%g,\"ranges\":[0,1]},"
      "{\"ch\":3,\"shunt_ohm\":%g,\"ranges\":[0]}]},"
      "{\"id\":\"ltc4150\",\"kind\":\"coulomb_counter\",\"int_pin\":%u,\"pol_pin\":%u,"
      "\"sense_ohm\":%g,\"C_per_tick\":%.6g}],"
      "\"autorange\":{\"up_mA\":[%g,%g],\"down_mA\":[%g,%g],\"fast_up_mA\":[%g,%g],"
      "\"hold_ms\":%g},\"dut_power\":{\"limit_mA\":%lu},"
      "\"markers\":{\"pins\":[%u,%u,%u,%u],\"enabled\":%u},"
      "\"uart\":{\"rx_pin\":%u,\"on\":%s,\"baud\":%lu,\"max_line\":%u},"
      "\"trigger\":{\"out_pin\":%u,\"in_pin\":%u,\"sources\":[\"CURRENT\",\"MARKER\",\"EXT\"]},"
      "\"sim\":%s}",
      ezpp::kProtoVersion, EZPP_FW_VERSION, board(), serial_number(),
      static_cast<unsigned long>(rate), g_settings.acs_avg,
      ina_present ? "true" : "false", cfg::kInaAddress,
      static_cast<unsigned long>(is.ct_shunt_us), static_cast<unsigned long>(is.ct_bus_us),
      is.avg, is.bus_on ? "true" : "false",
      static_cast<unsigned long>(tm.cycle_ns() / 1000), static_cast<unsigned long>(tm.window_ns() / 1000),
      cfg::kInaVdutChannel, static_cast<double>(cfg::kInaShuntOhm[0]),
      static_cast<double>(cfg::kInaShuntOhm[1]), static_cast<double>(cfg::kInaShuntOhm[2]),
      cfg::kPinLtcInt, cfg::kPinLtcPol, static_cast<double>(cfg::kLtcSenseOhm),
      ltc::coulombs_per_tick(),
      ar.up_A[0] * 1e3, ar.up_A[1] * 1e3, ar.down_A[0] * 1e3, ar.down_A[1] * 1e3,
      ar.fast_up_A[0] * 1e3, ar.fast_up_A[1] * 1e3, ar.hold_ns * 1e-6,
      static_cast<unsigned long>(dut::limit_mA()), cfg::kPinMarker[0], cfg::kPinMarker[1],
      cfg::kPinMarker[2], cfg::kPinMarker[3], markers::enabled(), cfg::kPinDutRx,
      dut_uart::on() ? "true" : "false", static_cast<unsigned long>(dut_uart::baud()),
      static_cast<unsigned>(ezpp::kUartMaxLine), cfg::kPinTrigOut, cfg::kPinTrigIn,
      g_settings.sim ? "true" : "false");
  return n < 0 ? 0 : (static_cast<size_t>(n) < cap ? static_cast<size_t>(n) : cap - 1);
}

}  // namespace device
