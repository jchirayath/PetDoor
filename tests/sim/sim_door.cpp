#include "sim_door.h"

#include <cstdarg>
#include <cstdio>

#include "../../petdoor/maintenance.h"
#include "../../petdoor/position.h"
#include "../../petdoor/schedule.h"
#include "../../petdoor/vibration.h"
#include "board.h"
#include "check.h"
#include "stubs.h"

// LOG_REFUSED's detail for a schedule window — petdoor.ino's kRefusedBySchedule,
// deliberately outside ActuationResult (invariant 17).
static constexpr uint8_t kRefusedBySchedule = 100;

const char *eventName(uint8_t type) { return EventLog::typeName(type); }

SimDoor::SimDoor(const SimConfig &cfg)
    : plant(cfg.profile, cfg.seed), cfg_(cfg), advertRng_(cfg.seed ^ 0xA5A5A5A5u) {}

uint32_t SimDoor::now() const { return SimBoard::now(); }

void SimDoor::say(const char *fmt, ...) {
  char b[200];
  va_list ap;
  va_start(ap, fmt);
  std::vsnprintf(b, sizeof b, fmt, ap);
  va_end(ap);
  char line[240];
  std::snprintf(line, sizeof line, "%9.1fs  %s", (now() - cfg_.startMs) / 1000.0, b);
  timeline_.push_back(line);
}

void SimDoor::record(LogEventType t, uint8_t detail, int16_t extra) {
  EventLog::record(t, detail, tracker.filteredRssi(), extra);
  say("log %s detail=%u extra=%d", EventLog::typeName(t), detail, extra);
}

void SimDoor::dumpTimeline(size_t lastN) const {
  std::printf("        --- the door's last %zu lines ---\n", lastN);
  const size_t from = timeline_.size() > lastN ? timeline_.size() - lastN : 0;
  for (size_t i = from; i < timeline_.size(); i++) std::printf("        %s\n", timeline_[i].c_str());
  std::printf("        --- plant: pos %.3f dir %d ---\n", plant.pos(), plant.dir());
}

namespace {
SimDoor *g_explained = nullptr;
void explain() {
  if (g_explained) g_explained->dumpTimeline();
}
}  // namespace

void SimDoor::explainFailures() {
  g_explained = this;
  simtest::onFail() = explain;
}

// setup(), the parts that concern the door, in setup()'s order.
void SimDoor::boot() {
  SimBoard::reset(cfg_.startMs);
  SimBoard::attach(&plant);
  plant.placeAt(cfg_.startPos);

  EventLog::begin(cfg_.bootNum);
  if (cfg_.epochAtBoot) EventLog::setEpoch(cfg_.epochAtBoot);
  Schedule::begin();

  if (cfg_.travelOpenMs || cfg_.travelCloseMs) {
    SimNvs::setTravelPair(cfg_.travelOpenMs, cfg_.travelCloseMs);
  }
  door.begin();
  door.setPulseMs(cfg_.pulseMs);
  Position::begin(cfg_.reeds ? kPinReedOpen : -1, cfg_.reeds ? kPinReedClosed : -1, true);
  Vibration::begin(cfg_.vibration ? kPinVibration : -1, false);
  Actuator::begin(&door);

  tracker.begin();
  tracker.reset();
  tracker.setThresholds(cfg_.enterDbm, cfg_.exitDbm);
  tracker.setDwell(cfg_.enterDwellMs, cfg_.exitDwellMs);

  record(LOG_BOOT, 1);
  nextAdvertMs_ = now();
  booted_ = true;
  say("boot #%u — %s profile, door at %.2f, travel %lu/%lu ms, pulse %lu ms", cfg_.bootNum,
      cfg_.profile.name, cfg_.startPos, (unsigned long)Actuator::travelMs(DOOR_OPEN),
      (unsigned long)Actuator::travelMs(DOOR_CLOSED), (unsigned long)door.pulseMs());
}

