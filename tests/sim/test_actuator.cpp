// test_actuator.cpp — one actuation attempt, end to end, against the measured
// reference door.
//
// actuator.h names four failure modes of the vendor controller (F1-F4) and
// builds a state machine around them. Each test here puts the plant into one
// of those modes and checks the machine does what its comments promise — with
// the reference door's own numbers, so a timing assumption that is wrong for
// THIS door shows up here rather than on it.
//
// Requests go straight to Actuator::request(), as the control task would send
// them; SimDoor runs the loop that ticks it. Where the beacon matters the test
// says so.

#include "../../petdoor/actuator.h"
#include "board.h"
#include "check.h"
#include "sim_door.h"

static bool lastResult(const SimDoor &sim, Actuator::Result &out) {
  if (sim.results().empty()) return false;
  out = sim.results().back();
  return true;
}

// Measured time is press-release to reed, plus the reed's 50 ms debounce and
// up to one 100 ms control tick before anything looks.
static bool measuredMatches(uint32_t measured, uint32_t travel) {
  return measured >= travel && measured <= travel + SENSOR_DEBOUNCE_MS + 150;
}

TEST(a_cold_open_spends_one_press_waking_the_controller) {
  // F1: idle for hours, so the first press is swallowed. The firmware sends a
  // wake press, sees nothing move in WAKE_PROBE_MS, and presses again.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  check(Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false) == ACT_DONE, "open accepted");
  check(sim.runUntilSettled(30000), "the travel resolves");
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ARRIVED, "verified by the open reed");
  check(r.presses == 2 && (r.flags & LOGF_WOKE), "two presses: the wake, then the actuation");
  CHECKF(measuredMatches(r.measuredMs, kUpright.openMs + kUpright.openJitterMs) ||
             measuredMatches(r.measuredMs + kUpright.openJitterMs, kUpright.openMs),
         "measured %u ms against the upright open of %u±%u ms", r.measuredMs, kUpright.openMs,
         kUpright.openJitterMs);
  check(sim.plant.stats().wakeSwallowed == 1, "the controller really did swallow the first");
  check(sim.door.state() == DOOR_OPEN, "an arrival commits the belief");
}

TEST(a_warm_press_is_sent_once) {
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  // Just past the boot grace. The last press was at ~5 s (after the wake
  // press), so this close lands ~26 s later — inside WAKE_IDLE_MS's 30 s.
  sim.run(BOOT_GRACE_MS + 500 - sim.now());
  check(Actuator::request(DOOR_CLOSED, SRC_MANUAL, sim.now(), true) == ACT_DONE,
        "close accepted");
  sim.runUntilSettled(30000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ARRIVED && r.presses == 1 &&
            !(r.flags & LOGF_WOKE),
        "a controller used moments ago gets one press, no wake");
}

TEST(a_wake_press_that_moves_the_door_is_never_followed_by_another) {
  // F1 meets F3. If the controller was awake after all, the wake press IS the
  // actuation — and a second press mid-travel would be STOP. The vibration
  // sensor must see the motion and the firmware must not press again.
  SimDoor sim;
  sim.explainFailures();
  sim.plant.setSleepAfter(0);  // this controller never sleeps
  sim.boot();
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ARRIVED, "the door arrived");
  check(r.presses == 1, "exactly one press: the wake press, which did the job");
  check(sim.plant.stats().midTravelStops == 0, "no press ever stopped the moving door (F3)");
  check(sim.countEvents(LOG_WAKE) == 1, "logged as a wake press that actuated (WAKE detail 1)");
}

