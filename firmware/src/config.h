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

// Range bypass FETs: pin high = P-FET on = shunt bypassed.
constexpr uint8_t kPinBypassLo  = 4;   // shorts the 10 Ω shunt (CH3)
constexpr uint8_t kPinBypassMid = 5;   // shorts the 1 Ω shunt (CH2)

// INA3221 on Wire (I2C0): SDA pin 18, SCL pin 19.
constexpr uint8_t  kInaAddress = 0x40;            // A0 to GND
constexpr uint32_t kInaI2cHz   = 400000;
// Shunt values fitted to the INA3221 channels. Most modules come with 0.1 Ω
// on all three channels; CH2 and CH3 must be changed to 1 Ω and 10 Ω.
constexpr float kInaShuntOhm[3] = {0.1f, 1.0f, 10.0f};
constexpr uint8_t  kInaVdutChannel = 3;           // bus input closest to the DUT
constexpr uint32_t kInaCtShuntDefaultUs = 588;
constexpr uint32_t kInaCtBusDefaultUs   = 140;
constexpr uint16_t kInaAvgDefault       = 1;
// Shunt conversions shorter than this risk the readout racing the next
// conversion (one register read takes ~110 µs at 400 kHz).
constexpr uint32_t kInaCtShuntMinUs     = 332;
constexpr uint16_t kInaBlockCycles      = 32;     // cycles per INA_BLOCK packet
constexpr uint32_t kInaBlockMaxAgeMs    = 50;     // …or sooner, so the view stays live
constexpr uint32_t kRangeSettleUs       = 100;    // after a switch, data is flagged

// ACS724 nominal transfer in ADC counts: (2.5 V + 0.4 V/A · I) · ⅔ · 4095 / 3.3 V.
// The zero is tracked against the INA3221 while streaming.
constexpr float kAcsZeroCounts = 2.5f * (2.0f / 3.0f) * 4095.0f / 3.3f;   // ≈ 2068
constexpr float kAcsCountsPerA = 0.4f * (2.0f / 3.0f) * 4095.0f / 3.3f;   // ≈ 331

// DUT power switch (P-FET, last in the current path): pin high = DUT on.
constexpr uint8_t  kPinDutPower = 6;
constexpr uint32_t kDutLimitDefaultMa = 1000;   // overcurrent cut-off
constexpr uint32_t kDutLimitMinMa = 50;
constexpr uint32_t kDutLimitMaxMa = 3000;
constexpr uint32_t kDutCycleDefaultMs = 1000;

// Reserved for later milestones (documented here so nothing else grabs them):
//   0/1   Serial1 RX/TX   DUT UART capture            (M5)
//   2/3   LTC4150 INT/POL                             (M5)
//   7     INA3221 CRITICAL alert (not needed: the ACS724 trips faster)
//   8/9   trigger out / in                            (M8)
//   10-13 SPI, reserved for INA229 / fast ADC
//   16/17 Wire1, reserved for INA228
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
