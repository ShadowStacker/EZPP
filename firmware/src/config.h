// Pin map and build-time settings (see README "Pin map").
#pragma once
#include <stddef.h>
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

// LTC4150 coulomb counter (milestone 5). INT pulses low once per tick; POL
// gives the direction. Both are open-drain: the Teensy's pull-ups are enough.
constexpr uint8_t kPinLtcInt = 2;
constexpr uint8_t kPinLtcPol = 3;
// POL level while current flows from the LTC4150's IN side to its OUT side,
// i.e. towards the DUT ("discharge"). LOW on the common breakout.
constexpr uint8_t kLtcPolDischarge = 0;
constexpr float kLtcSenseOhm = 0.05f;        // breakout's sense resistor
constexpr uint32_t kLtcMinTickUs = 1000;     // edges closer than this are glitches

// Marker inputs M0–M3 (milestone 5): DUT GPIOs, 3.3 V logic. No pull-ups or
// pull-downs, so they draw no current from the DUT; enable only the ones
// that are wired (MARK:EN), or a floating input fires at random.
constexpr uint8_t kPinMarker[4] = {20, 21, 22, 23};
constexpr uint32_t kMarkerMaxEdgesPerSec = 5000;  // above this an input is switched off

// DUT serial log on Serial1 (milestone 5): DUT TX → pin 0 (RX1). Pin 1 is not
// driven, so nothing can back-power a switched-off DUT.
constexpr uint8_t kPinDutRx = 0;
constexpr uint32_t kDutUartBaudDefault = 115200;
constexpr uint32_t kDutUartBaudMin = 300;
constexpr uint32_t kDutUartBaudMax = 3000000;
constexpr uint32_t kDutUartIdleMs = 250;     // an unfinished line is sent after this
constexpr size_t kDutUartRxBuffer = 8192;    // ~90 ms at 921600 baud

// Triggers (milestone 8): a 100 µs pulse out on every trigger; an external
// trigger in (3.3 V logic, pulled down).
constexpr uint8_t kPinTrigOut = 8;
constexpr uint8_t kPinTrigIn = 9;

// Reserved (documented here so nothing else grabs them):
//   7     INA3221 CRITICAL alert (not needed: the ACS724 trips faster)
//   10-13 SPI, reserved for INA229 / fast ADC
//   16/17 Wire1, reserved for INA228

constexpr uint32_t kAcsRateDefault = 100000;  // samples per second
constexpr uint32_t kAcsRateMin     = 1000;
constexpr uint32_t kAcsRateMax     = 250000;
constexpr uint8_t  kAcsAvgDefault  = 4;       // ADC hardware averaging

constexpr uint16_t kAcsBlockSamples = 256;    // samples per ACS_BLOCK packet
constexpr uint16_t kAcsRingBlocks   = 32;     // ≈ 82 ms of buffering at 100 kSPS

constexpr uint32_t kStatusPeriodMs  = 1000;
constexpr uint32_t kSupplyPeriodMs  = 50;

}  // namespace cfg
