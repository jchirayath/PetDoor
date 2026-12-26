#!/usr/bin/env bash
# Alerting tests for the log server, the commissioning script's parsers, and
# the end-to-end wire test. The first two need no network, database or door;
# the third serves the real server on loopback with a scratch database.
#
# Every part runs even if an earlier one fails, so one broken test cannot hide
# the results of the rest — tests/run.sh gathers all of their FAIL lines.
set -uo pipefail
cd "$(dirname "$0")"
status=0

python3 test_notify.py || status=1

# Alexa and Google Home: linking, the door commands, timers, the routes.
echo
echo "▸ voice assistants"
python3 test_voice.py || status=1

# The commissioning script reads the door's status block with regexes, and the
# one time it is most needed is when the door is misbehaving — which is exactly
# when a parser bug would be mistaken for a hardware fault. Its self-test runs
# against captured blocks and needs nothing attached, so it belongs in CI.
echo
echo "▸ commissioning script: parsers (no hardware)"
python3 ../../tools/commission.py --selftest || status=1

# The public sample dashboard is GENERATED from the real one, and the generator
# is run by a person or not at all. That is how it came to be broken for months
# after the page's CSS and JS were extracted for the CSP: every anchor it
# replaced had moved into the extracted files, so it refused to run and the
# sample page quietly aged — eighteen functions behind the dashboard, no tab
# bar, and a heading naming a page that had since been renamed. Nothing noticed,
# because a stale sample page looks exactly like a current one.
echo
echo "▸ sample dashboard: still in step with the real one"
python3 ../../tools/logserver/make-demo.py --check || status=1

# The wire, end to end: the simulated door uploads to the real server over
# HTTP, the server's signed command reply is checked by the firmware's own
# verifier, and the mail goes through smtplib to a local sink. Builds
# tests/sim's sim_wire unless SIM_WIRE points at one (tests/run.sh does).
echo
echo "▸ end to end: door -> server -> door, and the email"
python3 test_e2e.py || status=1

exit $status
