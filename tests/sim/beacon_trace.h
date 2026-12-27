// beacon_trace.h — what the radio hears from the collar, over time.
//
// A trace is a walk made of legs, each a straight line in dBm over some
// duration, with noise on top. The noise is the part that matters: a beacon
// sitting a few dB off a threshold never produces a clean crossing, and the
// whole filter-and-dwell design in proximity.* exists to survive that. A trace
// without noise would test the thresholds and nothing else.
//
// Noise model, deterministic per seed: uniform ±noiseDb on every advertisement,
// plus a deep fade of -12 dB on roughly one in twenty — the body-blocking and
// multipath drops that make a single sample worthless.
//
// kSilent is a leg with no advertisements at all: out of range, or a flat
// battery. The tracker cannot tell those apart, which is invariant 5.

#pragma once

#include <stdint.h>

#include <functional>
#include <memory>
#include <vector>

namespace Beacon {

constexpr int kSilent = 1;  // RSSI is never positive, so this cannot collide

using Trace = std::function<int(uint32_t tMs)>;

struct Leg {
  uint32_t ms;
  int fromDbm;  // kSilent for no advertisements during this leg
  int toDbm;
};

// Representative levels for the default thresholds (enter -65, exit -75).
constexpr int kAtDoor = -55;
constexpr int kNearby = -68;   // inside the hysteresis band: neither enter nor exit
constexpr int kAway = -88;

inline Trace walk(std::vector<Leg> legs, uint32_t startMs, int noiseDb = 3,
                  uint32_t seed = 0xBEAC0) {
  struct State {
    std::vector<Leg> legs;
    uint32_t start;
    int noise;
    uint32_t rng;
  };
  auto st = std::make_shared<State>(State{std::move(legs), startMs, noiseDb, seed ? seed : 1});
  return [st](uint32_t t) -> int {
    if (static_cast<int32_t>(t - st->start) < 0) return kSilent;
    uint32_t off = t - st->start;
    const Leg *leg = nullptr;
    uint32_t into = 0;
    for (const Leg &l : st->legs) {
      if (off < l.ms) { leg = &l; into = off; break; }
      off -= l.ms;
    }
    if (leg == nullptr) {  // past the end: hold the last level
      if (st->legs.empty()) return kSilent;
      leg = &st->legs.back();
      into = leg->ms;
    }
    if (leg->fromDbm == kSilent || leg->toDbm == kSilent) return kSilent;
    const double f = leg->ms ? static_cast<double>(into) / leg->ms : 1.0;
    double dbm = leg->fromDbm + (leg->toDbm - leg->fromDbm) * f;
    st->rng ^= st->rng << 13;
    st->rng ^= st->rng >> 17;
    st->rng ^= st->rng << 5;
    if (st->noise) dbm += static_cast<int>(st->rng % (2 * st->noise + 1)) - st->noise;
    if ((st->rng >> 8) % 20 == 0) dbm -= 12;  // a deep fade
    return static_cast<int>(dbm);
  };
}

// The usual day: away, walk up, stand in the doorway, walk off, gone.
inline Trace visit(uint32_t startMs, uint32_t awayMs, uint32_t approachMs, uint32_t stayMs,
                   uint32_t departMs, uint32_t seed = 0xBEAC0) {
  return walk({{awayMs, kAway, kAway},
               {approachMs, kAway, kAtDoor},
               {stayMs, kAtDoor, kAtDoor},
               {departMs, kAtDoor, kAway},
               {3600000, kAway, kAway}},
              startMs, 3, seed);
}

}  // namespace Beacon
