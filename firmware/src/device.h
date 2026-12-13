// Device-wide settings and identity, shared by commands and the stream.
#pragma once
#include <stdint.h>

#include <Arduino.h>

namespace device {
struct Settings {
  uint32_t acs_rate_hz;
  uint8_t acs_avg;
  bool sim;
};
Settings& settings();

const char* board();
const char* serial_number();
// Writes the capability descriptor (docs/spec.md §4) as one line of JSON.
size_t descriptor_json(char* out, size_t cap);
float temperature_c();
}  // namespace device
