// Data port: turns device state into protocol packets on SerialUSB1.
#pragma once
#include <stdint.h>

namespace stream {
void begin();
bool start();     // HELLO, EVENT STREAM=1, then data
void stop();      // EVENT STREAM=0
bool active();
void poll();      // main loop: drain ACS blocks, send STATUS / TIME_SYNC

uint32_t packets_sent();
uint32_t packets_dropped();
uint16_t buffer_fill_permille();
}  // namespace stream
