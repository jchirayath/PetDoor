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
somebody has looked at and decided to track. Write down what it costs, as the
rows below do.

| ID | Severity | Suite | Match | Summary |
|---|---|---|---|---|
| DOOR-1 | high | sim | `[after_the_retry_budget_the_door_stays_open]` | The close-retry cap never holds: the fail-open reversal after the final stall is a forced request, and `Actuator::request()` treats any forced request as "a person is asking", clearing `g_gaveUp`, the attempt count, the retry delay and the cooldown. The beacon's next close then goes straight through, reversing the reopen mid-travel. Measured: 8 drives onto an obstruction in 30 min against `CLOSE_RETRY_LIMIT` 3. Breaks invariant 14. |
| DOOR-2 | medium | sim | `[a_vendor_auto_close_does_not_shut_her_out]` | With a vendor auto-close mode left enabled (F2, observed on this controller), the controller's own close reads as an uncommanded travel, which invariant 24 treats as a person taking control. The door goes MANUAL and stays shut with the animal at it until `door auto`. Safe only while COOP-CONVERSION's "disable vendor modes" step has been done; nothing detects that it has not. |
| DOOR-3 | low | sim | `[the_calibrate_start_message_is_not_truncated]` | `startCalibration()` formats its 200+ byte start message into a 160-byte buffer (the compiler's `-Wformat-truncation` warning in actuator.cpp). The console and the remote ack lose the sentence's end: the instruction not to touch the door and the reason the run would abort. |
| DOOR-4 | low | sim | `[a_close_just_after_the_millis_wrap_is_not_mistaken_for_boot]` | `DoorController::check()` uses `nowMs < BOOT_GRACE_MS`, which is true again for 30 s after every 49.7-day `millis()` wrap. Closes, forced ones too, are refused as "boot grace" in that window. Fails open, so the cost is a 30 s late close and a misleading REFUSED row. Would need an "ms since boot" that does not wrap. |
| SRV-1 | medium | server | `[two_events_of_one_kind_in_one_second_both_survive]` | The events table's key is `(device, boot, uptime, type)`, without `detail`. Two different events of one type in the same second collapse to whichever arrived first: two sensor faults raised on one tick, or MANUAL taken and released within a second. The second is never stored and never mailed. |
| SRV-2 | low | server | `[the_csv_export_keeps_the_src_column]` | `/export.csv` writes six columns while ingest stores seven, so the export drops `src`: the actuation flags (verified, failsafe), the manual-control source and an inferred move's duration. Check whether the Door Log portal can take a seventh column before changing it. |
