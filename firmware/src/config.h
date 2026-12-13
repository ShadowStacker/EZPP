// Pin map and build-time settings (see README "Pin map").
#pragma once
#include <stdint.h>

#ifndef EZPP_FW_VERSION
#define EZPP_FW_VERSION "0.0.0-dev"
#endif

namespace cfg {

// ACS724 fast current path
constexpr uint8_t kPinAcsOut    = 14;  // A0, via 10k/20k divider (×2/3)
constexpr uint8_t kPinAcsSupply = 15;  // A1, 5 V supply via 10k/10k divider (×1/2)

// Reserved for later milestones (documented here so nothing else grabs them):
//   0/1   Serial1 RX/TX   DUT UART capture            (M5)
//   2/3   LTC4150 INT/POL                             (M5)
//   4/5   range FETs BYP_LO / BYP_MID                 (M4)
//   6     DUT power switch                            (M4)
//   7     INA3221 CRITICAL alert                      (M3)
//   8/9   trigger out / in                            (M8)
//   10-13 SPI, reserved for INA229 / fast ADC
//   16/17 Wire1, reserved for INA228
//   18/19 Wire (I2C0) INA3221                         (M3)
//   20-23 marker inputs M0-M3                         (M5)

constexpr uint32_t kAcsRateDefault = 100000;  // samples per second
constexpr uint32_t kAcsRateMin     = 1000;
constexpr uint32_t kAcsRateMax     = 250000;
constexpr uint8_t  kAcsAvgDefault  = 4;       // ADC hardware averaging

constexpr uint16_t kAcsBlockSamples = 256;    // samples per ACS_BLOCK packet
constexpr uint16_t kAcsRingBlocks   = 32;     // ≈ 82 ms of buffering at 100 kSPS

constexpr uint32_t kStatusPeriodMs  = 1000;
constexpr uint32_t kSupplyPeriodMs  = 50;

}  // namespace cfg