// ble_scanner.cpp's job: advertisements, as timestamped samples.
void SimDoor::deliverSamples(uint32_t t) {
  if (!beacon_ || !cfg_.configured) return;
  while (static_cast<int32_t>(t - nextAdvertMs_) >= 0) {
    const uint32_t at = nextAdvertMs_;
    advertRng_ ^= advertRng_ << 13;
    advertRng_ ^= advertRng_ >> 17;
    advertRng_ ^= advertRng_ << 5;
    // A little jitter: real advertising intervals are randomised by the spec.
    nextAdvertMs_ += cfg_.advertEveryMs + (advertRng_ % 21) - 10;
    const int rssi = beacon_(at);
    if (rssi == Beacon::kSilent) continue;
    tracker.addSample(rssi, 0, at);
    Maintenance::addSample(at, rssi);
    everSeen_ = true;
  }
}

// controlTask(), one pass. Same order as the firmware, step for step.
void SimDoor::tick() {
  const uint32_t start = now();

  deliverSamples(start);                         // 1. samples
  tracker.update(start);                         // 2. presence
  if (Maintenance::consumeExpired(start)) {      //    serviceMaintenance()
    record(LOG_MAINT, 0);
    say("maintenance window expired by itself");
  }
  Vibration::tick(start);                        // 4. evidence first ...
  updatePosition(start);
  Actuator::tick(start);                         //    ... then the actuator ...
  drainActuator(start);                          //    ... then what it concluded
  driveDoor(start);
  reportTransitions(start);

  // 4b. The uploader's gate, from the real uploaderIdle().
  const bool idle = uploaderIdle(Maintenance::active(start), manual_, tracker.isPresent(),
                                 door.state() == DOOR_OPEN, false, false, Actuator::busy());

  // A press inside this tick blocked for its width, so time may already have
  // moved. The next tick starts CONTROL_TICK_MS after this one began, or now,
  // whichever is later — exactly what waitForSample() with a timeout gives.
  const uint32_t spent = now() - start;
  if (spent < 100) SimBoard::advance(100 - spent);
  const uint32_t elapsed = now() - start;
  if (idle) {
    idleMs_ += elapsed;
    if (Actuator::busy()) idleWhileTravellingMs_ += elapsed;
  }
}

void SimDoor::run(uint32_t ms) {
  const uint32_t until = now() + ms;
  while (static_cast<int32_t>(until - now()) > 0) tick();
}

bool SimDoor::runUntil(const std::function<bool()> &done, uint32_t maxMs) {
  const uint32_t until = now() + maxMs;
  while (static_cast<int32_t>(until - now()) > 0) {
    tick();
    if (done()) return true;
  }
  return done();
}

bool SimDoor::runUntilSettled(uint32_t maxMs) {
  return runUntil([&] { return !Actuator::busy() && !plant.moving(); }, maxMs);
}

// updatePosition() in petdoor.ino, minus the console prose and the sensor-
// fault latch.
void SimDoor::updatePosition(uint32_t t) {
  if (!Position::enabled()) return;
  Position::tick(t);
  if (Position::fault()) return;

  const DoorState seen = Position::state();
  if (seen == lastObserved_) return;
  lastObserved_ = seen;
  if (seen == DOOR_UNKNOWN) return;

  const DoorState from = lastKnownEnd_;
  lastKnownEnd_ = seen;
  if (Actuator::busy()) return;

  const bool uncommanded =
      isUncommanded(from, seen, lastTravelEndedMs_, t, UNCOMMANDED_SETTLE_MS);
  if (door.observePosition(seen)) {
    if (uncommanded) {
      say("!! the door moved to %s and NOTHING commanded it", DoorController::stateName(seen));
      record(LOG_UNCOMMANDED, static_cast<uint8_t>(seen));
      if (uncommandedTakesControl(seen, tracker.isPresent())) {
        enterOverride(OVR_SRC_BY_HAND, t);
      } else {
        say("collar present: an uncommanded close does not take manual control");
      }
      flushes_.push_back({t, "uncommanded"});
    } else {
      say("switch says %s — belief corrected", DoorController::stateName(seen));
    }
  }
  if (seen == DOOR_CLOSED && Actuator::gaveUp()) {
    Actuator::clearGaveUp();
    say("the door is closed after all — resuming normal control");
  }
}

