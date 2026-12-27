#!/usr/bin/env bash
# The door, simulated: the firmware's real control modules against a model of
# the reference door. No hardware, no Arduino toolchain — a C++17 compiler.
#
#   tests/sim/run.sh                    build and run every suite
#   tests/sim/run.sh actuator policy    only the suites whose names match
#   tests/sim/run.sh --build-only DIR   build into DIR (used by tests/run.sh,
#                                       which also needs the sim_wire tool)
#
# Each suite is its own binary, and each TEST inside it runs in its own forked
# process — see check.h. A suite can also be run directly with a filter:
#   "$OUT/test_actuator" stall
set -euo pipefail
cd "$(dirname "$0")"
REPO="$(cd ../.. && pwd)"
FW="$REPO/petdoor"
CXX="${CXX:-c++}"
# PETDOOR_IGNORE_SECRETS: a quoted include of secrets.h resolves against
# petdoor/ before any -I, so without it the simulator would compile in the
# timings of whoever runs it. See config.h.
FLAGS="-std=c++17 -g -O1 -Wall -Wextra -Wno-unused-parameter -Ishim -DPETDOOR_IGNORE_SECRETS"
# Sanitisers as in tests/host: a state machine indexing fixed arrays (the note
# queue, the calibration message) is exactly where an off-by-one hides.
SAN="${SIM_SAN--fsanitize=address,undefined -fno-omit-frame-pointer}"

BUILD_ONLY=""
if [ "${1:-}" = "--build-only" ]; then BUILD_ONLY="${2:?--build-only needs a directory}"; shift 2; fi
OUT="${BUILD_ONLY:-$(mktemp -d)}"
mkdir -p "$OUT"
[ -z "$BUILD_ONLY" ] && trap 'rm -rf "$OUT"' EXIT

FIRMWARE="door actuator position vibration proximity beacon eventlog maintenance schedule wire_auth"
SIM="board plant stubs sim_door"

objs=()
for m in $FIRMWARE; do
  $CXX $FLAGS $SAN -c "$FW/$m.cpp" -o "$OUT/fw_$m.o"
  objs+=("$OUT/fw_$m.o")
done
for m in $SIM; do
  $CXX $FLAGS $SAN -c "$m.cpp" -o "$OUT/sim_$m.o"
  objs+=("$OUT/sim_$m.o")
done

# The command-line bridge tests/server/test_e2e.py drives: the firmware's real
# signer, reply verifier and CSV formatter, for the server to agree with.
$CXX $FLAGS $SAN -o "$OUT/sim_wire" sim_wire.cpp "${objs[@]}"

status=0
for src in test_*.cpp; do
  name="${src%.cpp}"
  $CXX $FLAGS $SAN -o "$OUT/$name" "$src" "${objs[@]}"
  [ -n "$BUILD_ONLY" ] && continue
  if [ $# -gt 0 ]; then
    hit=0
    for f in "$@"; do case "$name" in *"$f"*) hit=1;; esac; done
    [ $hit -eq 1 ] || continue
  fi
  echo "▸ sim: $name"
  "$OUT/$name" || status=1
done

[ -n "$BUILD_ONLY" ] && exit 0
[ $status -eq 0 ] && echo "✓ sim tests passed" || echo "✗ sim tests failed"
exit $status
