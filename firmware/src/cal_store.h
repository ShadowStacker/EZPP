// Calibration in the Teensy's EEPROM (milestone 6, docs/spec.md §5).
// Loaded at power-up; the CAL:… commands edit a working copy, CAL:SAVE
// writes it. The firmware applies it only to its own decisions (the ACS724
// transfer for the fast path and the overcurrent cut-off); the data it sends
// stays raw, and the PC applies the calibration.
#pragma once
#include "calibration.h"

namespace cal {
void begin();
const ezpp::CalData& get();
ezpp::CalData& edit();          // then call changed()
void changed();                 // marks the working copy unsaved and applies it
void defaults();                // working copy = defaults (unsaved)
bool save();                    // write and verify; false if the EEPROM disagrees
const char* source();           // "eeprom", "default" or "unsaved"
ezpp::CalLoad load_result();    // what power-up found in the EEPROM
}  // namespace cal
