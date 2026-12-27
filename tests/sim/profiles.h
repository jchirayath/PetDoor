// profiles.h — the reference door, as measured.
//
// Every number below comes from "The reference door, as measured" in CLAUDE.md
// unless it says ASSUMED. Keep it that way: a profile tuned until the tests
// pass would be a test of the profile. When the door is re-measured, change
// the number here and let the tests say what that breaks.

#pragma once

#include <stdint.h>

struct DoorProfile {
  const char *name;

  // Reed-to-reed motor travel, ms. Reed-to-reed rather than stopwatch because
  // that is what the firmware can see and what its deadlines are measured in.
  uint32_t openMs;
  uint32_t closeMs;
  // The upright close is BIMODAL, not noisy: alternate travels land on one of
  // two values ~170 ms apart. 0 means unimodal.
  uint32_t closeAltMs;
  // Deterministic ± spread applied per travel, from the repeatability figures.
  uint32_t openJitterMs;
  uint32_t closeJitterMs;

  // A person pushing the door shut, measured as vibration rather than reeds.
  uint32_t handMs;

  // The vendor controller's own debounce: a relay held shorter than this is
  // not a press. Measured as "500 ms is swallowed, 1,500 ms works"; the exact
  // edge is ASSUMED to sit between them.
  uint32_t minPressMs;
  // F1: the controller sleeps after this much idle, and the first press after
  // that only wakes it. "Swallowed every time" after a long idle is measured;
  // the threshold is ASSUMED equal to WAKE_IDLE_MS's 30 s default, and
  // test_actuator.cpp has a case for a controller that sleeps sooner.
  uint32_t sleepAfterMs;

  // Vibration edges per second while the door moves (~2,900, measured), and
  // edges per relay contact change heard through the structure (ASSUMED small:
  // "even a badly mounted sensor hears the relay click").
  uint32_t edgesPerSec;
  uint32_t clickEdges;
};

// Mounted upright, as in service. Measured 2026-10-07, five calibrate passes.
// Gravity opposes the lift, so OPEN is the slow leg.
constexpr DoorProfile kUpright = {
    "upright",
    /*openMs=*/11366, /*closeMs=*/9034, /*closeAltMs=*/9209,
    /*openJitterMs=*/39,   // open spread 78 ms over n=5
    /*closeJitterMs=*/5,   // each close cluster tight to ~10 ms
    /*handMs=*/12500,
    /*minPressMs=*/700, /*sleepAfterMs=*/30000,
    /*edgesPerSec=*/2900, /*clickEdges=*/6,
};

// Lying flat on the bench, 20 cycles over an hour. CLOSE is the slow leg —
// the crossover that is the whole reason to re-measure after mounting.
constexpr DoorProfile kFlat = {
    "flat",
    /*openMs=*/10222, /*closeMs=*/10934, /*closeAltMs=*/0,
    /*openJitterMs=*/301,  // 602 ms range in each direction
    /*closeJitterMs=*/301,
    /*handMs=*/12500,
    /*minPressMs=*/700, /*sleepAfterMs=*/30000,
    /*edgesPerSec=*/2900, /*clickEdges=*/6,
};

// What the reference door has STORED, which is not what it measures: the close
// was raised to 11,000 ms on the mistaken "cold door" theory (see CLAUDE.md),
// so upright it carries ~1.9 s of slack. Tests that use these are testing the
// door as configured in service, slack and all.
constexpr uint32_t kRefConfiguredOpenMs = 11366;
constexpr uint32_t kRefConfiguredCloseMs = 11000;
constexpr uint32_t kRefPulseMs = 1500;      // 500 ms is swallowed

// Wiring of the reference door. Relays are the compiled defaults (16/17,
// active HIGH); the sensors are set at runtime on the device.
constexpr int kPinReedOpen = 32;
constexpr int kPinReedClosed = 25;
constexpr int kPinVibration = 33;
