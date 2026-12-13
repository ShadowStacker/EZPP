// Auto-ranging and the ACS724 fast path (milestone 4).
//
// Every ACS724 sample goes through on_acs_sample() inside the ADC interrupt:
// a 16-sample average trips the range up (and the DUT off, past the
// overcurrent limit) within microseconds. Once per INA3221 cycle,
// on_ina_cycle() runs the precise up/down decisions (lib/ezpp_core/autorange)
// and keeps the fast path's trip levels lined up with the INA3221 by
// tracking the ACS724's zero.
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "autorange.h"
#include "calibration.h"
#include "ina3221.h"

namespace ranging {
void reset();                                    // at stream start
void on_acs_sample(uint16_t raw, uint64_t idx);  // ADC interrupt
void on_ina_cycle(const ezpp::InaRecord* recs, size_t n, int64_t t_ready);  // main loop
void refresh_limits();                           // after DUT:LIMIT changes
float acs_zero_counts();
// ACS724 transfer and INA3221 gains from the calibration (cal_store).
void set_calibration(const ezpp::CalData& c);
bool fast_path_armed();
const ezpp::AutoRangeConfig& config();
}  // namespace ranging
