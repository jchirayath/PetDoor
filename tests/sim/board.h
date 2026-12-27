// board.h — the simulated ESP32: a millisecond clock and the pins, wired to a
// DoorPlant the way the reference door is wired.
//
//   PIN_RELAY_OPEN / PIN_RELAY_CLOSE (config.h)  ->  the controller's buttons
//   reeds on 32 / 25, INPUT_PULLUP, LOW = made   <-  the plant's ends
//   vibration on 33, edges into the attached ISR <-  the plant moving
//
// Time only moves when something calls advance() or delay(). Nothing runs in
// the background, so every test is deterministic to the millisecond.

#pragma once

#include <stdint.h>

class DoorPlant;

namespace SimBoard {

// Clock to `startMs`, all pins low, no ISRs, no plant. A start near 2^32 is how
// the millis() wrap is reached without simulating 49 days.
void reset(uint32_t startMs = 0);
void attach(DoorPlant *plant);

uint32_t now();
// Advance `ms`, stepping the plant once per millisecond.
void advance(uint32_t ms);

}  // namespace SimBoard
