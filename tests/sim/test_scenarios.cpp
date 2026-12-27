// test_scenarios.cpp — the whole door through real situations: a collar
// walking up and away, a flat battery, a lock, a maintenance window, a person
// taking control, a hand on the panel, a schedule.
//
// Everything is live at once here: the beacon trace feeds the real proximity
// filters, the real policy decides, the real actuator drives the plant, and
// the real event log records it. The checks are what a keeper would ask —
// "did it let her in, how long did that take, did it shut behind her, did it
// shut on her" — plus the invariants that must hold throughout: the relays
// never crossed, no press ever stopped a moving door, and the radio was never
// handed to WiFi mid-travel.

#include "../../petdoor/actuator.h"
#include "../../petdoor/schedule.h"
#include "board.h"
#include "check.h"
#include "sim_door.h"

using Beacon::kAtDoor;
using Beacon::kAway;
using Beacon::kNearby;
using Beacon::kSilent;

// The invariants every scenario must keep, whatever else it checks.
static void invariants(const SimDoor &sim) {
  const auto &st = sim.plant.stats();
  CHECKF(st.interlockViolations == 0, "relays crossed %u times", st.interlockViolations);
  CHECKF(st.midTravelStops == 0, "a press stopped a moving door %u times (F3)", st.midTravelStops);
  CHECKF(sim.idleWhileTravellingMs() == 0, "WiFi had the antenna for %u ms mid-travel",
         sim.idleWhileTravellingMs());
}

static int travels(const SimDoor &sim, DoorState to, ActuationSource src) {
  int n = 0;
  for (const auto &r : sim.results()) {
    n += r.target == to && r.source == src &&
         (r.outcome == Actuator::OUT_ARRIVED || r.outcome == Actuator::OUT_ASSUMED);
  }
  return n;
}

TEST(a_visit_opens_promptly_and_closes_behind_her) {
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  // 40 s away, 8 s walking up, a minute in the doorway, 8 s walking off.
  sim.setBeacon(Beacon::visit(sim.now(), 40000, 8000, 60000, 8000));

  uint32_t presentAt = 0, openAt = 0;
  sim.runUntil([&] {
    if (!presentAt && sim.tracker.isPresent()) presentAt = sim.now();
    if (!openAt && sim.plant.atOpen()) openAt = sim.now();
    return openAt != 0;
  }, 90000);
  check(presentAt && openAt, "she was detected and the door opened");
  // A cold door: wake press, the probe window, the real press, the travel.
  const uint32_t lag = openAt - presentAt;
  const uint32_t budget = WAKE_PROBE_MS + 2 * (DIRECTION_CHANGE_GAP_MS + kRefPulseMs) +
                          kUpright.openMs + kUpright.openJitterMs + 300;
  CHECKF(lag <= budget, "PRESENT to fully open took %u ms (cold door budget %u ms)", lag, budget);

  sim.run(160000 - (sim.now() - 0));
  check(sim.plant.atClosed(), "the door is shut after she left");
  check(travels(sim, DOOR_OPEN, SRC_BEACON) == 1 && travels(sim, DOOR_CLOSED, SRC_BEACON) == 1,
        "exactly one beacon open and one beacon close — no thrash");
  check(sim.countEvents(LOG_OPEN) == 1 && sim.countEvents(LOG_CLOSE) == 1,
        "the log has the open and the close");
  int travelFlushes = 0;
  for (const auto &f : sim.flushes()) travelFlushes += std::string(f.why) == "travel";
  check(travelFlushes == 2, "each completed travel asked for an upload (the dashboard's 'is it open?')");
  invariants(sim);
}

TEST(the_close_waits_out_the_exit_dwell) {
  // EXIT_CONFIRM_MS of confirmed absence before a close is even asked for.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{60000, kAtDoor, kAtDoor}, {1000, kAtDoor, kSilent},
                              {3600000, kSilent, kSilent}}, sim.now()));
  sim.run(61000);
  const uint32_t leftAt = sim.now();
  // The REQUEST, not the motion: a cold close spends a wake press and the
  // probe window before the panel moves, which is the actuator's business.
  // Absence is confirmed once the fix goes stale (SAMPLE_MAX_AGE_MS after the
  // last advertisement) and has then held for the whole exit dwell.
  sim.runUntil([&] { return Actuator::busy(); }, 60000);
  const uint32_t waited = sim.now() - leftAt;
  CHECKF(waited >= cfg.exitDwellMs,
         "the close was asked for %u ms after she went silent (dwell %u ms)", waited,
         cfg.exitDwellMs);
  CHECKF(waited <= SAMPLE_MAX_AGE_MS + cfg.exitDwellMs + 1000,
         "and promptly once the dwell ran out: %u ms (stale %u + dwell %u)", waited,
         SAMPLE_MAX_AGE_MS, cfg.exitDwellMs);
  sim.runUntilSettled(30000);
  check(sim.plant.atClosed(), "and it closed");
  invariants(sim);
}

