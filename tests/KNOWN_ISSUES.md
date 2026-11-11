# Known issues

The one list of what the tests currently show to be wrong. `tests/run.sh` reads
the table below and sorts every failing check into one of three bins:

| Status | Means | Run |
|---|---|---|
| **NEW** | a failure no row explains | fails |
| **KNOWN** | a failure a row below explains | passes, and lists it |
| **STALE** | a row whose failure has gone away | fails: the issue is fixed, so delete the row |

**Match** is a substring of the `FAIL` line, in the suite named. Sim and e2e
lines start with `[test_name]`, so the test name is the usual match.

**Closing an issue means deleting its row**, in the same change as the fix. The
same rule as `docs/STANDARD_EXCEPTIONS.md`: this is a list of what is untrue
now, and a row marked "fixed" makes it longer without making it more useful. A
fix that leaves its row behind fails the run as STALE, so it cannot be forgotten.

**Adding a row is not a way to make a red run green.** It is for an issue
somebody has looked at and decided to track. Write down what it costs: what
goes wrong, for whom, and how often.

Nothing is open. The first six issues this suite found, DOOR-1 to DOOR-4 and
SRV-1 to SRV-2, were fixed in the commit that deleted their rows. `git log -p
tests/KNOWN_ISSUES.md` has their full write-ups.

| ID | Severity | Suite | Match | Summary |
|---|---|---|---|---|
