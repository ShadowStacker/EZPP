// Data port: turns device state into protocol packets on SerialUSB1.
#pragma once
#include <stdint.h>

namespace stream {
void begin();
bool start();     // HELLO, EVENT STREAM=1, then data
void stop();      // EVENT STREAM=0
bool active();
void poll();      // main loop: drain ACS and INA blocks, send STATUS / TIME_SYNC
// Sends an EVENT packet now (only while streaming).
void event(uint8_t kind, uint8_t a, uint16_t b, int32_t value);

uint32_t packets_sent();
uint32_t packets_dropped();
uint16_t buffer_fill_permille();
}  // namespace stream