TEST(she_comes_back_while_it_is_closing_and_it_reopens) {
  // Invariant 4 and 13 together: the fast filter notices the return, the
  // reversal supersedes the close in flight.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{40000, kAtDoor, kAtDoor},
                              {6000, kAtDoor, kAway},
                              {23000, kAway, kAway},     // dwell expires, close starts
                              {2000, kAway, kAtDoor},    // ... and she is back
                              {3600000, kAtDoor, kAtDoor}},
                             sim.now()));
  bool sawClosing = false;
  sim.runUntil([&] {
    if (sim.plant.dir() < 0) sawClosing = true;
    return sawClosing && sim.plant.atOpen() && !Actuator::busy();
  }, 180000);
  check(sawClosing, "the door started to close");
  check(sim.plant.atOpen(), "and is open again with her at it");
  check(!sim.plant.atClosed() && sim.plant.stats().arrivedClosed == 0,
        "it never reached closed on her");
  check(sim.plant.stats().reversals >= 1, "it reversed mid-travel rather than finishing first");
  invariants(sim);
}

TEST(a_beacon_never_heard_never_moves_the_door) {
  // Invariant 5: a dead battery from power-on must not read as "absent".
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.boot();
  sim.setBeacon(Beacon::walk({{3600000, kSilent, kSilent}}, sim.now()));
  sim.run(10 * 60 * 1000);
  check(sim.plant.atOpen() && sim.door.pressCount() == 0,
        "ten minutes with no advertisement: open, and not one press");
}

TEST(a_beacon_that_dies_can_close_the_door_but_never_open_it) {
  // Invariant 3: stale signal closes, never opens.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{60000, kAtDoor, kAtDoor}, {3600000, kSilent, kSilent}},
                             sim.now()));
  sim.run(3 * 60 * 1000);
  check(sim.plant.atClosed(), "the battery died with her away: the door shut");
  check(sim.countEvents(LOG_FIX_LOST) >= 1, "FIX_LOST is in the log, which explains it");
  sim.run(10 * 60 * 1000);
  check(sim.plant.atClosed() && travels(sim, DOOR_OPEN, SRC_BEACON) == 0,
        "and nothing re-opened it on a stale signal");
  invariants(sim);
}

TEST(lingering_inside_the_hysteresis_band_does_not_thrash_the_motor) {
  // A collar parked a few dB inside the band for twenty minutes, with fades.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{3600000, kNearby, kNearby}}, sim.now(), 3, 0x1234));
  sim.run(20 * 60 * 1000);
  const size_t n = sim.results().size();
  CHECKF(n <= 1, "%zu travels in 20 min from a collar sitting in the band", n);
  invariants(sim);
}

TEST(booting_with_her_away_waits_out_the_grace_before_closing) {
  // Invariant 6: a power blip with the door open must not slam it.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{3600000, kAway, kAway}}, sim.now()));
  sim.runUntil([&] { return sim.plant.moving(); }, 120000);
  CHECKF(sim.now() >= BOOT_GRACE_MS, "the first close started at %u ms (grace %u ms)", sim.now(),
         BOOT_GRACE_MS);
  sim.runUntilSettled(40000);
  check(sim.plant.atClosed(), "and then it closed");
  invariants(sim);
}

TEST(a_locked_door_refuses_her_but_still_closes_behind_her) {
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.setLocked(true);
  sim.setBeacon(Beacon::visit(sim.now(), 40000, 8000, 60000, 8000));
  sim.run(110000);
  check(sim.plant.atClosed() && sim.door.pressCount() == 0, "locked: she was not let in");

  SimConfig open;
  open.startPos = 1.0;
  SimDoor sim2(open);
  sim2.explainFailures();
  sim2.boot();
  sim2.setLocked(true);
  sim2.setBeacon(Beacon::walk({{40000, kAtDoor, kAtDoor}, {8000, kAtDoor, kAway},
                               {3600000, kAway, kAway}}, sim2.now()));
  sim2.run(120000);
  check(sim2.plant.atClosed(), "a locked door that was open still closes when she leaves");
}

