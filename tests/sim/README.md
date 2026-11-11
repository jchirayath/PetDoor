# Door simulation tests

The firmware's own control modules, compiled on your machine and run against a
model of the reference door. No board, no relay, no beacon, no Arduino
toolchain: a C++17 compiler.

```bash
tests/run.sh                 # every suite in the repo, one issue list (start here)
tests/sim/run.sh             # just these
tests/sim/run.sh actuator    # suites whose names match
```

A built suite takes a filter too, and `-l` lists its tests:
`./test_actuator stall`.

## What it is for

`CLAUDE.md` used to call the actuator, the door decision and the remote channel
"the honest boundary": things that need a chip, a radio or a relay. Most of that
logic doesn't need them. It needs *time* and *a door that behaves like the real
one*, and this directory provides both:

- **`delay()` advances a simulated clock**, and the door moves while it does.
  A 1,500 ms press costs 1,500 simulated ms, exactly as it blocks the control
  task on the chip.
- **`plant.*` is the door as the firmware meets it**: a vendor controller that
  sleeps (F1), can move the door by itself (F2), reads a repeat press as STOP
  (F3), and ignores a press shorter than its debounce, plus obstructions, a
  hand on the panel, a reed without its magnet, and a vibration sensor that
  comes unplugged. It also **watches the firmware**, independently counting
  relay overlaps (invariant 7) and mid-travel STOPs (F3).
- **`profiles.h` holds the numbers measured on the reference door**: upright
  and flat travel times, the bimodal upright close, 2,900 vibration edges/s,
  the 1,500 ms pulse. Anything not measured is labelled `ASSUMED`. When the
  door is re-measured, change the number there and let the tests say what
  breaks.

## What is real and what is a copy

| Real firmware, unmodified | A copy, which must follow the firmware |
|---|---|
| `door.cpp`, `actuator.cpp`, `position.cpp`, `vibration.cpp`, `proximity.cpp`, `beacon.cpp`, `eventlog.cpp`, `maintenance.cpp`, `schedule.cpp`, `wire_auth.cpp` | the control loop in `sim_door.cpp`, which mirrors `controlTask()`, `updatePosition()`, `driveDoor()` and `reportTransitions()` |
| `door_policy.h`: the door decision, the uploader's idle test, uncommanded-travel detection | `consoleDoor()` / `portalDoor()`, standing in for the `o` key and `door open` |
| `Actuator::failureLogRows()` / `commitLogRow()`: which log rows an attempt writes | `csvBody()`, which is `WifiLogger::buildBody()`'s six-line loop |

`petdoor.ino` can't be compiled off the chip, so whatever stays in it has to be
copied here. That's why the decisions were lifted into `door_policy.h`, the
log mapping into `actuator.cpp` and the signatures into `wire_auth.cpp`. **If
`controlTask()` changes order or gains a step, `sim_door.cpp` has to follow.**
The comments there name the function each block mirrors.

Not simulated: the radio itself (samples go straight into the real tracker),
WiFi scheduling (forced uploads are recorded as requests), the buzzer and LED,
the sensor-fault latches in `reportOutcome()`, and vibration-*inferred*
uncommanded travel (`concludeVibrationRun()`). Those remain verified by
compiling and by running the door.

## The suites

| Suite | Covers |
|---|---|
| `test_policy` | `door_policy.h` over all 256 input combinations, stated as the invariants (lock never stops a close, hold never stops an open, never idle mid-travel, …), and the outcome → log-row mapping |
| `test_door_controller` | the interlock under rapid reversal, press width, the 500 ms press this controller swallows, boot grace, the close-only lockout |
| `test_actuator` | cold and warm presses, a wake press that actuates (F1 vs F3), a controller that sleeps sooner than `WAKE_IDLE_MS`, NO_MOVE, stall → fail-open → retry delay → give up, reversal mid-close, open-loop fallbacks, the configured-vs-measured slack, the `millis()` wrap |
| `test_calibration` | measures the upright and flat doors correctly, aborts on an F2 self-move, adopts nothing from a failed run, refuses what it cannot measure |
| `test_scenarios` | whole visits with a noisy beacon: open latency, exit dwell, the return mid-close, a dead battery, the hysteresis band, lock, schedule, maintenance expiry, manual control, a hand on the door |
| `test_wire` | HMAC against RFC 4231, every reply verdict including replay and tampering, command splitting |
| `sim_wire` | not a test: the bridge `tests/server/test_e2e.py` uses to put the firmware's signer, verifier and upload bodies against the real server |

## Writing a test

Each `TEST` runs in its **own forked process** (see `check.h`). The firmware keeps
its state in statics with no reset, because on the chip a reset is a reboot,
so a fork is what gives every test a freshly booted door. One consequence:
**use one `SimDoor` per TEST.** A second door in the same process inherits the
first one's statics, such as `EventLog`'s clock.

```cpp
TEST(a_close_onto_a_bucket_reopens) {
  SimConfig cfg;
  cfg.startPos = 1.0;                 // open
  SimDoor sim(cfg);
  sim.explainFailures();              // a failed check prints the door's timeline
  sim.boot();
  sim.plant.obstruct(0.4);
  sim.run(31000);                     // past the boot grace
  Actuator::request(DOOR_CLOSED, SRC_BEACON, sim.now(), false);
  sim.runUntilSettled(30000);
  check(sim.plant.atOpen(), "it reopened");
}
```

Check the plant (where the door *is*) as well as the firmware (what it
*believes*). The bugs this project has had live in the gap between the two.

A failing check prints `FAIL [test_name] message`. That line is what
`tests/KNOWN_ISSUES.md` matches on, so keep messages stable and specific, and
put the numbers in them with `CHECKF`.