// drainActuatorNotes() and reportOutcome()'s log and upload decisions.
void SimDoor::drainActuator(uint32_t t) {
  Actuator::Note n;
  while (Actuator::popNote(n)) {
    say("note %s detail=%u%s", EventLog::typeName(n.type), n.detail,
        n.record ? "" : " (console only)");
    if (n.record) record(n.type, n.detail);
  }
  Actuator::Result r;
  while (Actuator::consumeResult(r)) {
    results_.push_back(r);
    say("travel to %s: %s in %lu ms, %u press(es), %lu edges%s%s",
        DoorController::stateName(r.target), Actuator::outcomeName(r.outcome),
        (unsigned long)r.measuredMs, r.presses, (unsigned long)r.vibrationRaw,
        r.gaveUp ? ", GAVE UP" : "", (r.flags & LOGF_FAILSAFE) ? ", failsafe" : "");

    Actuator::LogRow rows[2];
    const uint8_t nf = Actuator::failureLogRows(r, rows);
    for (uint8_t i = 0; i < nf; i++) record(rows[i].type, rows[i].detail, rows[i].extra);

    lastTravelEndedMs_ = now();
    if (lastTravelEndedMs_ == 0) lastTravelEndedMs_ = 1;

    Actuator::LogRow commit;
    const bool committed = Actuator::commitLogRow(r, commit);
    if (committed) record(commit.type, commit.detail, commit.extra);

    if (r.outcome == Actuator::OUT_NO_MOVE || r.outcome == Actuator::OUT_STALLED) {
      flushes_.push_back({t, "failure"});
    } else if (committed &&
               (!travelReportedOnce_ || (t - lastTravelReportMs_) >= DOOR_REPORT_MIN_MS)) {
      travelReportedOnce_ = true;
      lastTravelReportMs_ = t;
      flushes_.push_back({t, "travel"});
    }
  }
}

// driveDoor(): the verdict from door_policy.h, then the same refusal logging.
void SimDoor::driveDoor(uint32_t t) {
  uint8_t window = 0;
  const bool sched = Schedule::lockedNow(EventLog::haveEpoch(), EventLog::epochNow(), &window);
  DoorPolicyInputs in;
  in.maintenance = Maintenance::active(t);
  in.manual = manual_;
  in.configured = cfg_.configured;
  in.everSeen = everSeen_;
  in.locked = locked_;
  in.scheduled = sched;
  in.present = tracker.isPresent();
  in.holdActive = holdUntilMs_ != 0 && static_cast<int32_t>(holdUntilMs_ - t) > 0;
  const DoorVerdict v = decideDoor(in);

  if (v == DV_MAINTENANCE || v == DV_MANUAL || v == DV_UNCONFIGURED || v == DV_NEVER_HEARD) {
    return;
  }
  if (v == DV_REFUSED_LOCKED) {
    if (!lockRefusedAnnounced_) {
      lockRefusedAnnounced_ = true;
      if (sched && !locked_) {
        say("refused: schedule window [%u] is in force", window);
        record(LOG_REFUSED, kRefusedBySchedule);
      } else {
        say("refused: the door is locked");
      }
    }
    return;
  }
  lockRefusedAnnounced_ = false;
  if (v == DV_HELD) return;

  const DoorState want = (v == DV_WANT_OPEN) ? DOOR_OPEN : DOOR_CLOSED;
  const ActuationResult r = Actuator::request(want, SRC_BEACON, t, false);
  if (r == ACT_DONE) {
    lastLoggedRefusal_ = ACT_DONE;
    say("[door] %s — the collar is %s (rssi %d)", want == DOOR_OPEN ? "opening" : "closing",
        want == DOOR_OPEN ? "here" : "gone", tracker.filteredRssi());
    return;
  }
  if (r == ACT_LOCKED_OUT || r == ACT_BOOT_GRACE || r == ACT_GAVE_UP || r == ACT_RETRY_WAIT) {
    if (r != lastLoggedRefusal_) {
      lastLoggedRefusal_ = r;
      say("refused %s: %s", DoorController::stateName(want), DoorController::resultName(r));
      record(LOG_REFUSED, static_cast<uint8_t>(r));
    }
  }
}

