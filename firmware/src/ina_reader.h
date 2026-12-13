// INA3221 precise path (milestone 3).
//
// The chip converts all three channels continuously. The main loop polls the
// conversion-ready flag shortly before each cycle should end, then reads the
// three shunt registers in conversion order (staying ahead of the next
// conversions) and the bus registers after them. Every value becomes an
// InaRecord stamped with the middle of the time it represents; records are
// sent in INA_BLOCK packets.
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "ina3221.h"

namespace ina {
struct Settings {
  uint32_t ct_shunt_us;
  uint32_t ct_bus_us;
  uint16_t avg;
  bool bus_on;
};
Settings& settings();

bool begin();       // probe and configure; false if no INA3221 answers
bool present();
bool configure();   // write settings() to the chip; false on I2C error
ezpp::ina3221::Timing timing();

// Simulated mode needs no chip; origin_ns lines the waveform up with the ACS one.
void start(bool simulate, int64_t origin_ns);
void stop();
bool running();
void service();     // call from the main loop as often as possible

// A finished block of records, or 0 if none is waiting. Call release_block()
// once it has been sent (or dropped).
size_t take_block(const ezpp::InaRecord** recs);
void release_block();

// Most recent raw values: shunt (40 µV counts) and bus (8 mV counts).
bool read_now(int16_t shunt[3], int16_t bus[3]);

uint32_t missed_cycles();  // cycles not delivered: read too late, I2C error, buffer full
uint32_t i2c_errors();
}  // namespace ina
