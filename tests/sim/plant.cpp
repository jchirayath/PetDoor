#include "plant.h"

DoorPlant::DoorPlant(const DoorProfile &p, uint32_t seed)
    : p_(p), rng_(seed ? seed : 1), sleepAfterMs_(p.sleepAfterMs), minPressMs_(p.minPressMs) {}

void DoorPlant::placeAt(double pos) {
  pos_ = pos < 0.0 ? 0.0 : (pos > 1.0 ? 1.0 : pos);
  dir_ = 0;
  speed_ = 0.0;
}

void DoorPlant::obstruct(double pos) { obstructAt_ = pos; }
void DoorPlant::clearObstruction() { obstructAt_ = -1.0; }
void DoorPlant::setAutoClose(uint32_t ms) { autoCloseMs_ = ms; }

void DoorPlant::push(int dir, uint32_t nowMs) {
  if (dir > 0 && atOpen()) return;
  if (dir < 0 && atClosed()) return;
  startTravel(dir > 0 ? 1 : -1, nowMs, /*byHand=*/true);
}

// xorshift32: deterministic, so a failing run fails the same way every time.
uint32_t DoorPlant::jitter(uint32_t spread) {
  if (spread == 0) return 0;
  rng_ ^= rng_ << 13;
  rng_ ^= rng_ >> 17;
  rng_ ^= rng_ << 5;
  return rng_ % (2 * spread + 1);  // caller subtracts `spread`
}

bool DoorPlant::asleep(uint32_t nowMs) const {
  if (sleepAfterMs_ == 0) return false;
  if (!everActive_) return true;
  return (nowMs - lastActivityMs_) >= sleepAfterMs_;
}

void DoorPlant::edge() {
  if (!vibConnected_) return;
  st_.edges++;
  if (emitEdge) emitEdge();
}

void DoorPlant::startTravel(int dir, uint32_t nowMs, bool byHand) {
  uint32_t full;
  if (byHand) {
    full = p_.handMs;
  } else if (dir > 0) {
    full = p_.openMs + jitter(p_.openJitterMs) - p_.openJitterMs;
  } else {
    full = (p_.closeAltMs && closeAltNext_) ? p_.closeAltMs : p_.closeMs;
    full = full + jitter(p_.closeJitterMs) - p_.closeJitterMs;
    closeAltNext_ = !closeAltNext_;
  }
  dir_ = dir;
  speed_ = 1.0 / static_cast<double>(full);
  byHand_ = byHand;
  travelStartMs_ = nowMs;
  autoCloseArmed_ = false;
}

void DoorPlant::onRelay(Button b, bool asserted, uint32_t nowMs) {
  if (asserted == asserted_[b]) return;
  st_.relayEdges++;
  // The contacts are the loudest thing the sensor hears all day, at both ends
  // of every press. The firmware blanks them; the plant makes sure there is
  // something to blank.
  if (hearsRelay_) {
    for (uint32_t i = 0; i < p_.clickEdges; i++) edge();
  }
  const int other = 1 - b;
  if (asserted) {
    if (asserted_[other]) st_.interlockViolations++;
    if (lastAsserted_ == other && everReleased_[other]) {
      const uint32_t gap = nowMs - releasedAt_[other];
      if (gap < st_.minReversalGapMs) st_.minReversalGapMs = gap;
    }
    asserted_[b] = true;
    assertedAt_[b] = nowMs;
    lastAsserted_ = b;
    return;
  }
  asserted_[b] = false;
  everReleased_[b] = true;
  releasedAt_[b] = nowMs;
  const uint32_t held = nowMs - assertedAt_[b];
  if (held > st_.maxHeldMs) st_.maxHeldMs = held;
  // The controller reads a button on RELEASE, after its own debounce. A relay
  // closed for less than that is a click and nothing more.
  if (held < minPressMs_) {
    st_.shortIgnored++;
    return;
  }
  registerPress(b, nowMs);
}

void DoorPlant::registerPress(Button b, uint32_t nowMs) {
  if (asleep(nowMs)) {
    // F1. The press is spent waking it, and the door does not move.
    st_.wakeSwallowed++;
    everActive_ = true;
    lastActivityMs_ = nowMs;
    return;
  }
  everActive_ = true;
  lastActivityMs_ = nowMs;
  st_.pressesSeen++;
  const int want = (b == BTN_OPEN) ? 1 : -1;

  if (dir_ != 0 && !byHand_) {
    if (dir_ == want) {
      // F3: same direction mid-travel reads as STOP, parking the door
      // wherever it is. The firmware's whole wake-press design exists to
      // never cause this, so a test asserts it stays at zero.
      st_.midTravelStops++;
      dir_ = 0;
      speed_ = 0.0;
      return;
    }
    st_.reversals++;
    startTravel(want, nowMs, false);
    return;
  }
  if ((want > 0 && atOpen()) || (want < 0 && atClosed())) {
    st_.alreadyThere++;  // F4: indistinguishable from a swallowed press
    return;
  }
  if (want < 0 && obstructAt_ >= 0.0 && pos_ <= obstructAt_) {
    st_.blockedStarts++;  // pressed against whatever is in the way
    return;
  }
  st_.starts++;
  startTravel(want, nowMs, false);
}

bool DoorPlant::reedMade(End e) const {
  if (reedStuck_[e]) return true;
  if (reedBroken_[e]) return false;
  return e == END_OPEN ? pos_ >= 1.0 : pos_ <= 0.0;
}

void DoorPlant::step(uint32_t nowMs) {
  // F2: an auto-close mode left enabled on the vendor controller.
  if (autoCloseMs_ && dir_ == 0 && atOpen() && autoCloseArmed_ &&
      (nowMs - arrivedOpenAtMs_) >= autoCloseMs_) {
    st_.selfMoves++;
    lastActivityMs_ = nowMs;
    startTravel(-1, nowMs, false);
  }
  if (dir_ == 0) return;

  pos_ += dir_ * speed_;
  edgeAcc_ += p_.edgesPerSec;
  while (edgeAcc_ >= 1000) {
    edgeAcc_ -= 1000;
    edge();
  }

  if (dir_ < 0 && obstructAt_ >= 0.0 && pos_ <= obstructAt_) {
    pos_ = obstructAt_;
    dir_ = 0;
    speed_ = 0.0;
    st_.stalls++;
    lastActivityMs_ = nowMs;
    return;
  }
  // A small tolerance, so a travel lands on its reed at the profile's
  // duration rather than one floating-point step later.
  if (pos_ >= 1.0 - 1e-9) {
    pos_ = 1.0;
    dir_ = 0;
    st_.arrivedOpen++;
    st_.lastTravelMs = nowMs - travelStartMs_;
    arrivedOpenAtMs_ = nowMs;
    autoCloseArmed_ = !byHand_;
    lastActivityMs_ = nowMs;
  } else if (pos_ <= 1e-9) {
    pos_ = 0.0;
    dir_ = 0;
    st_.arrivedClosed++;
    st_.lastTravelMs = nowMs - travelStartMs_;
    lastActivityMs_ = nowMs;
  }
}