TEST(a_maintenance_window_holds_still_and_then_expires_by_itself) {
  // Invariant 10: inert both ways, and it ends on its own.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  check(sim.startMaintenance(5 * 60 * 1000), "a five-minute window opens");
  sim.setBeacon(Beacon::walk({{3600000, kAtDoor, kAtDoor}}, sim.now()));
  sim.run(4 * 60 * 1000);
  check(sim.door.pressCount() == 0 && sim.plant.atClosed(),
        "four minutes of collar at the door: nothing moved");
  sim.run(2 * 60 * 1000);
  check(sim.countEvents(LOG_MAINT) == 2, "the window's start and its expiry are both logged");
  check(sim.plant.atOpen(), "after it expired the door let her in");
  invariants(sim);
}

TEST(a_portal_open_holds_and_door_auto_hands_it_back) {
  // Invariant 24: manual control is a fact about a person. The door stays as
  // they left it and keeps calling in on the fast cadence while it does.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{3600000, kAway, kAway}}, sim.now()));
  sim.run(35000);
  check(sim.portalDoor(DOOR_OPEN) == ACT_DONE, "`door open` from the portal is accepted");
  check(sim.manual(), "and takes manual control");
  sim.run(15 * 60 * 1000);
  check(sim.plant.atOpen(), "fifteen minutes with her away: still open, as the person left it");
  CHECKF(sim.idleMs() > 10 * 60 * 1000,
         "held open, the uploader was idle for %u ms — it keeps collecting commands",
         sim.idleMs());
  check(sim.countEvents(LOG_OVERRIDE) == 1, "MANUAL logged once");

  sim.doorAuto();
  sim.run(60000);
  check(!sim.manual() && sim.plant.atClosed(), "`door auto`: the beacon closes it again");
  invariants(sim);
}

TEST(a_hand_closing_the_door_while_she_is_away_takes_manual_control) {
  // A measured uncommanded close with the collar away seizes the door
  // (invariant 24): logged, a flush requested, and nothing automatic moves it
  // until `door auto` — even when she later turns up. Somebody shut it on
  // purpose; the door does not second-guess them.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  // Silent, so the beacon path is inert and the door stays open until the hand.
  sim.setBeacon(Beacon::walk({{60000, kSilent, kSilent}, {5000, kAway, kAtDoor},
                              {3600000, kAtDoor, kAtDoor}}, sim.now()));
  sim.run(40000);
  sim.push(-1);
  sim.run(20000);
  check(sim.plant.atClosed(), "the hand shut it");
  check(sim.countEvents(LOG_UNCOMMANDED) == 1, "UNCOMMANDED logged");
  check(sim.manual(), "and with her away, the door is now under manual control");
  bool flushed = false;
  for (const auto &f : sim.flushes()) flushed |= std::string(f.why) == "uncommanded";
  check(flushed, "an upload was requested so the dashboard hears about it tonight");
  sim.run(5 * 60 * 1000);
  check(sim.tracker.isPresent() && sim.plant.atClosed(),
        "when she arrives later the beacon does NOT reopen it (manual)");
  sim.doorAuto();
  sim.run(30000);
  check(sim.plant.atOpen(), "`door auto` hands it back and it opens for her");
  invariants(sim);
}

TEST(a_hand_closing_the_door_on_her_does_not_lock_her_out) {
  // DOOR-2. The same hand, with the collar at the door: logged and flushed
  // exactly the same, but it does NOT seize the door, so the beacon reopens it.
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.setBeacon(Beacon::walk({{3600000, kAtDoor, kAtDoor}}, sim.now()));
  sim.run(40000);
  sim.push(-1);
  // Until the DOOR notices, not until the panel arrives: the reed is debounced
  // for SENSOR_DEBOUNCE_MS before the firmware sees the closed end.
  sim.runUntil([&] { return sim.countEvents(LOG_UNCOMMANDED) > 0; }, 20000);
  check(sim.countEvents(LOG_UNCOMMANDED) == 1, "UNCOMMANDED is still logged");
  check(!sim.manual(), "but the door is NOT under manual control");
  sim.run(30000);
  check(sim.plant.atOpen(), "and the beacon has reopened it for her");
  invariants(sim);
}

