#include "board.h"

#include <Arduino.h>

#include "../../petdoor/config.h"
#include "plant.h"
#include "profiles.h"

namespace {

uint32_t g_now = 0;
DoorPlant *g_plant = nullptr;
uint8_t g_level[40] = {0};
void (*g_isr[40])() = {nullptr};

#if RELAY_ACTIVE_LOW
constexpr uint8_t kAssert = LOW;
#else
constexpr uint8_t kAssert = HIGH;
#endif

// The plant's vibration output: one edge is one level change on GPIO 33, and
// the sensor ISR is attached on CHANGE, so each one lands in the counter.
void vibrationEdge() {
  g_level[kPinVibration] ^= 1;
  if (g_isr[kPinVibration]) g_isr[kPinVibration]();
}

}  // namespace

namespace SimBoard {

void reset(uint32_t startMs) {
  g_now = startMs;
  g_plant = nullptr;
  for (auto &l : g_level) l = 0;
  for (auto &f : g_isr) f = nullptr;
}

void attach(DoorPlant *plant) {
  g_plant = plant;
  if (plant) plant->emitEdge = vibrationEdge;
}

uint32_t now() { return g_now; }

void advance(uint32_t ms) {
  for (uint32_t i = 0; i < ms; i++) {
    g_now++;  // wraps at 2^32 exactly as millis() does
    if (g_plant) g_plant->step(g_now);
  }
}

}  // namespace SimBoard

uint32_t millis() { return g_now; }
void delay(uint32_t ms) { SimBoard::advance(ms); }
void pinMode(uint8_t, uint8_t) {}

void digitalWrite(uint8_t pin, uint8_t level) {
  if (pin >= 40) return;
  g_level[pin] = level;
  if (!g_plant) return;
  if (pin == PIN_RELAY_OPEN) {
    g_plant->onRelay(DoorPlant::BTN_OPEN, level == kAssert, g_now);
  } else if (pin == PIN_RELAY_CLOSE) {
    g_plant->onRelay(DoorPlant::BTN_CLOSE, level == kAssert, g_now);
  }
}

int digitalRead(uint8_t pin) {
  if (g_plant) {
    // Reeds are normally open to ground with the internal pull-up: made reads
    // LOW. A broken wire therefore reads "not at that end", never an arrival.
    if (pin == kPinReedOpen) return g_plant->reedMade(DoorPlant::END_OPEN) ? LOW : HIGH;
    if (pin == kPinReedClosed) return g_plant->reedMade(DoorPlant::END_CLOSED) ? LOW : HIGH;
  }
  return pin < 40 ? g_level[pin] : HIGH;
}

void attachInterrupt(int interrupt, void (*isr)(), int) {
  if (interrupt >= 0 && interrupt < 40) g_isr[interrupt] = isr;
}
void detachInterrupt(int interrupt) {
  if (interrupt >= 0 && interrupt < 40) g_isr[interrupt] = nullptr;
}
