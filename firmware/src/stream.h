// Data port: turns device state into protocol packets on SerialUSB1.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace stream {
void begin();
bool start();     // HELLO, EVENT STREAM=1, then data
void stop();      // EVENT STREAM=0
bool active();
void poll();      // main loop: drain ACS and INA blocks, send STATUS / TIME_SYNC
// Sends an ERROR packet (only while streaming). Same codes as the command port.
void error(uint16_t code, const char* message);
// Sends a UART_LINE packet (only while streaming; dropped and counted if USB is full).
void uart_line(int64_t t_ns, uint8_t flags, const char* text, size_t len);

uint32_t packets_sent();
uint32_t packets_dropped();
uint16_t buffer_fill_permille();
}  // namespace stream