TEST(a_vendor_auto_close_does_not_shut_her_out) {
  // F2: the vendor controller was watched leaving the open limit ~15 s after
  // arriving, with nothing commanding it. The reeds see an uncommanded close.
  // Before DOOR-2 that seized manual control and the door stayed shut on the
  // animal standing at it. Now the beacon reopens it — and the vendor mode
  // shuts it again, so the door CYCLES for as long as she stays. Fail-open, but
  // a motor running every half minute; the UNCOMMANDED mail and chime are what
  // tell somebody to go and switch that mode off.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.plant.setAutoClose(15000);
  sim.setBeacon(Beacon::walk({{20000, kAway, kAway}, {5000, kAway, kAtDoor},
                              {3600000, kAtDoor, kAtDoor}}, sim.now()));
  uint32_t closedSince = 0, longestShut = 0;
  sim.runUntil([&] {
    if (sim.tracker.isPresent() && !sim.plant.atOpen()) {
      if (!closedSince) closedSince = sim.now();
      if (sim.now() - closedSince > longestShut) longestShut = sim.now() - closedSince;
    } else {
      closedSince = 0;
    }
    return false;
  }, 10 * 60 * 1000);
  check(sim.plant.stats().selfMoves >= 1, "the vendor controller did shut the door by itself");
  check(!sim.manual(), "it never took manual control while she was there");
  CHECKF(longestShut <= 40000,
         "the longest she was kept out was %u ms (a vendor close, then a cold reopen)",
         longestShut);
  CHECKF(sim.countEvents(LOG_UNCOMMANDED) >= 2,
         "every vendor close is logged as UNCOMMANDED (%d) — that is the evidence to act on",
         sim.countEvents(LOG_UNCOMMANDED));
  invariants(sim);
}

TEST(a_schedule_window_refuses_opening_only_with_a_real_clock) {
  // Invariant 11. 1794000000 is a Sunday; the window covers the whole day.
  SimConfig cfg;
  cfg.epochAtBoot = 1794000000;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  const char *problem = nullptr;
  check(Schedule::add(0, 1439, 0x7F, problem), "an all-day window is accepted");
  sim.setBeacon(Beacon::visit(sim.now(), 30000, 8000, 60000, 8000));
  sim.run(100000);
  check(sim.plant.atClosed() && sim.door.pressCount() == 0, "the window kept the door shut");
  int sched = 0;
  for (const LogEntry &e : sim.events()) sched += e.type == LOG_REFUSED && e.detail == 100;
  check(sched == 1, "logged ONCE as refused-by-schedule (detail 100, outside ActuationResult)");
}

TEST(a_schedule_window_is_inert_without_a_clock) {
  // A separate TEST, not a second door in the same one: EventLog's clock lives
  // in a static that only a reboot clears, so a second SimDoor in one process
  // would inherit the first one's clock.
  const char *problem = nullptr;
  SimDoor clockless;  // NTP never answered
  clockless.explainFailures();
  clockless.boot();
  check(Schedule::add(0, 1439, 0x7F, problem), "window added");
  clockless.setBeacon(Beacon::visit(clockless.now(), 30000, 8000, 60000, 8000));
  clockless.run(70000);
  check(clockless.plant.atOpen(), "without a clock the schedule is inert and she gets in");
}

TEST(the_upload_body_is_what_the_server_parses) {
  // The CSV the uploader would POST, from the real formatter over the real
  // ring: header, then one row per event, seven columns, epochs real.
  SimConfig cfg;
  cfg.epochAtBoot = 1794000000;
  SimDoor sim(cfg);
  sim.boot();
  sim.setBeacon(Beacon::visit(sim.now(), 40000, 8000, 60000, 8000));
  sim.run(160000);
  const std::string body = sim.csvBody();
  check(body.rfind("epoch,uptime_s,boot,event,detail,rssi,src\n", 0) == 0, "the header first");
  int rows = 0, sevenCols = 0;
  size_t at = body.find('\n') + 1;
  while (at < body.size()) {
    const size_t nl = body.find('\n', at);
    const std::string line = body.substr(at, nl - at);
    rows++;
    int commas = 0;
    for (char c : line) commas += c == ',';
    sevenCols += commas == 6;
    if (line.rfind("1794", 0) != 0) check(false, ("a row without a real epoch: " + line).c_str());
    at = nl + 1;
  }
  CHECKF(rows == static_cast<int>(sim.events().size()) && sevenCols == rows,
         "%d rows for %zu events, %d with seven columns", rows, sim.events().size(), sevenCols);
}

int main(int argc, char **argv) {
  return simtest_main(argc, argv, "scenarios — the whole door, beacon to log");
}