// reportTransitions(): the fix edges are logged, presence only narrated.
void SimDoor::reportTransitions(uint32_t t) {
  const bool fix = tracker.hasFix(t);
  if (fix != lastFix_) {
    lastFix_ = fix;
    record(fix ? LOG_FIX_GOT : LOG_FIX_LOST, 0);
  }
  if (tracker.isPresent() != lastReportedPresent_) {
    lastReportedPresent_ = tracker.isPresent();
    say("[presence] %s (rssi %d)", lastReportedPresent_ ? "PRESENT" : "ABSENT",
        tracker.filteredRssi());
  }
}

void SimDoor::enterOverride(uint8_t src, uint32_t) {
  if (manual_) return;
  manual_ = true;
  record(LOG_OVERRIDE, 1, static_cast<int16_t>(src));
}

void SimDoor::clearOverride() {
  holdUntilMs_ = 0;
  if (!manual_) return;
  manual_ = false;
  record(LOG_OVERRIDE, 0);
}

ActuationResult SimDoor::consoleDoor(DoorState want) {
  const uint32_t t = now();
  if (want == DOOR_CLOSED) holdUntilMs_ = 0;
  const ActuationResult r = Actuator::request(want, SRC_MANUAL, t, true);
  say("console %s -> %s", want == DOOR_OPEN ? "o" : "x", DoorController::resultName(r));
  if (r != ACT_DONE) return r;
  enterOverride(OVR_SRC_CONSOLE, t);
  if (want == DOOR_OPEN && MANUAL_HOLD_MS > 0) {
    holdUntilMs_ = now() + MANUAL_HOLD_MS;
    if (holdUntilMs_ == 0) holdUntilMs_ = 1;
  }
  return r;
}

ActuationResult SimDoor::portalDoor(DoorState want) {
  const uint32_t t = now();
  const ActuationResult r = Actuator::request(want, SRC_REMOTE, t, true);
  say("portal door %s -> %s", want == DOOR_OPEN ? "open" : "close",
      DoorController::resultName(r));
  if (r != ACT_DONE) return r;
  enterOverride(OVR_SRC_PORTAL, t);
  if (want == DOOR_OPEN && MANUAL_HOLD_MS > 0) {
    holdUntilMs_ = now() + MANUAL_HOLD_MS;
    if (holdUntilMs_ == 0) holdUntilMs_ = 1;
  } else {
    holdUntilMs_ = 0;
  }
  return r;
}

void SimDoor::doorAuto() {
  say("door auto");
  clearOverride();
}

bool SimDoor::startMaintenance(uint32_t ms) {
  const char *problem = nullptr;
  const bool ok = Maintenance::start(now(), ms, problem);
  say("maint %lu ms -> %s", (unsigned long)ms, ok ? "open" : problem);
  if (ok) record(LOG_MAINT, 1);
  return ok;
}

void SimDoor::endMaintenance() {
  Maintenance::stop();
  record(LOG_MAINT, 2);
}

void SimDoor::push(int dir) {
  say("a hand pushes the door %s", dir > 0 ? "open" : "shut");
  plant.push(dir, now());
}

std::vector<LogEntry> SimDoor::events() const {
  std::vector<LogEntry> v;
  LogEntry e;
  for (uint16_t i = 0; i < EventLog::count(); i++) {
    if (EventLog::get(i, e)) v.push_back(e);
  }
  return v;
}

int SimDoor::countEvents(LogEventType t) const {
  int n = 0;
  for (const LogEntry &e : events()) n += (e.type == t);
  return n;
}

std::string SimDoor::csvBody() const {
  // WifiLogger::buildBody(), line for line.
  std::string body = EventLog::csvHeader();
  body += '\n';
  char row[96];
  for (const LogEntry &e : events()) {
    if (EventLog::formatCsvRow(e, row, sizeof row) == 0) continue;
    body += row;
    body += '\n';
  }
  return body;
}
