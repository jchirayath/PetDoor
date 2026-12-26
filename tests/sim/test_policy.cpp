// test_policy.cpp — the door's decisions as tables: door_policy.h, and which
// log rows an attempt produces (Actuator::failureLogRows / commitLogRow).
//
// decideDoor() has eight boolean inputs, so all 256 combinations are walked.
// The checks are PROPERTIES — the invariants in CLAUDE.md stated as "for every
// input" — rather than the function written out a second time. A second copy
// of the function would agree with the first and prove nothing; a property
// such as "the lock never stops a close" is what the code is supposed to obey.

#include "../../petdoor/actuator.h"
#include "../../petdoor/door_policy.h"
#include "check.h"

static DoorPolicyInputs from(unsigned bits) {
  DoorPolicyInputs in;
  in.maintenance = bits & 1;
  in.manual = bits & 2;
  in.configured = bits & 4;
  in.everSeen = bits & 8;
  in.locked = bits & 16;
  in.scheduled = bits & 32;
  in.present = bits & 64;
  in.holdActive = bits & 128;
  return in;
}

TEST(maintenance_and_manual_block_both_directions) {
  // Invariants 10 and 24: inert means inert, whatever else holds.
  bool ok = true;
  for (unsigned b = 0; b < 256; b++) {
    const DoorPolicyInputs in = from(b);
    const DoorVerdict v = decideDoor(in);
    if (in.maintenance && v != DV_MAINTENANCE) ok = false;
    if (!in.maintenance && in.manual && v != DV_MANUAL) ok = false;
  }
  check(ok, "a maintenance window or manual control makes the beacon inert in every state");
}

TEST(never_acts_without_a_beacon_heard_since_boot) {
  // Invariant 5: a flat beacon must not read as absent and shut the door.
  bool ok = true;
  for (unsigned b = 0; b < 256; b++) {
    const DoorPolicyInputs in = from(b);
    if ((!in.configured || !in.everSeen) && verdictActs(decideDoor(in))) ok = false;
  }
  check(ok, "no travel is requested before a configured beacon has been heard once");
}

TEST(the_lock_and_schedule_gate_opening_only) {
  // Invariant 11 and driveDoor(): the lock is an OPEN refusal. Toggling it
  // must never change what an ABSENT collar asks for.
  bool closeUnaffected = true, openBlocked = true, schedSameAsLock = true;
  for (unsigned b = 0; b < 256; b++) {
    DoorPolicyInputs in = from(b);
    DoorPolicyInputs flipped = in;
    flipped.locked = !in.locked;
    if (!in.present && decideDoor(in) != decideDoor(flipped)) closeUnaffected = false;
    if ((in.locked || in.scheduled) && decideDoor(in) == DV_WANT_OPEN) openBlocked = false;
    DoorPolicyInputs a = in, s = in;
    a.locked = true;  a.scheduled = false;
    s.locked = false; s.scheduled = true;
    if (decideDoor(a) != decideDoor(s)) schedSameAsLock = false;
  }
  check(closeUnaffected, "a locked door still closes when the collar leaves");
  check(openBlocked, "neither the lock nor a schedule window ever lets the beacon open");
  check(schedSameAsLock, "a schedule window refuses exactly what the lock refuses");
}

TEST(the_manual_hold_gates_closing_only) {
  // A manual `x` must never keep the door shut against an animal walking up.
  bool openUnaffected = true, closeHeld = true;
  for (unsigned b = 0; b < 256; b++) {
    DoorPolicyInputs in = from(b);
    DoorPolicyInputs flipped = in;
    flipped.holdActive = !in.holdActive;
    if (in.present && decideDoor(in) != decideDoor(flipped)) openUnaffected = false;
    if (in.holdActive && decideDoor(in) == DV_WANT_CLOSE) closeHeld = false;
  }
  check(openUnaffected, "the manual hold never changes what a PRESENT collar gets");
  check(closeHeld, "the manual hold never lets the beacon close");
}

TEST(an_ordinary_door_follows_the_collar) {
  DoorPolicyInputs in = from(4 | 8);  // configured, heard, nothing else
  check(decideDoor(in) == DV_WANT_CLOSE, "absent, nothing set: close");
  in.present = true;
  check(decideDoor(in) == DV_WANT_OPEN, "present, nothing set: open");
}

TEST(the_uploader_is_never_idle_mid_travel) {
  // Exhaustive over seven inputs. A reed arrival missed while WiFi had the
  // antenna turns a good close into a stall — and a stalled close is reversed.
  bool never = true, heldIdle = true, openNotIdle = true;
  for (unsigned b = 0; b < 128; b++) {
    const bool maint = b & 1, manual = b & 2, present = b & 4, open = b & 8, entry = b & 16,
               ota = b & 32, travelling = b & 64;
    const bool idle = uploaderIdle(maint, manual, present, open, entry, ota, travelling);
    if (travelling && idle) never = false;
    // Invariant 24: a held door calls in on the fast cadence.
    if (!travelling && (maint || manual) && !idle) heldIdle = false;
    if (!maint && !manual && (open || present) && idle) openNotIdle = false;
  }
  check(never, "no combination is idle while a travel is in flight");
  check(heldIdle, "maintenance or manual control is idle whenever nothing travels (invariant 24)");
  check(openNotIdle, "an open door or a present collar keeps the radio with BLE");
}

