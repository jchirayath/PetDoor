// plant.h — a simulated door: the vendor controller, the motor, the reeds and
// the vibration sensor, as the firmware experiences them.
//
// The ESP32 does not drive a motor. It closes a relay across the button of a
// commercial controller that has modes and a sleep of its own, and every rule
// in actuator.h exists because of something that controller did on the bench.
// So that is what this models — not an idealised door, but the four measured
// failure modes and the physics around them:
//
//   F1  the controller SLEEPS; the first press after idle only wakes it
//   F2  it can MOVE THE DOOR BY ITSELF (an auto-close mode left enabled)
//   F3  a repeat press MID-TRAVEL in the same direction is STOP
//   F4  a swallowed press and "already there" both produce no movement
//
// plus: a press held shorter than the controller's debounce is not a press;
// an obstruction stops a closing door where it stands; a person can push it;
// a reed can lose its magnet; the vibration sensor can come unplugged.
//
// It also WATCHES the firmware. Every relay edge is checked against the
// interlock (invariant 7): both relays asserted at once is counted, and so is
// the shortest gap between releasing one direction and asserting the other.
// A test asserts on those counters rather than trusting the code that should
// have prevented them.
//
// Position is 0.0 (closed) to 1.0 (open). The reeds make exactly at the ends,
// because the profile's travel times are reed-to-reed.

#pragma once

#include <stdint.h>

#include "profiles.h"

class DoorPlant {
 public:
  enum Button : uint8_t { BTN_OPEN = 0, BTN_CLOSE = 1 };
  enum End : uint8_t { END_OPEN = 0, END_CLOSED = 1 };

  explicit DoorPlant(const DoorProfile &p, uint32_t seed = 0x5EED);

  // ---- the world, as a test arranges it -----------------------------------
  void placeAt(double pos);                // 0 closed, 1 open; stops any motion
  void obstruct(double pos);               // a closing door stops here
  void clearObstruction();
  void push(int dir, uint32_t nowMs);      // a person moves it: +1 open, -1 shut
  void setAutoClose(uint32_t afterArrivingOpenMs);  // F2; 0 disables
  void setSleepAfter(uint32_t ms) { sleepAfterMs_ = ms; }
  void setMinPress(uint32_t ms) { minPressMs_ = ms; }
  void setVibrationConnected(bool on) { vibConnected_ = on; }
  void setHearsRelay(bool on) { hearsRelay_ = on; }
  void breakReed(End e, bool broken) { reedBroken_[e] = broken; }
  void stickReed(End e, bool stuck) { reedStuck_[e] = stuck; }

  // ---- what a test can observe --------------------------------------------
  double pos() const { return pos_; }
  int dir() const { return dir_; }
  bool moving() const { return dir_ != 0; }
  bool atOpen() const { return pos_ >= 1.0; }
  bool atClosed() const { return pos_ <= 0.0; }

  struct Stats {
    uint32_t relayEdges = 0;
    uint32_t pressesSeen = 0;        // presses the controller registered
    uint32_t shortIgnored = 0;       // relay closed for less than the debounce
    uint32_t wakeSwallowed = 0;      // F1: press spent waking the controller
    uint32_t starts = 0;             // travels begun by a press
    uint32_t alreadyThere = 0;       // press toward the end it is at
    uint32_t midTravelStops = 0;     // F3 — the firmware must never cause one
    uint32_t reversals = 0;          // opposite press mid-travel
    uint32_t blockedStarts = 0;      // close pressed against an obstruction
    uint32_t stalls = 0;             // closing door stopped by an obstruction
    uint32_t selfMoves = 0;          // F2
    uint32_t arrivedOpen = 0;
    uint32_t arrivedClosed = 0;
    uint32_t edges = 0;              // vibration edges emitted
    uint32_t interlockViolations = 0;// both relays asserted at once
    uint32_t minReversalGapMs = UINT32_MAX;  // release of one to assert of other
    uint32_t maxHeldMs = 0;          // longest any relay stayed asserted
    uint32_t lastTravelMs = 0;       // last start-to-end-reed duration
  };
  const Stats &stats() const { return st_; }

  // ---- the board's side ----------------------------------------------------
  void onRelay(Button b, bool asserted, uint32_t nowMs);
  bool reedMade(End e) const;
  void step(uint32_t nowMs);              // advance one millisecond
  void (*emitEdge)(void) = nullptr;       // set by the board: toggles the pin

 private:
  void edge();
  void registerPress(Button b, uint32_t nowMs);
  void startTravel(int dir, uint32_t nowMs, bool byHand);
  uint32_t jitter(uint32_t spread);
  bool asleep(uint32_t nowMs) const;

  DoorProfile p_;
  uint32_t rng_;
  double pos_ = 0.0;
  int dir_ = 0;
  double speed_ = 0.0;                    // fraction of full travel per ms
  bool byHand_ = false;
  uint32_t travelStartMs_ = 0;
  bool closeAltNext_ = false;

  double obstructAt_ = -1.0;
  uint32_t autoCloseMs_ = 0;
  uint32_t arrivedOpenAtMs_ = 0;
  bool autoCloseArmed_ = false;
  uint32_t sleepAfterMs_;
  uint32_t minPressMs_;
  bool vibConnected_ = true;
  bool hearsRelay_ = true;
  bool reedBroken_[2] = {false, false};
  bool reedStuck_[2] = {false, false};

  bool everActive_ = false;               // never pressed: asleep from power-on
  uint32_t lastActivityMs_ = 0;
  uint32_t edgeAcc_ = 0;

  bool asserted_[2] = {false, false};
  uint32_t assertedAt_[2] = {0, 0};
  bool everReleased_[2] = {false, false};
  uint32_t releasedAt_[2] = {0, 0};
  int lastAsserted_ = -1;

  Stats st_;
};
