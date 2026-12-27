// stubs.h — the two modules the simulator does not run.
//
// ble_scanner.cpp is the radio and chime.cpp is the LEDC peripheral; neither
// can run off the chip. What the real modules need from them is small:
// actuator.cpp reads and writes three NVS records through BleScanner, and
// position/vibration ask Chime which pin the buzzer is on. That is all that is
// stubbed, and a new call from a real module fails to LINK rather than being
// answered by a guess.
//
// The proximity samples that ble_scanner.cpp would deliver are fed straight
// into the real ProximityTracker by the harness — see sim_door.h.

#pragma once

#include <stdint.h>

namespace SimNvs {

// What Actuator::begin() will find "stored on the device". Unset means nothing
// stored, and the compiled defaults apply.
void setTravelPair(uint32_t openMs, uint32_t closeMs);
void setActuation(uint32_t wakeIdleMs, uint32_t retryDelayMs, uint8_t retryLimit);

// What calibration last wrote back, and how often.
uint32_t savedOpenMs();
uint32_t savedCloseMs();
uint32_t travelSaves();

}  // namespace SimNvs