TEST(uncommanded_travel_needs_a_known_end_a_new_end_and_quiet) {
  const uint32_t settle = 5000;
  check(!isUncommanded(0, 2, 0, 100000, settle), "the first reading after boot is not a movement");
  check(!isUncommanded(1, 1, 0, 100000, settle), "same end is not a movement");
  check(!isUncommanded(1, 0, 0, 100000, settle), "mid-travel is not an end");
  check(isUncommanded(1, 2, 0, 100000, settle), "open to closed with no travel ever: uncommanded");
  check(!isUncommanded(1, 2, 96000, 100000, settle),
        "a reed making 4 s after a travel resolved is that travel arriving late");
  check(!isUncommanded(1, 2, 95000, 100000, settle), "exactly the settle time is still late");
  check(isUncommanded(1, 2, 94999, 100000, settle), "past the settle time: uncommanded");
  // Across the millis() wrap: the travel ended 10 s before the wrap, the reed
  // makes 2 s after it. 12 s apart, so this IS uncommanded.
  check(isUncommanded(1, 2, 0xFFFFFFFFu - 9999, 2000, settle),
        "the settle window is measured correctly across the millis() wrap");
  check(!isUncommanded(1, 2, 0xFFFFFFFFu - 999, 2000, settle),
        "3 s across the wrap is still inside the settle window");
}

TEST(an_uncommanded_close_never_seizes_a_door_she_is_standing_at) {
  // DOOR-2. Manual control does not expire, so seizing after a CLOSE with the
  // collar present is the one wrong guess that can lock her out.
  check(uncommandedTakesControl(1, false) && uncommandedTakesControl(1, true),
        "an uncommanded OPEN always takes control: the worst case is held open");
  check(uncommandedTakesControl(2, false), "an uncommanded CLOSE with her away takes control");
  check(!uncommandedTakesControl(2, true),
        "an uncommanded CLOSE with her at the door does NOT take control");
  check(!uncommandedTakesControl(0, false) && !uncommandedTakesControl(0, true),
        "mid-travel is not an end and decides nothing");
}

static Actuator::Result outcome(Actuator::Outcome o, DoorState t, bool gaveUp = false) {
  Actuator::Result r = {};
  r.outcome = o;
  r.target = t;
  r.source = SRC_BEACON;
  r.flags = LOGF_WOKE;
  r.attempt = gaveUp ? 3 : 1;
  r.gaveUp = gaveUp;
  return r;
}

TEST(every_outcome_logs_exactly_one_kind_of_row) {
  // A travel either committed (OPEN/CLOSE) or failed (NO_MOVE/STALLED), never
  // both and never neither. Both would be the old lie — an OPEN recorded for a
  // door that did not get there; neither would be a travel nobody can find.
  const Actuator::Outcome all[] = {Actuator::OUT_ARRIVED, Actuator::OUT_ASSUMED,
                                   Actuator::OUT_UNTIMED, Actuator::OUT_NO_MOVE,
                                   Actuator::OUT_STALLED};
  bool ok = true;
  for (Actuator::Outcome o : all) {
    for (DoorState t : {DOOR_OPEN, DOOR_CLOSED}) {
      Actuator::LogRow rows[2], c;
      const uint8_t nf = Actuator::failureLogRows(outcome(o, t), rows);
      const bool committed = Actuator::commitLogRow(outcome(o, t), c);
      if ((nf > 0) == committed) ok = false;
    }
  }
  check(ok, "each outcome produces a commit row or failure rows, never both or neither");

  Actuator::LogRow none[2], c;
  check(Actuator::failureLogRows(outcome(Actuator::OUT_NONE, DOOR_OPEN), none) == 0 &&
            !Actuator::commitLogRow(outcome(Actuator::OUT_NONE, DOOR_OPEN), c),
        "OUT_NONE writes nothing");
}

TEST(log_rows_carry_what_the_server_reads) {
  Actuator::LogRow rows[2], c;
  Actuator::Result arrived = outcome(Actuator::OUT_ARRIVED, DOOR_CLOSED);
  arrived.source = SRC_REMOTE;
  arrived.flags = LOGF_VERIFIED | LOGF_WOKE;
  check(Actuator::commitLogRow(arrived, c) && c.type == LOG_CLOSE && c.detail == SRC_REMOTE &&
            c.extra == (LOGF_VERIFIED | LOGF_WOKE),
        "a verified remote close logs CLOSE, detail=source, extra=flags");

  check(Actuator::failureLogRows(outcome(Actuator::OUT_NO_MOVE, DOOR_OPEN), rows) == 1 &&
            rows[0].type == LOG_NO_MOVEMENT && rows[0].detail == DOOR_OPEN,
        "a press that moved nothing logs NO_MOVE with the target");

  check(Actuator::failureLogRows(outcome(Actuator::OUT_STALLED, DOOR_CLOSED), rows) == 1 &&
            rows[0].type == LOG_STALLED && rows[0].extra == LOGF_WOKE,
        "a stall within budget logs STALLED alone, with the flags");

  check(Actuator::failureLogRows(outcome(Actuator::OUT_STALLED, DOOR_CLOSED, true), rows) == 2 &&
            rows[1].type == LOG_GAVE_UP && rows[1].detail == 3,
        "the stall that exhausts the budget adds GAVE_UP with the attempt count");

  check(Actuator::failureLogRows(outcome(Actuator::OUT_STALLED, DOOR_OPEN, true), rows) == 1,
        "GAVE_UP is a claim about the CLOSE budget; a stalled open never makes it");
}

int main(int argc, char **argv) {
  return simtest_main(argc, argv, "door_policy.h + log-row mapping — decision tables");
}
