// test_door_controller.cpp — door.cpp against the plant: the relay interlock,
// the boot grace, the lockout, and what a press physically is.
//
// The plant watches every relay edge independently of the code under test, so
// "both relays were never energised at once" is checked by the thing that
// would have been shorted, not by the code that promised not to short it.

#include "../../petdoor/actuator.h"
#include "board.h"
#include "check.h"
#include "sim_door.h"

TEST(relays_are_interlocked_through_rapid_reversals) {
  // Invariant 7. Reverse the door twenty times mid-travel — the most hostile
  // sequence the actuator permits, since the opposite direction always
  // supersedes — and let the plant count.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.run(31000);  // out of the boot grace
  for (int i = 0; i < 20; i++) {
    Actuator::request(i % 2 ? DOOR_CLOSED : DOOR_OPEN, SRC_MANUAL, sim.now(), true);
    sim.run(3000);
  }
  const auto &st = sim.plant.stats();
  CHECKF(st.interlockViolations == 0, "both relays energised at once %u times", st.interlockViolations);
  CHECKF(st.minReversalGapMs >= sim.door.directionGapMs(),
         "shortest release-to-opposite-assert gap %u ms, interlock promises %u ms",
         st.minReversalGapMs, sim.door.directionGapMs());
  check(st.reversals > 0, "the sequence really did reverse the motor mid-travel");
}

TEST(a_press_is_exactly_the_configured_width) {
  SimDoor sim;
  sim.boot();
  const uint32_t before = sim.now();
  sim.door.press(DOOR_OPEN);
  const uint32_t took = sim.now() - before;
  CHECKF(took == sim.door.directionGapMs() + sim.door.pulseMs(),
         "press() blocked %u ms; expected gap %u + pulse %u", took, sim.door.directionGapMs(),
         sim.door.pulseMs());
  CHECKF(sim.plant.stats().maxHeldMs == sim.door.pulseMs(), "relay held %u ms, pulse is %u ms",
         sim.plant.stats().maxHeldMs, sim.door.pulseMs());
  check(sim.door.state() == DOOR_UNKNOWN, "a press is not an arrival: the belief does not move");
}

TEST(a_500ms_press_is_swallowed_by_this_controller) {
  // Measured: "1,500 ms stored on the device (500 ms is swallowed)". The relay
  // clicks and the door does not move — the symptom docs/WIRING.md describes.
  SimDoor sim;
  sim.boot();
  sim.door.setPulseMs(500);
  sim.plant.setSleepAfter(0);  // awake, so only the width is under test
  sim.door.press(DOOR_OPEN);
  sim.run(3000);
  check(sim.plant.stats().shortIgnored == 1 && !sim.plant.moving() && sim.plant.atClosed(),
        "a 500 ms press clicks the relay and moves nothing");
  sim.door.setPulseMs(1500);
  sim.door.press(DOOR_OPEN);
  sim.run(1000);
  check(sim.plant.moving(), "the stored 1,500 ms press moves the door");
}

TEST(the_boot_grace_refuses_every_close_even_forced) {
  // Invariant 6: a power blip must not slam the door on an animal in it. Not
  // even a person at the console can override this.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor open(cfg);
  open.explainFailures();
  open.boot();
  check(Actuator::request(DOOR_CLOSED, SRC_BEACON, open.now(), false) == ACT_BOOT_GRACE,
        "the beacon cannot close during the boot grace");
  check(Actuator::request(DOOR_CLOSED, SRC_MANUAL, open.now(), true) == ACT_BOOT_GRACE,
        "a FORCED console close is refused during the boot grace too");
  check(Actuator::request(DOOR_OPEN, SRC_BEACON, open.now(), false) != ACT_BOOT_GRACE,
        "opening is never held by the boot grace");
  open.run(BOOT_GRACE_MS);
  check(Actuator::request(DOOR_CLOSED, SRC_BEACON, open.now(), false) == ACT_DONE ||
            Actuator::busy(),
        "once the grace has passed the close goes through");
  check(open.plant.stats().midTravelStops == 0, "no press ever stopped a moving door");
}

TEST(closing_is_rate_limited_and_opening_never_is) {
  // The lockout stops the motor thrashing, but delaying an OPEN could trap an
  // animal outside a door it just watched close — so it applies to closes only.
  SimDoor sim;
  sim.boot();
  sim.run(31000);
  sim.door.commit(DOOR_OPEN, SRC_BEACON, sim.now());
  check(sim.door.check(DOOR_CLOSED, sim.now(), false) == ACT_LOCKED_OUT,
        "a close right after an actuation is locked out");
  sim.door.commit(DOOR_CLOSED, SRC_BEACON, sim.now());
  check(sim.door.check(DOOR_OPEN, sim.now(), false) == ACT_DONE,
        "an open right after an actuation is never locked out");
  sim.door.commit(DOOR_OPEN, SRC_BEACON, sim.now());
  check(sim.door.check(DOOR_CLOSED, sim.now(), true) == ACT_DONE,
        "a forced (person) close is not held by the lockout");
  sim.run(sim.door.minIntervalMs());
  check(sim.door.check(DOOR_CLOSED, sim.now(), false) == ACT_DONE,
        "after MIN_ACTUATION_INTERVAL_MS the beacon may close");
}

TEST(a_limit_switch_corrects_belief_without_moving_anything) {
  SimDoor sim;
  sim.boot();
  const uint32_t presses = sim.door.pressCount();
  check(sim.door.observePosition(DOOR_OPEN), "a switch reading changes the belief");
  check(!sim.door.observePosition(DOOR_UNKNOWN) && sim.door.state() == DOOR_OPEN,
        "mid-travel (UNKNOWN) never erases the last known end");
  check(sim.door.pressCount() == presses && !sim.door.hasActuated(),
        "an observation presses nothing and starts no lockout");
}

int main(int argc, char **argv) {
  return simtest_main(argc, argv, "door.cpp — relays, interlock, gates (against the plant)");
}