TEST(a_controller_that_sleeps_sooner_than_expected_is_recovered_by_a_retry) {
  // WAKE_IDLE_MS is a guess at the controller's sleep. If the controller
  // sleeps after 10 s and the firmware believes 30 s, a press 20 s after the
  // last is swallowed with no wake press before it. The swallow retry exists
  // for exactly this: nothing moved, so pressing again is safe.
  SimDoor sim;
  sim.explainFailures();
  sim.plant.setSleepAfter(10000);
  sim.boot();
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  // ~26 s after the last press: asleep by the controller's 10 s, awake by the
  // firmware's 30 s. So no wake press is sent and the first press is lost.
  sim.run(BOOT_GRACE_MS + 500 - sim.now());
  Actuator::request(DOOR_CLOSED, SRC_MANUAL, sim.now(), true);
  sim.runUntilSettled(40000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ARRIVED, "the close still arrived");
  check((r.flags & LOGF_RETRIED) && r.presses == 2, "one swallowed press, one retry");
  check(sim.countEvents(LOG_RETRY) == 1, "the retry is in the log");
}

TEST(a_press_that_moves_nothing_reports_no_move_and_keeps_the_belief) {
  // F4 and the 500 ms press: the relay clicks, nothing moves, every retry too.
  // The door is still where it was, so the belief must not move (invariant 15)
  // and the direction is put on ice so the beacon cannot hammer the relay.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.door.setPulseMs(500);
  sim.run(31000);
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_NO_MOVE, "NO_MOVE");
  CHECKF(r.presses == 2 + SWALLOW_RETRY_LIMIT, "%u presses: wake + first + %d retries",
         r.presses, SWALLOW_RETRY_LIMIT);
  check(sim.door.state() != DOOR_OPEN, "the belief did not move to OPEN");
  check(sim.plant.atClosed(), "and the door really is still closed");
  check(Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false) == ACT_RETRY_WAIT,
        "the same direction is cooled off rather than retried every tick");
  check(Actuator::request(DOOR_OPEN, SRC_MANUAL, sim.now(), true) == ACT_DONE,
        "a person can still press it straight away");
  check(sim.countEvents(LOG_NO_MOVEMENT) == 1, "NO_MOVE is in the log");
  check(r.vibrationRaw > 0, "the relay clicks reached the sensor: it is not reported dead");
}

TEST(a_stalled_close_fails_open_and_waits_minutes_to_retry) {
  // Invariant 14: something in the doorway. The close stalls, is reversed —
  // not retried — and the next attempt is CLOSE_RETRY_DELAY_MS away.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.plant.obstruct(0.4);
  sim.run(31000);
  Actuator::request(DOOR_CLOSED, SRC_BEACON, sim.now(), false);
  sim.runUntil([&] { return sim.results().size() >= 2 && !Actuator::busy(); }, 60000);

  check(sim.results().size() >= 2, "a stall and then a reversal");
  if (sim.results().size() < 2) return;
  const Actuator::Result &stall = sim.results()[0], &back = sim.results()[1];
  check(stall.outcome == Actuator::OUT_STALLED && stall.target == DOOR_CLOSED, "the close stalled");
  check(stall.attempt == 1 && !stall.gaveUp, "attempt 1 of the budget");
  check(back.target == DOOR_OPEN && back.source == SRC_FAILSAFE && (back.flags & LOGF_FAILSAFE),
        "the firmware reversed its own close");
  check(back.outcome == Actuator::OUT_ARRIVED && sim.plant.atOpen(),
        "and the door is open again, off whatever it stopped on");
  check(sim.plant.stats().midTravelStops == 0, "no press stopped a moving door");

  const uint32_t wait = Actuator::retryWaitRemainingMs(sim.now());
  CHECKF(wait > CLOSE_RETRY_DELAY_MS - 30000 && wait <= CLOSE_RETRY_DELAY_MS,
         "the next close is %u ms away; the policy says %u", wait, CLOSE_RETRY_DELAY_MS);
  check(Actuator::request(DOOR_CLOSED, SRC_BEACON, sim.now(), false) == ACT_RETRY_WAIT,
        "the beacon is refused until then");
}

