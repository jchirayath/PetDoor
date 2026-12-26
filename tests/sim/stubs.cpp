#include "stubs.h"

#include "../../petdoor/ble_scanner.h"
#include "../../petdoor/chime.h"

namespace {
bool g_haveTravel = false;
uint32_t g_open = 0, g_close = 0;
bool g_haveAct = false;
uint32_t g_wake = 0, g_retry = 0;
uint8_t g_limit = 0;
uint32_t g_saves = 0;
}  // namespace

namespace SimNvs {
void setTravelPair(uint32_t o, uint32_t c) {
  g_haveTravel = true;
  g_open = o;
  g_close = c;
}
void setActuation(uint32_t w, uint32_t r, uint8_t l) {
  g_haveAct = true;
  g_wake = w;
  g_retry = r;
  g_limit = l;
}
uint32_t savedOpenMs() { return g_open; }
uint32_t savedCloseMs() { return g_close; }
uint32_t travelSaves() { return g_saves; }
}  // namespace SimNvs

namespace BleScanner {
// The legacy single-value key: never present on a simulated door.
bool loadStoredTravelMs(uint32_t &) { return false; }
bool loadStoredTravelPair(uint32_t &openMs, uint32_t &closeMs) {
  if (!g_haveTravel) return false;
  openMs = g_open;
  closeMs = g_close;
  return true;
}
void storeTravelPair(uint32_t openMs, uint32_t closeMs) {
  g_haveTravel = true;
  g_open = openMs;
  g_close = closeMs;
  g_saves++;
}
bool loadStoredActuation(uint32_t &wake, uint32_t &retry, uint8_t &limit) {
  if (!g_haveAct) return false;
  wake = g_wake;
  retry = g_retry;
  limit = g_limit;
  return true;
}
}  // namespace BleScanner

namespace Chime {
// No buzzer fitted. pinProblem() in position/vibration asks; nothing else here
// may, and the link fails if something starts to.
bool enabled() { return false; }
int pin() { return -1; }
}  // namespace Chime
