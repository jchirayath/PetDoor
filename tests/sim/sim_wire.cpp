// sim_wire — the firmware's side of the log-server protocol, as a command-line
// tool, so tests/server/test_e2e.py can put the REAL firmware code on one end
// of the wire and the REAL server on the other.
//
//   sim_wire sign <key> <ts>                      body on stdin -> signature
//   sim_wire judge <key> <nonce> <ts> <sig>       reply on stdin -> verdict,
//                                                 then one "cmd <line>" each
//   sim_wire scenario <name> <epoch>              run a simulated door day,
//                                                 print the upload body
//
// `sign` and `judge` are WireAuth::signBody() / judgeReply() / splitCommands()
// — the code wifi_logger.cpp runs. `scenario` is SimDoor: the real actuator,
// policy and event log against the reference-door model, and its output is
// what WifiLogger::buildBody() would POST.

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <iterator>
#include <string>

#include "../../petdoor/actuator.h"
#include "../../petdoor/wire_auth.h"
#include "sim_door.h"

static std::string readStdin() {
  return std::string(std::istreambuf_iterator<char>(std::cin), std::istreambuf_iterator<char>());
}

static const char *verdictName(WireAuth::ReplyVerdict v) {
  switch (v) {
    case WireAuth::RV_TRUSTED: return "TRUSTED";
    case WireAuth::RV_NO_REQUEST: return "NO_REQUEST";
    case WireAuth::RV_NO_KEY: return "NO_KEY";
    case WireAuth::RV_PLAIN_ACK: return "PLAIN_ACK";
    case WireAuth::RV_UNSIGNED_ORDERS: return "UNSIGNED_ORDERS";
    case WireAuth::RV_MALFORMED: return "MALFORMED";
    case WireAuth::RV_BAD_SIGNATURE: return "BAD_SIGNATURE";
    case WireAuth::RV_NO_HASH: return "NO_HASH";
  }
  return "?";
}

static bool printCmd(const char *line, void *) {
  std::printf("cmd %s\n", line);
  return true;
}

// The door days the e2e test uploads. Each produces the events whose server-
// side handling — storage, dashboard, email — is what that test checks.
static int scenario(const char *name, uint32_t epoch) {
  SimConfig cfg;
  cfg.epochAtBoot = epoch;
  SimDoor sim(cfg);
  sim.boot();

  if (std::strcmp(name, "day") == 0) {
    // Walk up, through, and away: one beacon OPEN and one beacon CLOSE.
    sim.setBeacon(Beacon::visit(sim.now(), 40000, 8000, 60000, 8000));
    sim.run(4 * 60 * 1000);
  } else if (std::strcmp(name, "stall") == 0) {
    // Out and away, with something left in the doorway: every close stalls,
    // fails open, and after CLOSE_RETRY_LIMIT the door gives up.
    sim.plant.placeAt(1.0);
    sim.plant.obstruct(0.4);
    sim.setBeacon(Beacon::walk({{20000, Beacon::kAtDoor, Beacon::kAtDoor},
                                {10000, Beacon::kAtDoor, Beacon::kAway},
                                {3600000, Beacon::kAway, Beacon::kAway}},
                               sim.now()));
    sim.run(20 * 60 * 1000);
  } else if (std::strcmp(name, "hand") == 0) {
    // Nobody about, and somebody shuts the open door by hand. The reeds see
    // it, nothing commanded it, so the door logs UNCOMMANDED and — with the
    // collar away — goes MANUAL. The beacon is silent so that the automatic
    // path, which would otherwise close the door itself, stays inert.
    sim.plant.placeAt(1.0);
    sim.setBeacon(Beacon::walk({{3600000, Beacon::kSilent, Beacon::kSilent}}, sim.now()));
    sim.run(40000);
    sim.push(-1);
    sim.run(30000);
  } else {
    std::fprintf(stderr, "unknown scenario %s (day, stall, hand)\n", name);
    return 2;
  }
  std::fputs(sim.csvBody().c_str(), stdout);
  return 0;
}

int main(int argc, char **argv) {
  if (argc >= 4 && std::strcmp(argv[1], "sign") == 0) {
    const std::string body = readStdin();
    const String sig = WireAuth::signBody(String(body), argv[2], String(argv[3]));
    std::printf("%s\n", sig.c_str());
    return sig.length() ? 0 : 1;
  }
  if (argc >= 6 && std::strcmp(argv[1], "judge") == 0) {
    const std::string body = readStdin();
    const WireAuth::ReplyVerdict v =
        WireAuth::judgeReply(String(body), String(argv[4]), String(argv[5]), argv[3], argv[2]);
    std::printf("%s\n", verdictName(v));
    if (v == WireAuth::RV_TRUSTED) {
      int queued = 0, dropped = 0;
      // REMOTE_CMD_MAX_LEN, as wifi_logger.cpp passes it.
      WireAuth::splitCommands(String(body), REMOTE_CMD_MAX_LEN, printCmd, nullptr, queued,
                              dropped);
      if (dropped) std::printf("dropped %d\n", dropped);
    }
    return 0;
  }
  if (argc >= 4 && std::strcmp(argv[1], "scenario") == 0) {
    return scenario(argv[2], static_cast<uint32_t>(std::strtoul(argv[3], nullptr, 10)));
  }
  std::fprintf(stderr,
               "usage: sim_wire sign <key> <ts> | judge <key> <nonce> <ts> <sig> | "
               "scenario <day|stall|hand> <epoch>\n");
  return 2;
}