TEST(after_the_retry_budget_the_door_stays_open) {
  // Invariant 14, the cap. The collar is away and stays away, so the beacon
  // asks for a close on every tick; the obstruction never clears. The door
  // must try CLOSE_RETRY_LIMIT times, give up, and then STAY OPEN — "a door
  // that silently resumed trying would defeat the point of a limit".
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.plant.obstruct(0.4);
  sim.setBeacon(Beacon::walk({{3600000, Beacon::kAway, Beacon::kAway}}, sim.now()));
  sim.run(30 * 60 * 1000);

  const uint32_t stalls = sim.plant.stats().stalls;
  CHECKF(stalls == CLOSE_RETRY_LIMIT,
         "the door drove onto the obstruction %u times in 30 min; the limit is %d", stalls,
         CLOSE_RETRY_LIMIT);
  check(sim.countEvents(LOG_GAVE_UP) == 1, "GAVE_UP was logged once");
  check(Actuator::gaveUp(), "and the door still says it has given up");
  check(sim.plant.atOpen() && !sim.plant.moving(), "it is standing open");
}

TEST(an_open_arriving_mid_close_always_supersedes) {
  // "Open it, something is under it" arriving while a close is in flight is
  // the request that must never be refused (invariant 13). The belief drops
  // to UNKNOWN so "already open" cannot refuse it.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.run(31000);
  Actuator::request(DOOR_CLOSED, SRC_BEACON, sim.now(), false);
  sim.runUntil([&] { return sim.plant.moving() && sim.plant.pos() < 0.6; }, 20000);
  check(sim.plant.moving(), "the close is under way");
  check(Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false) == ACT_DONE,
        "an open mid-close is accepted, never refused");
  sim.runUntilSettled(30000);
  check(sim.plant.atOpen(), "the door went back up");
  check(sim.plant.stats().reversals == 1 && sim.plant.stats().midTravelStops == 0,
        "one clean reversal, no STOP");
  check(sim.door.state() == DOOR_OPEN, "and believes it is open");
}

TEST(a_repeat_press_mid_travel_is_refused_not_sent) {
  // F3: same direction mid-travel would read as STOP and park the door.
  SimDoor sim;
  sim.boot();
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntil([&] { return sim.plant.moving(); }, 10000);
  const uint32_t presses = sim.door.pressCount();
  check(Actuator::request(DOOR_OPEN, SRC_MANUAL, sim.now(), true) == ACT_BUSY,
        "a second open mid-travel is ACT_BUSY, even forced");
  check(sim.door.pressCount() == presses, "and nothing was pressed");
  sim.runUntilSettled(30000);
  check(sim.plant.stats().midTravelStops == 0 && sim.plant.atOpen(), "the door completed");
}

TEST(without_reeds_an_arrival_is_assumed_and_says_so) {
  // Vibration only: the start is observable, the arrival is not. The belief
  // still moves — the only thing an open-loop door can do — but the row is not
  // VERIFIED, and that absence is the honest part.
  SimConfig cfg;
  cfg.reeds = false;
  SimDoor sim(cfg);
  sim.boot();
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ASSUMED, "ASSUMED");
  check(!(r.flags & LOGF_VERIFIED) && r.measuredMs == 0, "not verified, nothing measured");
  check(sim.door.state() == DOOR_OPEN, "the belief moved");
}

TEST(with_no_sensors_and_no_travel_time_nothing_is_claimed) {
  SimConfig cfg;
  cfg.reeds = false;
  cfg.vibration = false;
  cfg.travelOpenMs = cfg.travelCloseMs = 0;
  SimDoor sim(cfg);
  sim.boot();
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.run(5000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_UNTIMED, "UNTIMED: nothing to wait for");
}

