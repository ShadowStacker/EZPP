#include "device.h"

#include <stdio.h>

#include "acs_sampler.h"
#include "config.h"
#include "protocol.h"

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
  const int n = snprintf(
      out, cap,
      "{\"proto\":%u,\"fw\":\"%s\",\"board\":\"%s\",\"serial\":\"%s\","
      "\"sensors\":[{\"id\":\"acs724\",\"kind\":\"fast_current\",\"pin\":\"A0\","
      "\"adc_bits\":12,\"vref_V\":3.3,\"divider\":0.6667,\"sens_V_per_A\":0.400,"
      "\"zero_V\":2.5,\"ratiometric\":true,\"supply_pin\":\"A1\",\"supply_divider\":0.5,"
      "\"rate_hz\":%lu,\"avg\":%u}],\"sim\":%s}",
      ezpp::kProtoVersion, EZPP_FW_VERSION, board(), serial_number(),
      static_cast<unsigned long>(rate), g_settings.acs_avg, g_settings.sim ? "true" : "false");
  return n < 0 ? 0 : (static_cast<size_t>(n) < cap ? static_cast<size_t>(n) : cap - 1);
}

}  // namespace device
