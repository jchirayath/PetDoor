// door_policy.h — whether the door may act, as pure functions.
//
// Three decisions that used to be written inline in petdoor.ino, each of them a
// safety property that fails SILENTLY:
//
//   decideDoor()     the order of the gates in driveDoor(). Get it wrong and a
//                    maintenance window stops blocking a close, or a lock starts
//                    blocking one — and the door still looks like it works.
//   uploaderIdle()   whether WiFi may take the antenna. Get it wrong and a held
//                    door goes half-deaf to the commands that would release it
//                    (invariant 24), or a travel is verified with the radio away.
//   isUncommanded()  whether a limit switch just saw a door nobody moved. Get it
//                    wrong and a late arrival seizes manual control, or a hand
//                    on the door goes unnoticed.
//
// Same rules as sensor_verdict.h, and for the same reason: no Arduino, no
// config.h, no globals, no clock. Every input arrives as an argument, which is
// what lets tests/sim walk the whole table instead of waiting for a door to
// misbehave. Keep them pure — the moment one reads a global, the table stops
// being enumerable.
//
// WHAT STAYS IN petdoor.ino: everything with a side effect. The chimes, the
// console lines, the event-log entries and the edge-triggered "said it once"
// latches all still live in driveDoor(), which now asks this file what to do
// and then does the talking.

#pragma once

#include <stdint.h>

// ---------------------------------------------------------------------------
// The automatic path: may the beacon move the door, and which way?
// ---------------------------------------------------------------------------

struct DoorPolicyInputs {
  bool maintenance;  // a maintenance window is open
  bool manual;       // g_override: a person has this door (invariant 24)
  bool configured;   // a beacon address is set
  bool everSeen;     // the beacon has been heard at least once since boot
  bool locked;       // the manual lock (g_locked)
  bool scheduled;    // a schedule window is in force — false without a clock
  bool present;      // the proximity tracker says the collar is here
  bool holdActive;   // the timed manual hold after a console/remote open
};

// In the order driveDoor() checks them. The order IS the policy: the first
// verdict that applies wins, and every test in tests/sim/test_policy.cpp is
// really a test of which gate outranks which.
enum DoorVerdict : uint8_t {
  DV_MAINTENANCE = 0,  // listening, not acting — BOTH directions (invariant 10)
  DV_MANUAL,           // a person has it — BOTH directions (invariant 24)
  DV_UNCONFIGURED,     // no beacon to follow
  DV_NEVER_HEARD,      // a flat beacon must not read as "absent" (invariant 5)
  DV_REFUSED_LOCKED,   // present, and the lock or a schedule forbids opening
  DV_HELD,             // absent, but a manual hold suppresses the close
  DV_WANT_OPEN,
  DV_WANT_CLOSE,
};

inline DoorVerdict decideDoor(const DoorPolicyInputs &in) {
  if (in.maintenance) return DV_MAINTENANCE;
  if (in.manual) return DV_MANUAL;
  if (!in.configured) return DV_UNCONFIGURED;
  if (!in.everSeen) return DV_NEVER_HEARD;
  // The lock and a schedule gate OPENING only. A locked door that is open still
  // closes when the collar leaves (invariant 11): refusing to close is the
  // dangerous direction, refusing to open is not.
  if ((in.locked || in.scheduled) && in.present) return DV_REFUSED_LOCKED;
  // The hold, conversely, suppresses CLOSING only. A manual `x` must never be
  // able to keep the door shut against an animal walking up to it.
  if (!in.present && in.holdActive) return DV_HELD;
  return in.present ? DV_WANT_OPEN : DV_WANT_CLOSE;
}

// True when the verdict means "ask the actuator for a travel".
inline bool verdictActs(DoorVerdict v) { return v == DV_WANT_OPEN || v == DV_WANT_CLOSE; }

// ---------------------------------------------------------------------------
// The uploader: may WiFi have the antenna?
// ---------------------------------------------------------------------------
//
// The radio is shared, so "idle" means nothing can be lost by not listening.
// Maintenance and manual control both make the automatic path inert, so both
// remove the reason the ordinary clause exists — and a held door that was not
// idle would call in only on the 30-minute heartbeat, deaf to the one command
// that releases it. A travel in flight is NEVER idle, whatever else holds: a
// reed arrival missed while WiFi had the antenna turns a good close into a
// reported stall, and a stalled close is reversed.
inline bool uploaderIdle(bool maintenance, bool manual, bool present, bool doorOpen,
                         bool consoleEntryOpen, bool otaWindowOpen, bool travelling) {
  if (travelling) return false;
  if (maintenance || manual) return true;
  return !present && !doorOpen && !consoleEntryOpen && !otaWindowOpen;
}

// ---------------------------------------------------------------------------
// A limit switch reports an end. Did anything command it?
// ---------------------------------------------------------------------------
//
// `from` is the END the door was last seen at, not the last READING — a door
// pushed by hand reads OPEN, then UNKNOWN for the whole transit, then CLOSED,
// so comparing against the previous reading always saw UNKNOWN and never
// fired. `seen` is the end it is at now. The ends are passed as plain integers
// (0 unknown, 1 open, 2 closed — DoorState's values) so this file need not
// include door.h and drag config.h in after it.
//
// Three conditions, all required: it was at a KNOWN end before (the first
// reading after boot is not a movement, we had simply not looked); it is at a
// DIFFERENT end now; and no travel resolved within `settleMs`, because a reed
// that makes just after a travel was given up on is that travel arriving late.
// `lastTravelEndedMs` of 0 means no travel has ever ended.
inline bool isUncommanded(uint8_t from, uint8_t seen, uint32_t lastTravelEndedMs,
                          uint32_t nowMs, uint32_t settleMs) {
  if (from == 0 || seen == 0 || from == seen) return false;
  if (lastTravelEndedMs == 0) return true;
  return (nowMs - lastTravelEndedMs) > settleMs;
}

// An uncommanded travel was MEASURED. Does it take manual control?
//
// Not always, because being wrong is not symmetric — the same argument as
// invariant 19. Manual control does not expire and makes the beacon inert, so
// a wrong seizure after a CLOSE leaves the door shut with nothing automatic to
// open it, while a wrong seizure after an OPEN leaves it open.
//
//   OPEN               always seizes: the worst case is a door held open.
//   CLOSED, absent     seizes: somebody shut a door nobody needs, and means it.
//   CLOSED, present    does NOT seize. The collar is at the door, so holding it
//                      shut is the one outcome that can lock her out. It is
//                      still logged, chimed and mailed; the beacon reopens it.
//
// The present case is not hypothetical. The vendor controller was watched
// leaving the open limit ~15 s after arriving (F2), and on a door with that
// mode left enabled the old rule turned the controller's own close into
// "a person took control" — the door stayed shut on the animal standing at it
// until somebody sent `door auto` (tests/sim, DOOR-2). Somebody who really
// wants the door shut with her there has `x`, `lock close` and the portal,
// all of which are commands and none of which is guessed at.
inline bool uncommandedTakesControl(uint8_t seen, bool present) {
  if (seen == 1) return true;           // DOOR_OPEN
  if (seen == 2) return !present;       // DOOR_CLOSED
  return false;
}