TEST(the_configured_close_has_the_slack_claude_md_describes) {
  // CLAUDE.md: the stored close of 11,000 ms is right for FLAT and ~1.9 s too
  // generous upright. These are the numbers that claim rests on — if the
  // profile or the stored value changes, this says by how much.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.boot();
  sim.run(31000);
  Actuator::request(DOOR_CLOSED, SRC_MANUAL, sim.now(), true);
  sim.runUntilSettled(30000);
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ARRIVED, "upright close arrived");
  const int slack = static_cast<int>(kRefConfiguredCloseMs) - static_cast<int>(r.measuredMs);
  CHECKF(slack >= 1600 && slack <= 2100,
         "upright close measured %u ms against 11,000 configured: %d ms of slack "
         "(CLAUDE.md says ~1.9 s)", r.measuredMs, slack);
}

TEST(a_flat_door_on_upright_calibration_still_closes_inside_the_grace) {
  // The re-mounting hazard, the other way round: a door calibrated upright
  // (close ~9.1 s) then laid flat (close ~10.9 s, ±301). TRAVEL_GRACE_MS is
  // what absorbs it; this measures how much of the grace is left.
  SimConfig cfg;
  cfg.profile = kFlat;
  cfg.startPos = 1.0;
  cfg.travelOpenMs = 11366;
  cfg.travelCloseMs = 9105;  // the upright calibrate mean
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.run(31000);
  uint32_t worst = 0;
  for (int i = 0; i < 6; i++) {
    Actuator::request(DOOR_CLOSED, SRC_MANUAL, sim.now(), true);
    sim.runUntilSettled(30000);
    Actuator::Result r;
    if (lastResult(sim, r) && r.outcome != Actuator::OUT_ARRIVED) {
      check(false, "a flat close stalled against an upright calibration");
      return;
    }
    if (r.measuredMs > worst) worst = r.measuredMs;
    Actuator::request(DOOR_OPEN, SRC_MANUAL, sim.now(), true);
    sim.runUntilSettled(30000);
  }
  const int margin = static_cast<int>(9105 + TRAVEL_GRACE_MS) - static_cast<int>(worst);
  CHECKF(margin > 0, "slowest flat close %u ms; deadline %u ms; margin %d ms", worst,
         9105 + TRAVEL_GRACE_MS, margin);
  // reportOutcome() warns when an arrival lands within a second of the
  // deadline. Recorded here so a profile change that crosses it is noticed.
  CHECKF(margin > 1000, "margin %d ms — inside reportOutcome()'s one-second warning", margin);
}

TEST(a_travel_across_the_millis_wrap_is_timed_correctly) {
  // 49.7 days of uptime. Every deadline here is a signed delta; a travel that
  // starts before the wrap and arrives after it must still be an arrival.
  SimConfig cfg;
  cfg.startMs = 0xFFFFFFFFu - 60000;  // a minute before the wrap
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.run(55000);
  Actuator::request(DOOR_OPEN, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  check(sim.now() < 60000, "the clock really did wrap mid-travel");
  Actuator::Result r;
  check(lastResult(sim, r) && r.outcome == Actuator::OUT_ARRIVED, "still an arrival");
  CHECKF(measuredMatches(r.measuredMs + kUpright.openJitterMs, kUpright.openMs) ||
             measuredMatches(r.measuredMs, kUpright.openMs + kUpright.openJitterMs),
         "measured %u ms across the wrap", r.measuredMs);
}

TEST(a_close_just_after_the_millis_wrap_is_not_mistaken_for_boot) {
  // DoorController::check() tests `nowMs < BOOT_GRACE_MS`. After 49.7 days
  // millis() is small again, so for 30 s every close reads as "just booted".
  SimConfig cfg;
  cfg.startMs = 0xFFFFFFFFu - 40000;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.boot();
  sim.run(45000);  // five seconds past the wrap
  check(Actuator::request(DOOR_CLOSED, SRC_BEACON, sim.now(), false) != ACT_BOOT_GRACE,
        "a close 5 s after the millis() wrap is not refused as boot grace");
}

int main(int argc, char **argv) {
  return simtest_main(argc, argv, "actuator.cpp — attempts against the reference door");
}
