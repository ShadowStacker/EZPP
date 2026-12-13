// DUT serial-log capture on Serial1 (milestone 5): the DUT's TX goes to pin 0;
// each line it prints becomes a UART_LINE packet stamped with the time its
// first character arrived (docs/spec.md §2.3).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace dut_uart {
void begin();                  // off until UART ON
void set_on(bool on);
bool on();
bool set_baud(uint32_t baud);  // also while on
uint32_t baud();
void service();                // main loop: read bytes, finish lines
// SIM ON: the simulated node's lines instead of the pin.
void set_sim(bool on);
void sim_line(const char* text, size_t len, int64_t t_ns);

uint32_t lines();              // since power-up
uint32_t bytes();
const char* last_line();       // the latest complete line, for checking the wiring
}  // namespace dut_uart
