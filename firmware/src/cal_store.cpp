#include "cal_store.h"

#include <EEPROM.h>

#include "ranging.h"

namespace cal {
namespace {
constexpr int kAddr = 0;
ezpp::CalData g_cal;
ezpp::CalLoad g_load = ezpp::kCalBlank;
const char* g_source = "default";

ezpp::CalLoad read_eeprom(ezpp::CalData* out) {
  uint8_t buf[ezpp::kCalBytes];
  for (size_t i = 0; i < sizeof buf; ++i) buf[i] = EEPROM.read(kAddr + static_cast<int>(i));
  return ezpp::cal_decode(buf, sizeof buf, out);
}
}  // namespace

void begin() {
  g_load = read_eeprom(&g_cal);
  g_source = g_load == ezpp::kCalOk ? "eeprom" : "default";
  ranging::set_calibration(g_cal);
}

const ezpp::CalData& get() { return g_cal; }
ezpp::CalData& edit() { return g_cal; }

void changed() {
  g_source = "unsaved";
  ranging::set_calibration(g_cal);
}

void defaults() {
  g_cal = ezpp::CalData();
  changed();
}

bool save() {
  uint8_t buf[ezpp::kCalBytes];
  if (!ezpp::cal_encode(g_cal, buf, sizeof buf)) return false;
  for (size_t i = 0; i < sizeof buf; ++i) EEPROM.update(kAddr + static_cast<int>(i), buf[i]);
  ezpp::CalData check;
  if (read_eeprom(&check) != ezpp::kCalOk) return false;
  g_load = ezpp::kCalOk;
  g_source = "eeprom";
  return true;
}

const char* source() { return g_source; }
ezpp::CalLoad load_result() { return g_load; }
}  // namespace cal
