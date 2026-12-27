// sim_door.h — the whole door in one object: the real control modules, driven
// in the order controlTask() drives them, against a DoorPlant.
//
// WHAT IS REAL HERE: DoorController, Actuator, Position, Vibration,
// ProximityTracker, EventLog, Maintenance and Schedule are the firmware's own
// .cpp files, unmodified. The door decision, the uploader's idle test and the
// uncommanded-travel test are the firmware's own door_policy.h. Which log rows
// an attempt produces is the firmware's own Actuator::failureLogRows() and
// commitLogRow().
//
// WHAT IS A COPY: the loop below, and the few lines in consoleDoor() /
// portalDoor() that stand in for the `o` key and the `door open` command. They
// mirror controlTask(), updatePosition(), driveDoor(), enterOverride() and
// applyRemoteCommand() in petdoor.ino, which cannot be compiled off the chip.
// The comments name each one. If those functions change ORDER or add a STEP,
// this file has to follow — that is the price of testing a sketch file, and it
// is why everything that could be lifted into a pure function was.
//
// WHAT IS NOT HERE: the radio itself (samples go straight into the tracker),
// WiFi (uploads are recorded as requests, and the body is built from the real
// event ring by csvBody()), the buzzer, the LED, the console's prose, the
// sensor-health fault latches, and vibration-INFERRED uncommanded travel
// (concludeVibrationRun). Those are covered elsewhere or not at all — see
// tests/sim/README.md.

#pragma once

#include <stdint.h>

#include <functional>
#include <string>
#include <vector>

#include "../../petdoor/actuator.h"
#include "../../petdoor/door.h"
#include "../../petdoor/door_policy.h"
#include "../../petdoor/eventlog.h"
#include "../../petdoor/proximity.h"
#include "beacon_trace.h"
#include "plant.h"
#include "profiles.h"

struct SimConfig {
  DoorProfile profile = kUpright;
  double startPos = 0.0;          // 0 closed, 1 open
  bool reeds = true;              // both limit switches fitted (reference door)
  bool vibration = true;          // vibration sensor on GPIO 33

  // What is stored on the device. 0/0 means nothing stored, which leaves the
  // compiled DOOR_TRAVEL_MS — 0, untimed — in force.
  uint32_t travelOpenMs = kRefConfiguredOpenMs;
  uint32_t travelCloseMs = kRefConfiguredCloseMs;
  uint32_t pulseMs = kRefPulseMs;

  // config.h defaults, set explicitly so no test depends on secrets.h.
  int enterDbm = -65;
  int exitDbm = -75;
  uint32_t enterDwellMs = 1500;
  uint32_t exitDwellMs = 15000;

  uint32_t startMs = 0;           // near 2^32 to cross the millis() wrap
  uint16_t bootNum = 1;
  uint32_t epochAtBoot = 0;       // 0 = NTP never answered: no clock, no schedule
  bool configured = true;         // a beacon address is set
  uint32_t advertEveryMs = 500;   // ~2 Hz, as the comments in petdoor.ino measure
  uint32_t seed = 0x5EED;
};

// One upload the door would have forced through the idle gate.
struct FlushRequest {
  uint32_t atMs;
  const char *why;  // "failure", "travel", "uncommanded"
};

class SimDoor {
 public:
  explicit SimDoor(const SimConfig &cfg = SimConfig());

  // Power on: begin() every module in setup()'s order. Call once.
  void boot();

  void setBeacon(Beacon::Trace t) { beacon_ = std::move(t); }

  // Run the control loop for `ms` of simulated time.
  void run(uint32_t ms);
  // Run until `done` holds, checked every tick. False if `maxMs` ran out.
  bool runUntil(const std::function<bool()> &done, uint32_t maxMs);
  // Convenience: until the door has arrived somewhere and nothing is in flight.
  bool runUntilSettled(uint32_t maxMs);

  // ---- a person ----------------------------------------------------------
  // The console's `o` and `x` (handleSerial): forced, SRC_MANUAL, takes manual
  // control, and an open starts the manual hold.
  ActuationResult consoleDoor(DoorState want);
  // The portal's `door open` / `door close` (applyRemoteCommand): the same,
  // as SRC_REMOTE.
  ActuationResult portalDoor(DoorState want);
  // `door auto` / `O`: hand control back to the beacon.
  void doorAuto();
  void setLocked(bool on) { locked_ = on; }
  bool startMaintenance(uint32_t ms);
  void endMaintenance();
  void push(int dir);  // a hand on the door

  // ---- what the door did ---------------------------------------------------
  uint32_t now() const;
  DoorPlant plant;
  DoorController door;
  ProximityTracker tracker;

  const std::vector<Actuator::Result> &results() const { return results_; }
  const std::vector<FlushRequest> &flushes() const { return flushes_; }
  bool manual() const { return manual_; }
  bool everSeen() const { return everSeen_; }

  // The event ring, as EventLog holds it.
  std::vector<LogEntry> events() const;
  int countEvents(LogEventType t) const;
  // The body WifiLogger::buildBody() would POST: the real csvHeader() and
  // formatCsvRow() over the real ring.
  std::string csvBody() const;

  // Idle accounting, from the real uploaderIdle(). The invariant worth
  // checking is that nothing was ever idle mid-travel.
  uint32_t idleMs() const { return idleMs_; }
  uint32_t idleWhileTravellingMs() const { return idleWhileTravellingMs_; }

  // A readable account of what happened, printed when a check fails.
  const std::vector<std::string> &timeline() const { return timeline_; }
  void dumpTimeline(size_t lastN = 40) const;

  // Register this door so a failed check prints its timeline.
  void explainFailures();

 private:
  void tick();
  void deliverSamples(uint32_t now);
  void updatePosition(uint32_t now);
  void drainActuator(uint32_t now);
  void driveDoor(uint32_t now);
  void reportTransitions(uint32_t now);
  void enterOverride(uint8_t src, uint32_t now);
  void clearOverride();
  void say(const char *fmt, ...) __attribute__((format(printf, 2, 3)));
  void record(LogEventType t, uint8_t detail, int16_t extra = 0);

  SimConfig cfg_;
  Beacon::Trace beacon_;
  uint32_t nextAdvertMs_ = 0;
  uint32_t advertRng_;

  bool booted_ = false;
  bool everSeen_ = false;
  bool locked_ = false;
  bool manual_ = false;
  uint32_t holdUntilMs_ = 0;
  bool lockRefusedAnnounced_ = false;
  ActuationResult lastLoggedRefusal_ = ACT_DONE;

  DoorState lastObserved_ = DOOR_UNKNOWN;
  DoorState lastKnownEnd_ = DOOR_UNKNOWN;
  uint32_t lastTravelEndedMs_ = 0;
  bool lastFix_ = false;
  bool lastReportedPresent_ = false;
  uint32_t lastTravelReportMs_ = 0;
  bool travelReportedOnce_ = false;

  uint32_t idleMs_ = 0;
  uint32_t idleWhileTravellingMs_ = 0;

  std::vector<Actuator::Result> results_;
  std::vector<FlushRequest> flushes_;
  std::vector<std::string> timeline_;
};

const char *eventName(uint8_t type);
