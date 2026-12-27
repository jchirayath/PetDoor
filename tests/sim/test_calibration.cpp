// test_calibration.cpp — `calibrate` against a door whose travel times are
// known, so "it measured 11,366 ms" can be checked against the truth.
//
// The reference door was calibrated five times upright and once wrongly
// diagnosed as cold (CLAUDE.md). The questions here are the ones that matter
// for that history: does calibration measure what the door actually does, does
// it refuse to measure a door something else is moving (F2), and does a
// failed run leave the previous numbers alone?

#include "../../petdoor/actuator.h"
#include "board.h"
#include "check.h"
#include "sim_door.h"
#include "stubs.h"

static bool calibrate(SimDoor &sim, std::string &msg) {
  String m;
  // `maintenanceActive` is what petdoor.ino passes from Maintenance::active();
  // no beacon is fed, so the automatic path cannot move the door regardless.
  const bool ok = Actuator::startCalibration(sim.now(), true, m);
  msg = m.c_str();
  return ok;
}

static bool runToVerdict(SimDoor &sim) {
  return sim.runUntil([] { return !Actuator::calibrating(); }, CAL_QUIET_MS + 120000);
}

TEST(calibration_measures_the_upright_door) {
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.run(31000);
  std::string msg;
  check(calibrate(sim, msg), "calibration starts on a closed door with both reeds");
  check(runToVerdict(sim) && Actuator::calState() == Actuator::CAL_DONE, "and completes");

  const uint32_t open = Actuator::travelMs(DOOR_OPEN), close = Actuator::travelMs(DOOR_CLOSED);
  CHECKF(open >= kUpright.openMs - kUpright.openJitterMs &&
             open <= kUpright.openMs + kUpright.openJitterMs + 200,
         "adopted open %u ms; the door takes %u±%u", open, kUpright.openMs, kUpright.openJitterMs);
  // CLAUDE.md: "When this door goes back upright, re-calibrate and expect
  // close ≈ 9.1–9.5 s."
  CHECKF(close >= 9000 && close <= 9500, "adopted close %u ms; CLAUDE.md expects 9.1-9.5 s", close);
  check(SimNvs::travelSaves() == 1 && SimNvs::savedOpenMs() == open &&
            SimNvs::savedCloseMs() == close,
        "the adopted pair was written to NVS once");
  check(sim.plant.stats().midTravelStops == 0 && sim.plant.stats().interlockViolations == 0,
        "the run never stopped the door or crossed the relays");
}

TEST(calibration_on_a_flat_door_reverses_which_leg_is_slower) {
  // The crossover: flat, CLOSE is the slow leg; upright, OPEN is.
  SimConfig cfg;
  cfg.profile = kFlat;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.run(31000);
  std::string msg;
  calibrate(sim, msg);
  runToVerdict(sim);
  check(Actuator::calState() == Actuator::CAL_DONE, "completes");
  CHECKF(Actuator::travelMs(DOOR_CLOSED) > Actuator::travelMs(DOOR_OPEN),
         "flat: close %u ms is slower than open %u ms", Actuator::travelMs(DOOR_CLOSED),
         Actuator::travelMs(DOOR_OPEN));
}

TEST(a_vendor_auto_close_during_the_quiet_period_aborts_the_run) {
  // F2: the controller left the open limit ~15 s after arriving, twice, with
  // nothing commanding it. A travel timed while that happens is not a
  // measurement, so the quiet period exists to catch it.
  SimDoor sim;
  sim.explainFailures();
  sim.boot();
  sim.plant.setAutoClose(15000);
  Actuator::request(DOOR_OPEN, SRC_MANUAL, sim.now(), true);
  sim.runUntilSettled(30000);
  sim.run(BOOT_GRACE_MS + 500 - sim.now());
  std::string msg;
  check(calibrate(sim, msg), "starts while the door is standing open");
  runToVerdict(sim);
  check(Actuator::calState() == Actuator::CAL_FAILED, "the run fails");
  check(std::string(Actuator::calMessage()).find("quiet period") != std::string::npos,
        "and says the door moved during the quiet period");
  check(SimNvs::travelSaves() == 0, "nothing was adopted");
}

TEST(an_obstructed_calibration_adopts_nothing) {
  SimConfig cfg;
  cfg.startPos = 1.0;
  SimDoor sim(cfg);
  sim.explainFailures();
  sim.boot();
  sim.plant.obstruct(0.5);
  sim.run(31000);
  std::string msg;
  calibrate(sim, msg);
  runToVerdict(sim);
  check(Actuator::calState() == Actuator::CAL_FAILED, "a close that stalls fails the run");
  check(Actuator::travelMs(DOOR_CLOSED) == kRefConfiguredCloseMs &&
            Actuator::travelMs(DOOR_OPEN) == kRefConfiguredOpenMs,
        "the previous travel times stand");
  check(SimNvs::travelSaves() == 0, "nothing was written to NVS");
}

TEST(calibration_refuses_what_it_cannot_measure) {
  std::string msg;
  {
    SimDoor sim;
    sim.boot();
    String m;
    check(!Actuator::startCalibration(sim.now(), false, m),
          "refused without a maintenance window: the beacon could move the door");
  }
  SimConfig mid;
  mid.startPos = 0.5;
  SimDoor sim(mid);
  sim.boot();
  sim.run(200);
  check(!calibrate(sim, msg) && msg.find("between the two ends") != std::string::npos,
        "refused on a door between the two ends");
}

TEST(calibration_needs_both_reeds) {
  SimConfig cfg;
  cfg.reeds = false;
  SimDoor sim(cfg);
  sim.boot();
  std::string msg;
  check(!calibrate(sim, msg) && msg.find("BOTH ends") != std::string::npos,
        "refused with no limit switches, and says why");
}

TEST(the_calibrate_start_message_is_not_truncated) {
  // The compiler warns that this message overflows its 160-byte buffer
  // (-Wformat-truncation at actuator.cpp's startCalibration). What reaches the
  // console ends mid-sentence, cutting off the instruction that matters.
  SimDoor sim;
  sim.boot();
  sim.run(31000);
  std::string msg;
  calibrate(sim, msg);
  check(msg.find("the run aborts") != std::string::npos,
        "the calibrate message reaches the end of its warning about vendor modes");
}

int main(int argc, char **argv) {
  return simtest_main(argc, argv, "calibration — measuring the reference door");
}
