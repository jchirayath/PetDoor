#!/usr/bin/env bash
# Every suite, one run, one issue list. See tests/run_all.py and
# tests/KNOWN_ISSUES.md.
#
#   tests/run.sh                  host, sim and server suites
#   tests/run.sh sim              one suite
#   tests/run.sh --report r.md    also write the issue list as Markdown
#   tests/run.sh --strict         open known issues fail the run as well
set -euo pipefail
exec python3 "$(dirname "$0")/run_all.py" "$@"
