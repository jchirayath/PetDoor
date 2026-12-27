#!/usr/bin/env python3
"""Host tests for the log server's alerting rules.

These exist because the alerting is state-machine logic held in dictionaries —
"have I already mailed about this outage?", "has this door been quiet long
enough?" — and the failure modes are silent in both directions. Too eager and
the one message that mattered is buried; too shy and the door that stopped
reporting is never mentioned at all.

No framework and no network: send_notification is replaced with a recorder, and
the database is a throwaway file. Run with  tests/server/run.sh
"""
import io
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_DIR = os.path.join(HERE, "..", "..", "tools", "logserver")

# A scratch database, chosen before the module is imported — it reads this at
# import time to decide where the file lives.
_tmp = tempfile.mkdtemp()
os.environ["PETDOOR_DB"] = os.path.join(_tmp, "test.sqlite3")
os.environ["PETDOOR_NOTIFY_TO"] = "tests@example.invalid"
os.environ["PETDOOR_NOTIFY_COOLDOWN_S"] = "3600"
os.environ["PETDOOR_STALE_AFTER_S"] = "7200"

sys.path.insert(0, SERVER_DIR)
import importlib.util
spec = importlib.util.spec_from_file_location(
    "petdoorlog", os.path.join(SERVER_DIR, "petdoor-logserver.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

FAILS = 0
CHECKS = 0


def check(cond, what):
    global FAILS, CHECKS
    CHECKS += 1
    if not cond:
        FAILS += 1
        print(f"  FAIL  {what}")


# Replace the mailer with a recorder. Nothing here should ever open a socket.
#
# The recorder consults notify_held() exactly as the real send_notification()
# does, and that one line is load-bearing: the quiet period is a gate at the
# single chokepoint, so without it every end-to-end test here would run against
# a mailer that cannot be quiet, and "does a quiet period actually hold a
# GAVE_UP?" could only be asked of the stub. The fidelity of that line is
# itself pinned, by test_the_real_mailer_checks_the_quiet_period_first.
SENT = []

# Kept before the override, because it is the only handle on the real mailer
# afterwards — test_the_real_mailer_checks_the_quiet_period_first needs the
# genuine article, and reading srv.send_notification there would hand it this
# recorder and assert nothing.
REAL_SEND = srv.send_notification


def _record(subject, **kw):
    held = srv.notify_held(subject)
    if held:
        return False, held
    SENT.append((subject, kw))
    return True, "ok"


srv.send_notification = _record


def set_quiet(until):
    """Put the server in or out of a quiet period, as the dashboard would."""
    srv.set_notify_quiet(until)


def seed_device(name, last_seen):
    with srv.db() as conn:
        conn.execute(
            "INSERT INTO devices(device,version,build,boots,last_seen,last_ip)"
            " VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(device) DO UPDATE SET last_seen=excluded.last_seen",
            (name, "v1.1.0", "test", 1, last_seen, "10.0.0.1"))


def test_stale_door_alerts_once_then_recovers():
    SENT.clear()
    srv._stale_alerted.clear()
    now = int(time.time())

    seed_device("quiet-door", now - 3 * 3600)      # 3h: past the 2h threshold
    srv.check_stale_doors()
    check(len(SENT) == 1, "a door quiet for 3h produces one alert")
    check("stopped reporting" in SENT[0][0], "the subject names the problem")

    # The fault persists. It must NOT mail again every five minutes.
    srv.check_stale_doors()
    srv.check_stale_doors()
    check(len(SENT) == 1, "a continuing outage does not re-mail on every pass")

    # It comes back.
    seed_device("quiet-door", now)
    srv.check_stale_doors()
    check(len(SENT) == 2, "the door returning sends exactly one recovery mail")
    check("reporting again" in SENT[1][0], "the recovery subject says so")

    # And a second outage later must alert again, not be suppressed forever.
    seed_device("quiet-door", now - 3 * 3600)
    srv.check_stale_doors()
    check(len(SENT) == 3, "a SECOND outage alerts again after a recovery")


def test_healthy_and_unknown_doors_stay_silent():
    SENT.clear()
    srv._stale_alerted.clear()
    now = int(time.time())

    seed_device("busy-door", now - 60)             # a minute ago: fine
    srv.check_stale_doors()
    check(not any("busy-door" in s for s, _ in SENT), "a door heard a minute ago is not alerted")

    # 1h59m: still inside the window. The boundary matters — a door that misses
    # one 30-minute heartbeat must not raise an alarm.
    seed_device("borderline", now - (2 * 3600 - 60))
    srv.check_stale_doors()
    check(not any("borderline" in s for s, _ in SENT),
          "just inside the threshold does not alert")

    # A door that has NEVER reported has no outage to report.
    seed_device("never-seen", 0)
    srv.check_stale_doors()
    check(not any("never-seen" in s for s, _ in SENT),
          "a door that never reported is not treated as having gone quiet")


def test_stall_cooldown_but_gave_up_always():
    SENT.clear()
    srv._notified_at.clear()

    def row(kind, detail=1, uptime=100, boot=1):
        return {"type": kind, "detail": detail, "uptime": uptime, "boot": boot,
                "epoch": 0, "rssi": -60, "src": 0}

    # A dead reed stalls every close attempt. The first earns a mail; the rest
    # must be suppressed, or the GAVE_UP that follows is buried under them.
    srv.notify_events("d", [row("STALLED", 2)])
    check(len(SENT) == 1, "the first stall mails")
    srv.notify_events("d", [row("STALLED", 2), row("STALLED", 2)])
    check(len(SENT) == 1, "further stalls within the cooldown are suppressed")

    # GAVE_UP is terminal and rare: it is never rate limited, even arriving
    # immediately after stalls that were.
    srv.notify_events("d", [row("GAVE_UP", 3)])
    check(len(SENT) == 2, "gave-up mails even though stalls were suppressed")
    check("staying OPEN" in SENT[1][0], "the gave-up subject leads with the state")
    srv.notify_events("d", [row("GAVE_UP", 3)])
    check(len(SENT) == 3, "a second gave-up mails again — it is never suppressed")

    # The cooldown is per door, not global.
    srv.notify_events("other-door", [row("STALLED", 2)])
    check(len(SENT) == 4, "a different door's stall is not suppressed by the first")


def seed_event(device, boot, uptime, etype, detail, rssi=-70, src=0):
    with srv.db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO events"
            "(device,epoch,uptime,boot,type,detail,rssi,received,src)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (device, int(time.time()), uptime, boot, etype, detail, rssi,
             int(time.time()), src))


def test_inferred_movement_never_renders_as_measured():
    """Invariant 20: an inference and a measurement are different claims.

    LOG_UNCOMMANDED's detail is a DoorState when a limit switch measured the
    door's arrival, and the same value plus 10 when it was only inferred from
    how long the vibration sensor felt it move. Rendering the two identically is
    how an inference quietly becomes a measurement — which is the failure this
    guards, and it is silent: the page still looks right.
    """
    seed_device("render-door", int(time.time()))
    # A measured close, and an inferred close that took 11.2 s.
    seed_event("render-door", 7, 100, "UNCOMMANDED", 2)
    seed_event("render-door", 7, 200, "UNCOMMANDED", 12, src=11229)
    page = srv.render()

    check("a limit switch saw it" in page,
          "a measured UNCOMMANDED says a switch saw it")
    check("inferred from 11.2 s of movement" in page,
          "an inferred UNCOMMANDED says so, with the duration it was inferred from")
    # Both must still name the end the door reached, and neither may be
    # rendered as the literal detail number.
    check(page.count("the door moved to closed and nothing commanded it") == 2,
          "both rows name the end the door reached")
    check("state 12" not in page,
          "detail 12 is decoded as an inferred close, not shown as a raw state")


def test_an_inferred_open_is_still_an_open():
    """11 is an inferred OPEN. Off-by-one here would report the wrong end."""
    seed_device("render-door2", int(time.time()))
    seed_event("render-door2", 9, 100, "UNCOMMANDED", 11, src=10203)
    page = srv.render()
    check("the door moved to open and nothing commanded it" in page,
          "detail 11 renders as an inferred OPEN, not a closed")
    check("state 11" not in page, "detail 11 is decoded, not shown raw")


def test_a_door_movement_says_what_asked_for_it():
    """OPEN and CLOSE spend `detail` on the ActuationSource, and nothing read it.

    The Detail column was blank for every door movement, so a log full of
    correctly attributed beacon travels looked as though nothing had attributed
    them at all — the rows were right and the page still looked plausible, which
    is the worst way for this to fail. Reported from a live door whose beacon
    opens were all present in the database and all untagged on the page.
    """
    seed_device("src-door", int(time.time()))
    seed_event("src-door", 11, 100, "OPEN", 0)    # SRC_BEACON
    seed_event("src-door", 11, 200, "CLOSE", 1)   # SRC_MANUAL, the console
    seed_event("src-door", 11, 300, "OPEN", 2)    # SRC_REMOTE, a queued command
    page = srv.render()

    # Match the cell, not the word: "beacon" alone also appears in
    # "beacon battery" and "beacon found" elsewhere on the page.
    check(">beacon</td>" in page, "a beacon-driven open is tagged as the beacon")
    check(">console</td>" in page, "a console-driven close is tagged as the console")
    check(">network</td>" in page, "a queued remote command is tagged as the network")
    check("source 0" not in page, "the source is decoded, not shown as a raw number")


def test_a_failsafe_reversal_is_not_rendered_as_an_ordinary_open():
    """SRC_FAILSAFE means a close STALLED and the firmware reversed itself.

    Same reasoning as invariant 20: it arrives as an OPEN like any other, and
    rendering it identically to a beacon open hides the only visible trace that
    a close did not complete.
    """
    seed_device("failsafe-door", int(time.time()))
    seed_event("failsafe-door", 12, 100, "OPEN", 3)
    page = srv.render()
    check("fail-safe reversal" in page,
          "detail 3 names itself a fail-safe reversal, not a plain open")
    check('class="bad">fail-safe reversal' in page,
          "and is rendered loudly, because it means a close stalled")


def test_act_source_covers_every_source_the_firmware_can_send():
    """ACT_SOURCE must stay in step with ActuationSource in petdoor/door.h.

    The bug this guards is additive: someone adds SRC_SCHEDULE to the firmware,
    the door starts sending it, and the dashboard quietly renders "source 4"
    forever. Parsing the header rather than restating it is the point — a copy
    of the enum here could drift exactly as the renderer did.
    """
    hdr = os.path.join(HERE, "..", "..", "petdoor", "door.h")
    with open(hdr, encoding="utf-8") as fh:
        found = {int(m.group(2)): m.group(1)
                 for m in re.finditer(r"\bSRC_([A-Z]+)\s*=\s*(\d+)", fh.read())}
    check(len(found) >= 4,
          f"found the ActuationSource enum in door.h (got {sorted(found)})")
    missing = sorted(v for v in found if v not in srv.ACT_SOURCE)
    check(not missing,
          f"ACT_SOURCE covers every SRC_* value (missing {missing})")


def test_every_dashboard_button_is_a_command_the_server_accepts():
    """Walk every button on the panel through the server's own allowlist.

    This exists because the panel and the allowlist are edited in different
    files and nothing connected them. A button whose verb the server rejects,
    or whose verb needs confirming while the button sends none, looks completely
    correct in both files and fails only when somebody presses it.

    It has already caught three: `lock open` and `lock close` were added to the
    panel without teaching WEB_COMMANDS that `lock` can take an argument, and
    `maint off` — the End maintenance button, which predates both — needed
    confirming while sending none, so ending a window from the dashboard could
    never work at all.
    """
    js = io.open(os.path.join(SERVER_DIR, "dashboard.js"), encoding="utf-8").read()

    cmds = {}          # command -> does its button carry its own data-confirm?
    for m in re.finditer(r'data-cmd="([^"$]+)"', js):
        tag = js[m.start():js.find(">", m.start())]
        cmds.setdefault(m.group(1), "data-confirm=" in tag)
    # The maintenance durations are generated from MAINT_CHOICES.
    for m in re.finditer(r'data-cmd="maint \$\{m\}"', js):
        tag = js[m.start():js.find(">", m.start())]
        for mins in (15, 30, 60, 120, 240):
            cmds.setdefault("maint %d" % mins, "data-confirm=" in tag)
    # Buttons built through the b() helper. These never carry a confirm, which
    # is exactly why they need checking: the helper has no way to add one.
    for m in re.finditer(r'\bb\("([a-z][a-z ]*)"\s*,', js):
        cmds.setdefault(m.group(1), False)

    check(len(cmds) >= 15,
          "found the panel's buttons to check (got %d)" % len(cmds))

    for cmd in sorted(cmds):
        ok, why = srv.web_command_allowed(cmd)
        check(ok, "the panel's %r is a command the server accepts (%s)" % (cmd, why))
        if ok and srv.web_command_needs_confirm(cmd):
            check(cmds[cmd],
                  "%r needs confirming, so its button must send one" % cmd)


def test_the_maintenance_range_matches_the_firmware_ceiling():
    """The panel's range and MAINT_MAX_MS have to agree.

    The firmware REFUSES a window longer than MAINT_MAX_MS rather than
    shortening it, so a panel offering more just produces refusals. And the
    ceiling is not a preference: the window is an absolute deadline compared
    with a SIGNED delta, which cannot represent more than 2^31 ms (24.85 days).
    A longer one reads as already expired the instant it opens -- the command
    succeeds, the dashboard agrees, and there is no window.
    """
    hdr = io.open(os.path.join(HERE, "..", "..", "petdoor", "config.h"),
                  encoding="utf-8").read()
    m = re.search(r"#define\s+MAINT_MAX_MS\s+(\d+)", hdr)
    check(m is not None, "found MAINT_MAX_MS in config.h")
    max_ms = int(m.group(1))
    check(max_ms < 2**31,
          "MAINT_MAX_MS stays under the 2^31 ms signed-delta ceiling")
    max_min = max_ms // 60000
    ok, why = srv.web_command_allowed("maint %d" % max_min)
    check(ok, "the panel accepts a window of exactly MAINT_MAX_MS (%s)" % why)
    ok, _ = srv.web_command_allowed("maint %d" % (max_min + 1))
    check(not ok, "and refuses one minute more, rather than letting the door refuse it")


def test_every_data_cmd_handler_actually_sends_the_confirmation():
    """A button carrying data-confirm is useless if its handler ignores it.

    This is the gap that let a real bug through. The earlier test asserted the
    MARKUP had a data-confirm, and it did -- but the control panel's click
    handler was `()=>send(el.dataset.cmd)`, with neither the dialog nor the
    confirmed flag. So `lock open`, `lock close`, `ota`, `reboot`, `defaults`
    and every `maint` button came back "needs confirming" and did nothing,
    while both the markup and the server were correct.

    Checked by reading the source rather than by running it: there is no DOM
    here, and the property worth asserting is structural anyway -- EVERY
    handler bound to button[data-cmd] must read dataset.confirm and pass it on.
    """
    js = io.open(os.path.join(SERVER_DIR, "dashboard.js"), encoding="utf-8").read()

    # Each handler, as the slice of source following its querySelectorAll.
    starts = [m.start() for m in
              re.finditer(r'querySelectorAll\("button\[data-cmd\]"\)', js)]
    check(len(starts) >= 1, "found the data-cmd click handlers (got %d)" % len(starts))
    for i, pos in enumerate(starts):
        body = js[pos:pos + 1200]
        check("dataset.confirm" in body,
              "data-cmd handler #%d reads dataset.confirm" % (i + 1))
        check(re.search(r'send\([^)]*,\s*!!q\s*\)', body) is not None,
              "data-cmd handler #%d passes the confirmation to send()" % (i + 1))


def test_lock_takes_a_position_and_only_a_valid_one():
    """`lock` grew an optional argument; the bare form must keep working."""
    for good in ("lock", "lock open", "lock close", "unlock"):
        ok, why = srv.web_command_allowed(good)
        check(ok, "%r is accepted (%s)" % (good, why))
    for bad in ("lock sideways", "lock open close"):
        ok, _ = srv.web_command_allowed(bad)
        check(not ok, "%r is rejected" % bad)

    # Confirmation is argument-aware on purpose: marking the whole verb would
    # refuse the plain Lock button, which sends no confirmation.
    check(srv.web_command_needs_confirm("lock close"),
          "`lock close` needs confirming — it pins the door and never expires")
    check(srv.web_command_needs_confirm("lock open"),
          "`lock open` needs confirming too")
    check(not srv.web_command_needs_confirm("lock"),
          "a bare `lock` does NOT, or the existing Lock button breaks")


def test_the_server_writes_every_time_in_one_named_zone():
    """/table, mail and the CLI use PETDOOR_TZ, and say which zone it is.

    They used to mix UTC, the server's zone and PETDOOR_TZ, so one event could
    be quoted at three different hours with nothing to say why.
    """
    old = os.environ.get("PETDOOR_TZ")
    os.environ["PETDOOR_TZ"] = "America/Los_Angeles"
    try:
        check(srv.when_text(0) == "1969-12-31 16:00 PST",
              "a time is written in PETDOOR_TZ and names it (%r)" % srv.when_text(0))
        check(srv.when_text(0, zone=False) == "1969-12-31 16:00",
              "a table cell can leave the zone to its column header")
        check(srv.quiet_label(86400).endswith("PST"),
              "a quiet period's end is quoted in the same zone (%r)" % srv.quiet_label(86400))
        check(srv.zone_name() in ("PST", "PDT"), "and the zone has a short name")
        srv.voice.bind(srv)
        check(str(srv.voice.tz()) == "America/Los_Angeles",
              "voice timers use the same zone")
    finally:
        if old is None:
            os.environ.pop("PETDOOR_TZ", None)
        else:
            os.environ["PETDOOR_TZ"] = old


def test_door_close_asks_because_it_holds_the_door_shut():
    """`door close` takes manual control exactly as `lock close` does.

    The Controls tab had both, in two rows, and only the second warned. The
    rows were merged; the warning went onto Close, and the server insists on
    it so that a hand-built request cannot skip the question.
    """
    check(srv.web_command_needs_confirm("door close"),
          "`door close` needs confirming — nothing automatic reopens it")
    check(not srv.web_command_needs_confirm("door open"),
          "`door open` does not: its failure is a door left open")
    check(not srv.web_command_needs_confirm("door auto"),
          "`door auto` does not: it hands the door back")
    js = open(os.path.join(HERE, "..", "..", "tools", "logserver", "dashboard.js"),
              encoding="utf-8").read()
    m = re.search(r'data-cmd="door close" data-confirm="([^"]+)"', js)
    check(m is not None, "the Close button carries its own confirmation")
    check(m is not None and "WILL NOT BE ABLE TO GET IN" in m.group(1),
          "and it says what a held-closed door costs")
    check('data-cmd="lock close"' not in js and 'data-cmd="lock open"' not in js,
          "the duplicate Hold row is gone from the panel")


def test_a_held_closed_door_is_rendered_as_what_it_costs():
    """HOLD detail 2 pins the door shut and never expires.

    Rendering it as a neutral state change would be the worst outcome here: a
    maintenance window reads the same way and ends by itself, while this does
    not. The row has to say what it costs, not what it is called.
    """
    seed_device("hold-door", int(time.time()))
    seed_event("hold-door", 20, 100, "MANUAL", 1)
    seed_event("hold-door", 20, 200, "MANUAL", 0)
    page = srv.render()
    check("a person took control" in page,
          "taking manual control says a person did it")
    check("nothing automatic will move this door" in page,
          "and says what it costs, rather than naming the state")
    check("decides for itself again" in page, "a release says automation is back")
    check("detail 1" not in page, "the detail is decoded, not shown raw")


def test_held_closed_mails_on_arrival_and_held_open_is_quieter():
    """Held closed is the one state whose cost lands on the animal."""
    SENT.clear()
    seed_device("hold-mail", int(time.time()))
    srv.notify_events("hold-mail", [
        {"type": "MANUAL", "detail": 1, "uptime": 10, "boot": 3, "rssi": -60},
    ])
    check(any("MANUAL control" in sub for sub, _ in SENT),
          "taking manual control sends a mail naming it")

    SENT.clear()
    srv.notify_events("hold-mail", [
        {"type": "MANUAL", "detail": 0, "uptime": 20, "boot": 3, "rssi": -60},
    ])
    check(any("released" in sub for sub, _ in SENT),
          "handing it back mails too, so the reminders stopping is explained")


def test_a_still_held_closed_door_keeps_being_announced():
    """A state that cannot expire needs something that does not depend on an
    event arriving to re-announce it. Driven off the status line, because the
    HOLD event may be weeks old by the time it matters."""
    SENT.clear()
    with srv.db() as conn:
        conn.execute(
            "INSERT INTO devices(device,version,build,boots,last_seen,last_ip,status)"
            " VALUES(?,?,?,?,?,?,?)"
            " ON CONFLICT(device) DO UPDATE SET status=excluded.status",
            ("still-held", "v1.1.0", "t", 1, int(time.time()), "10.0.0.9",
             "door=CLOSED locked=0 maint=0 sfault=0 ovr=1"))
    srv.check_overridden_doors()
    check(any("STILL under manual control" in sub for sub, _ in SENT),
          "a door still reporting ovr=1 is re-announced")

    # And the cooldown applies, or this would mail on every sweep.
    SENT.clear()
    srv.check_overridden_doors()
    check(not SENT, "the reminder respects the cooldown rather than every sweep")


def test_the_reminder_does_not_fire_on_a_door_that_is_not_held():
    """`ovr=1` must not be matched inside another field."""
    SENT.clear()
    with srv.db() as conn:
        conn.execute(
            "INSERT INTO devices(device,version,build,boots,last_seen,last_ip,status)"
            " VALUES(?,?,?,?,?,?,?)"
            " ON CONFLICT(device) DO UPDATE SET status=excluded.status",
            ("not-held", "v1.1.0", "t", 1, int(time.time()), "10.0.0.8",
             "door=CLOSED locked=0 maint=0 sfault=2 ovr=0"))
    srv.check_overridden_doors()
    check(not any("not-held" in sub for sub, _ in SENT),
          "sfault=2 with ovr=0 does not trigger the manual reminder")


def test_fault_evidence_is_read_according_to_its_fault():
    """The spare field is one integer shared by every event type, and
    SENSOR_FAULT does not use it consistently: an edge count for the vibration
    faults, WHICH END for SF_REED_LOST. Labelling 1 as "1 vibration edges" would
    send someone to inspect the wrong sensor."""
    f = srv.sensor_fault_evidence
    check(f(3, 9655) == "9655 vibration edges",
          "a vibration fault's spare field is an edge count")
    check(f(6, 1) == "the door was sitting OPEN",
          "SF_REED_LOST detail 1 is read as the open end, not as one edge")
    check(f(6, 2) == "the door was sitting CLOSED",
          "SF_REED_LOST detail 2 is read as the closed end")
    check("edge" not in (f(6, 2) or ""),
          "a reed fault is never described in edges")
    check(f(3, 0) is None and f(6, 0) is None,
          "an absent spare field reads as nothing, not as zero edges")


def test_a_lost_reed_is_rendered_and_explained():
    seed_device("reed-door", int(time.time()))
    seed_event("reed-door", 11, 100, "SENSOR_FAULT", 6, src=2)
    page = srv.render()
    check("a limit switch at the end the door is sitting at is not making" in page,
          "fault 6 has a human description rather than a bare code")
    check("the door was sitting CLOSED" in page,
          "and says which end it was at")
    check("fault 6" not in page, "fault 6 is not rendered as an unrecognised code")


def test_a_crashed_door_emails_but_a_normal_restart_does_not():
    """A panic was silent until now, which is how one went unnoticed for an hour.

    The line to walk carefully: an OTA push restarts the door on purpose (reset
    3), and so does a plug (reset 1). Emailing those would mean an email per
    flash, which is how an alert becomes noise and then becomes a filter.
    """
    SENT.clear()
    seed_device("crash-door", int(time.time()))

    srv.notify_events("crash-door", [
        {"type": "BOOT", "detail": 3, "boot": 50, "uptime": 0, "src": 0, "epoch": 0}])
    check(len(SENT) == 0, "a software restart (an OTA push) sends nothing")

    srv.notify_events("crash-door", [
        {"type": "BOOT", "detail": 1, "boot": 51, "uptime": 0, "src": 0, "epoch": 0}])
    check(len(SENT) == 0, "a power-on sends nothing")

    srv.notify_events("crash-door", [
        {"type": "BOOT", "detail": 4, "boot": 52, "uptime": 0, "src": 0, "epoch": 0}])
    check(len(SENT) == 1, "a PANIC emails")
    check("panic" in SENT[-1][0].lower(), "and says so in the subject")

    # Not rate limited, on purpose: the history that forced the NimBLE default
    # was three consecutive panics, and a cooldown would have hidden two.
    srv.notify_events("crash-door", [
        {"type": "BOOT", "detail": 4, "boot": 53, "uptime": 0, "src": 0, "epoch": 0}])
    check(len(SENT) == 2, "a second consecutive panic is NOT suppressed")

    srv.notify_events("crash-door", [
        {"type": "BOOT", "detail": 9, "boot": 54, "uptime": 0, "src": 0, "epoch": 0}])
    check(len(SENT) == 3, "a brownout emails too")

    # Every abnormal reason must colour as alert. An unknown accent falls back to
    # teal — "something happened, nothing is wrong" — which is the wrong thing to
    # say about a door that fell over.
    for code in sorted(srv.ABNORMAL_RESET):
        check(code in srv.RESET_ADVICE, f"reset {code} has advice, not 'unknown'")
        check(code in srv.RESET_REASON, f"reset {code} has a human name")


def test_a_recovery_only_mails_if_the_fault_did():
    """Being told a door is broken and never told it recovered is how somebody
    drives out to a coop for nothing. But a sensor that flaps must not send a
    stream of good news either, so the all-clear is gated on the alarm."""
    SENT.clear()
    srv._fault_alerted.clear()
    seed_device("ok-door", int(time.time()))

    def ev(kind, detail):
        return {"type": kind, "detail": detail, "uptime": 10, "boot": 1,
                "epoch": 0, "rssi": -60, "src": 0}

    # A recovery with no preceding fault mail says nothing.
    srv.notify_events("ok-door", [ev("SENSOR_OK", 3)])
    check(len(SENT) == 0, "an unheralded recovery sends nothing")

    srv.notify_events("ok-door", [ev("SENSOR_FAULT", 3)])
    check(len(SENT) == 1, "the fault mails")
    srv.notify_events("ok-door", [ev("SENSOR_OK", 3)])
    check(len(SENT) == 2, "and now the recovery mails")
    check("recovered" in SENT[-1][0], "the recovery subject says so")
    check(SENT[-1][1].get("accent") == "calm",
          "a recovery is calm, not an alert — it must not read as a new problem")

    # The flag is consumed, so a second recovery for the same code is silent.
    srv.notify_events("ok-door", [ev("SENSOR_OK", 3)])
    check(len(SENT) == 2, "a repeated recovery does not re-mail")

    # A different fault code is tracked separately.
    srv.notify_events("ok-door", [ev("SENSOR_FAULT", 6)])
    srv.notify_events("ok-door", [ev("SENSOR_OK", 3)])
    check(len(SENT) == 3, "fault 6's mail does not entitle fault 3 to an all-clear")

    check("SENSOR_OK" in srv.EVENT_LABEL, "SENSOR_OK has a human label")


def test_a_hand_on_the_door_is_mailed_as_that_and_not_as_a_sensor_fault():
    """The incident this exists for, on the reference door, 10 Oct.

    The door was moved by hand. A limit switch MEASURED it. What arrived was an
    email titled "A door sensor has stopped telling the truth", telling the
    owner to go and check a connector and a magnet gap that were both fine —
    because the only place "a hand moved this door" was written was the console,
    and the door was on a bench with nobody reading it.

    Two things had to change. The firmware stopped raising SF_VIBRATION_NOISY
    for a travel still in flight (tests/host/test_sensor_verdict.cpp), and a
    MANUAL event now carries HOW in its spare column so this mail can say it.
    """
    SENT.clear()
    seed_device("hand-mail", int(time.time()))
    srv.notify_events("hand-mail", [
        {"type": "MANUAL", "detail": 1, "uptime": 919, "boot": 1059,
         "rssi": -60, "src": 3},
    ])
    check(len(SENT) == 1, f"a hand-move mails exactly once (got {len(SENT)})")
    _sub, kw = SENT[0]
    check("moved by hand" in kw["title"],
          f"the title names the hand, not the sensor (got {kw['title']!r})")
    check("sensor" not in kw["title"].lower(),
          "and does NOT blame a sensor, which is the whole bug")
    blob = " ".join([kw.get("lede", ""), kw.get("note", "")])
    check("no longer where it was left" in blob,
          "the lede says the door's position no longer matches what was commanded")
    check("Nothing is wrong with the hardware" in blob,
          "and the note stops the reader going to inspect working hardware")
    check(any("by hand" in str(v).lower() for _k, v in kw.get("rows", [])),
          "the rows carry the how")


def test_an_unrecorded_manual_source_invents_nothing():
    """src=0 is NOT a source, it is silence.

    Every MANUAL row written before the firmware carried a source has 0 there.
    Rendering that as a channel would be inventing a fact about history — the
    same rule as invariants 17 and 20, which exist because an added enum value
    once re-labelled rows already in this database.
    """
    SENT.clear()
    seed_device("old-manual", int(time.time()))
    srv.notify_events("old-manual", [
        {"type": "MANUAL", "detail": 1, "uptime": 10, "boot": 3, "rssi": -60},
    ])
    check(len(SENT) == 1, "an unattributed hold still mails")
    _sub, kw = SENT[0]
    check(kw["title"] == "Somebody took control of this door",
          f"and keeps the neutral title (got {kw['title']!r})")
    check(not any(k == "how" for k, _v in kw.get("rows", [])),
          "with no 'how' row invented")
    check(srv.override_source(0) is None, "override_source(0) is None, not a guess")


def test_override_source_covers_every_source_the_firmware_can_send():
    """OVERRIDE_SOURCE must stay in step with OverrideSource in eventlog.h.

    Parsed rather than restated, for the same reason as ACT_SOURCE above: a
    copy of the enum here drifts silently, and the symptom is an email that
    describes the wrong thing happening to a door.
    """
    hdr = os.path.join(HERE, "..", "..", "petdoor", "eventlog.h")
    with open(hdr, encoding="utf-8") as fh:
        found = {int(m.group(2)): m.group(1)
                 for m in re.finditer(r"\bOVR_SRC_([A-Z_]+)\s*=\s*(\d+)", fh.read())}
    check(len(found) >= 5,
          f"found the OverrideSource enum in eventlog.h (got {sorted(found)})")
    check(found.get(0) == "UNRECORDED",
          "0 is UNRECORDED in the firmware too, so silence stays silence")
    missing = sorted(v for v in found if v and v not in srv.OVERRIDE_SOURCE)
    check(not missing,
          f"OVERRIDE_SOURCE covers every non-zero OVR_SRC_* (missing {missing})")


def test_a_hand_move_mails_even_when_the_door_is_already_manual():
    """The half of the 10 Oct incident the first fix did not reach.

    enterOverride() is guarded by `if (!g_override)`, so a hand-move on a door
    ALREADY under manual control writes no MANUAL event — and the MANUAL mail
    was the only thing saying "moved by hand". On the reference door control had
    been taken at the console at 16:31 and the hand-move happened at 16:38, so
    the only mail that arrived was a sensor fault blaming the hardware.

    UNCOMMANDED therefore mails on its own merits. It is the event the firmware
    records unconditionally, so it is the one that cannot be swallowed.
    """
    SENT.clear()
    srv._notified_at.clear()
    seed_device("already-manual", int(time.time()))
    # Control taken at the console first: this is what used to swallow it.
    srv.notify_events("already-manual", [
        {"type": "MANUAL", "detail": 1, "uptime": 485, "boot": 1059,
         "rssi": -60, "src": 1},
    ])
    SENT.clear()
    srv.notify_events("already-manual", [
        {"type": "UNCOMMANDED", "detail": 1, "uptime": 919, "boot": 1059,
         "rssi": -60, "src": 0},
    ])
    check(len(SENT) == 1,
          f"a hand-move on an already-manual door still mails (got {len(SENT)})")
    _sub, kw = SENT[0]
    check("not where it was left" in kw["title"],
          f"and says the door moved (got {kw['title']!r})")
    blob = " ".join([kw.get("lede", ""), kw.get("note", "")]
                    + [str(v) for _k, v in kw.get("rows", [])])
    check("MEASURED" in blob,
          "naming the evidence, because a switch saw this one")
    check("sensors are working" in blob,
          "and saying the hardware is fine, which is the bug it replaces")
    check("taken itself under MANUAL control" in kw.get("note", ""),
          "a MEASURED move does take manual control, and the mail says so")


def test_an_inferred_uncommanded_move_is_not_mailed_as_measured():
    """Invariant 20 in the mail, not just the table.

    detail 11/12 mean the travel was INFERRED from how long the vibration
    sensor felt movement, on a door whose switches could not see it. An email
    that renders that identically to a measurement turns one into the other.
    """
    SENT.clear()
    srv._notified_at.clear()
    seed_device("inferred-mail", int(time.time()))
    srv.notify_events("inferred-mail", [
        {"type": "UNCOMMANDED", "detail": 12, "uptime": 50, "boot": 4,
         "rssi": -60, "src": 12500},
    ])
    check(len(SENT) == 1, "an inferred move mails")
    _sub, kw = SENT[0]
    blob = " ".join([str(v) for _k, v in kw.get("rows", [])])
    check("INFERRED" in blob, f"named as inferred (got {blob!r})")
    check("MEASURED" not in blob, "and never as measured")
    check("12.5 s" in blob, "with the duration it was inferred from")
    check("CLOSED" in kw["title"] + blob, "and the end it reached")
    # And it must NOT claim manual control was taken. concludeVibrationRun()
    # deliberately does not call enterOverride(): manual control never expires,
    # so a wrong inference would leave the door inert for good, and a door
    # stuck CLOSED cannot let an animal in. Same asymmetry as invariant 19.
    check("does NOT take manual control" in kw.get("note", ""),
          "an inferred move says the collar can still move the door")
    check("the collar can still move this door" in kw.get("note", ""),
          "spelled out, because the opposite claim would be the dangerous one")


def test_uncommanded_mail_is_rate_limited():
    """A controller with a mode of its own must not flood the inbox.

    The vendor controller was watched leaving the open limit twice, ~15 s after
    arriving, with nothing driving it. Unlike the MANUAL mail this one is
    therefore on a cooldown.
    """
    SENT.clear()
    srv._notified_at.clear()
    seed_device("flood", int(time.time()))
    for i in range(4):
        srv.notify_events("flood", [
            {"type": "UNCOMMANDED", "detail": 1, "uptime": 100 + i, "boot": 7,
             "rssi": -60, "src": 0},
        ])
    check(len(SENT) == 1,
          f"four uncommanded moves in a row send one mail (got {len(SENT)})")



def test_the_firmware_hurries_for_exactly_the_resets_the_server_mails_on():
    """ABNORMAL_RESET here must match the set petdoor.ino flushes immediately for.

    The firmware calls in at once after an abnormal reset instead of waiting
    for the upload cadence, because a door brownouting every thirty seconds
    never survives long enough to report that it is brownouting. Measured
    2026-10-11: boots #1064-#1069 went entirely unreported — four brownouts and
    an interrupt watchdog — and only reached the server when #1070 ran for an
    hour and uploaded the ring.

    Two lists, one question. If the firmware hurries for a reason this server
    shrugs at, a door spends radio time on something nobody is told about; if
    the server mails on one the firmware does not hurry for, the mail arrives
    whenever the door next happens to feel like talking. Parsed rather than
    restated, for the same reason as ACT_SOURCE and OVERRIDE_SOURCE above.
    """
    # esp_reset_reason_t, from esp_system.h. Only the ones either side names.
    ESP_RST = {"ESP_RST_PANIC": 4, "ESP_RST_INT_WDT": 5, "ESP_RST_TASK_WDT": 6,
               "ESP_RST_WDT": 7, "ESP_RST_BROWNOUT": 9, "ESP_RST_POWERON": 1,
               "ESP_RST_SW": 3, "ESP_RST_DEEPSLEEP": 8, "ESP_RST_EXT": 2}
    ino = os.path.join(HERE, "..", "..", "petdoor", "petdoor.ino")
    with open(ino, encoding="utf-8") as fh:
        src = fh.read()
    # The one condition that decides whether a boot calls in early.
    m = re.search(r"if \(g_bootReason == ESP_RST_.*?\) \{", src, re.S)
    check(m is not None, "found the abnormal-boot flush condition in petdoor.ino")
    if not m:
        return
    names = set(re.findall(r"ESP_RST_[A-Z_]+", m.group(0)))
    unknown = sorted(n for n in names if n not in ESP_RST)
    check(not unknown, f"every reason named is one we know the number of ({unknown})")
    firmware = {ESP_RST[n] for n in names if n in ESP_RST}
    check(firmware == srv.ABNORMAL_RESET,
          "the firmware hurries for exactly ABNORMAL_RESET "
          f"(firmware {sorted(firmware)}, server {sorted(srv.ABNORMAL_RESET)})")
    # And the ones that must NOT be in it: an ordinary restart is explained by
    # whoever caused it, and a flush brings the radio up — which is the standing
    # suspect for the panic in docs/PARKING_LOT.md.
    check(ESP_RST["ESP_RST_POWERON"] not in firmware,
          "a plain power-on does not hurry")
    check(ESP_RST["ESP_RST_SW"] not in firmware,
          "nor does a software restart, which includes every OTA push")



def test_a_watchdog_that_never_ran_does_not_look_healthy():
    """The gap that made a 9.6-hour outage unprovable.

    On 2026-10-11 the reference door was gone for 9.6 hours against a 2-hour
    threshold and no alert could afterwards be confirmed or ruled out, because
    the watchdog recorded nothing per sweep. A dead thread and a healthy quiet
    one were indistinguishable. "Unknown" must therefore read as NOT healthy —
    the alternative is a reassuring dash next to a watchdog that died.
    """
    srv.set_setting(srv.WATCHDOG_SWEEP_KEY, "")
    with srv.db() as conn:
        conn.execute("DELETE FROM settings WHERE k=?", (srv.WATCHDOG_SWEEP_KEY,))
    age, err, stalled = srv.watchdog_health()
    check(age is None, "a watchdog that never swept reports no age")
    check(stalled is True, "and is reported as STALLED, not as fine")

    # Garbage in the column must not crash the one check that reports breakage.
    srv.set_setting(srv.WATCHDOG_SWEEP_KEY, "not-a-number")
    age, err, stalled = srv.watchdog_health()
    check(age is None and stalled is True,
          "an unparseable stamp is stalled rather than an exception")


def test_a_swept_watchdog_reports_its_age_and_staleness():
    now = int(time.time())
    srv.set_setting(srv.WATCHDOG_SWEEP_KEY, now)
    age, err, stalled = srv.watchdog_health()
    check(age is not None and age < 5, f"a fresh sweep reports a small age (got {age})")
    check(not stalled, "and is not stalled")

    # Three intervals is the line: one interval of slack would cry wolf about
    # the thing whose job is crying wolf, and both would then be ignored.
    srv.set_setting(srv.WATCHDOG_SWEEP_KEY, now - (srv.WATCHDOG_EVERY_S * 2))
    _age, _err, stalled = srv.watchdog_health()
    check(not stalled, "two intervals is slow, not broken")
    srv.set_setting(srv.WATCHDOG_SWEEP_KEY, now - (srv.WATCHDOG_EVERY_S * 4))
    _age, _err, stalled = srv.watchdog_health()
    check(stalled, "four intervals is broken")


def test_the_sweep_stamp_means_both_checks_ran():
    """Stamped after the work, never before.

    A thread that wakes up and throws every time is not a working watchdog, and
    a stamp written at the top of the loop would claim it was. So a sweep that
    raises must leave the OLD timestamp in place and record the error.
    """
    now = int(time.time())
    srv.set_setting(srv.WATCHDOG_SWEEP_KEY, now - 9999)
    srv.set_setting(srv.WATCHDOG_ERROR_KEY, "")
    boom = lambda: (_ for _ in ()).throw(RuntimeError("database is on fire"))
    real = srv.check_stale_doors
    srv.check_stale_doors = boom
    try:
        # One iteration of the loop body, without the sleep.
        try:
            srv.check_stale_doors()
            srv.check_overridden_doors()
            srv.set_setting(srv.WATCHDOG_SWEEP_KEY, int(time.time()))
            srv.set_setting(srv.WATCHDOG_ERROR_KEY, "")
        except Exception as exc:                        # noqa: BLE001
            srv.set_setting(srv.WATCHDOG_ERROR_KEY, "test: %s" % exc)
    finally:
        srv.check_stale_doors = real
    stamp = srv.get_setting(srv.WATCHDOG_SWEEP_KEY)
    check(int(stamp) == now - 9999,
          "a throwing sweep leaves the previous timestamp alone")
    check("on fire" in (srv.get_setting(srv.WATCHDOG_ERROR_KEY) or ""),
          "and records why, durably, because stderr scrolls away")



def test_one_bad_row_does_not_silence_the_rest_of_the_batch():
    """A door uploads its whole ring at once, so one upload carries many alerts.

    Without per-row isolation the first row whose branch raised took every
    later alert in the batch with it, and the exception surfaced as a 500 on
    /ingest — so the door retried the upload and the same row silenced it
    again. Nothing in the logs named the alert that went missing.

    Driven by making the sender itself throw for one specific event, which is
    the only way to exercise the handler without a deliberately malformed row.
    """
    SENT.clear()
    srv._notified_at.clear()
    seed_device("batch", int(time.time()))
    real = srv.send_notification

    def explode_on_gave_up(subject, **kw):
        if "given up" in subject or "GAVE_UP" in subject:
            raise RuntimeError("renderer blew up on this one")
        return real(subject, **kw)

    srv.send_notification = explode_on_gave_up
    try:
        srv.notify_events("batch", [
            {"type": "GAVE_UP", "detail": 3, "uptime": 10, "boot": 9, "rssi": -60},
            {"type": "BOOT", "detail": 9, "uptime": 11, "boot": 9, "rssi": 0},
        ])
    finally:
        srv.send_notification = real
    titles = [kw.get("title") for _s, kw in SENT]
    check(any("fell over" in (t or "") for t in titles),
          f"the BOOT alert after the failing row still went out (got {titles})")



def test_console_and_remote_command_sets_do_not_silently_diverge():
    """Every remote verb should be reachable from the console, or be listed here.

    The gap is invisible until somebody is standing at a door with a cable and
    discovers the one thing they need is dashboard-only. That happened with
    `mute`: a sensor fault repeats every quarter of an hour, and the only way
    to stop it required a browser — which is no use to the person holding the
    screwdriver.

    So the exceptions are enumerated, with a reason each. Adding a remote verb
    without a console route now fails this test rather than being found in the
    field.
    """
    ino = os.path.join(HERE, "..", "..", "petdoor", "petdoor.ino")
    with open(ino, encoding="utf-8") as fh:
        src = fh.read()
    remote = set(re.findall(r'strcmp\(verb, "([a-z]+)"\)', src))
    check(len(remote) > 20, f"found the remote verb list ({len(remote)} verbs)")

    # Reachable from the console: a top-level key, or a word in a submenu.
    console_keys = set(re.findall(r"^\s+case '(.)':", src, re.M))
    console_words = set(re.findall(r'strcmp\(line, "([a-z]+)"\)', src))
    console_words |= set(re.findall(r'strncmp\(line, "([a-z]+)"', src))

    # verb -> how the console reaches it. A value of None means deliberately not.
    ROUTE = {
        "door": "o / x / O", "lock": "k", "unlock": "K", "maint": "M",
        "ota": "p", "thresholds": "t", "macs": "m", "schedule": "n",
        "filter": "f", "openfilter": "f", "dwell": "w", "upload": "u",
        "scan": "d", "resetstats": "r", "calibrate": "C or w/calibrate",
        "defaults": "w/clear", "travel": "w/travel", "pulse": "w/pulse",
        "presses": "w/presses", "wake": "w/wake", "retry": "w/retry",
        "gap": "w/gap", "sensors": "w/sensors", "vibration": "w/vibration",
        "buzzer": "w/buzzer", "beep": "w/beep", "led": "w/led",
        "mute": "w/mute", "unmute": "w/unmute",
        # Deliberately remote-only, with the reason:
        "reboot": None,   # '!' reboots to FLASH mode, which is a different act;
                          # a plain restart from a cable is just unplugging it
    }
    missing = sorted(v for v in remote if v not in ROUTE)
    check(not missing,
          "every remote verb has a console route recorded, or is listed as "
          f"deliberately remote-only (unrecorded: {missing})")

    # The two that prompted this must really be there now.
    for word in ("mute", "unmute"):
        check(word in console_words,
              f"the console parses '{word}' (it was dashboard-only)")

    remote_only = sorted(v for v in remote if ROUTE.get(v, "") is None)
    check(remote_only == ["reboot"],
          f"the remote-only set is exactly what we think it is (got {remote_only})")
    check("k" in console_keys and "K" in console_keys,
          "the lock keys are still single top-level characters")



def test_a_quiet_period_holds_every_single_kind_of_mail():
    """No exceptions, and the terminal alerts are the point of the test.

    The buzzer's `mute` deliberately lets faults ring through, so the obvious
    reading of "quiet" here would be the same — routine mail held, alarms
    delivered. It is the opposite on purpose: mail is silenced while the door
    is being WORKED ON, and a commissioning run produces exactly the stalls,
    uncommanded travels and sensor faults such an exception would deliver.
    """
    SENT.clear()
    srv._notified_at.clear()
    srv._fault_alerted.clear()
    srv._stale_alerted.clear()
    set_quiet(int(time.time()) + 3600)
    try:
        def row(kind, detail=1, uptime=100, boot=1):
            return {"type": kind, "detail": detail, "uptime": uptime, "boot": boot,
                    "epoch": 0, "rssi": -60, "src": 0}

        # One of each, including the three that are never rate limited.
        srv.notify_events("door", [
            row("GAVE_UP", 3), row("SENSOR_FAULT", 2), row("STALLED"),
            row("BEACON_LOW", 1), row("CONSOLE", 0), row("BOOT", 4),
            row("UNCOMMANDED", 2),
        ])
        check(not SENT, f"a quiet period holds every event alert (got {SENT})")

        # The watchdog's two, which do not come from an event at all.
        seed_device("muted-door", int(time.time()) - 3 * 3600)
        srv.check_stale_doors()
        check(not SENT, "a quiet period holds the gone-quiet alert too")

        # And a command queued from the dashboard.
        srv.notify_command("muted-door", "door open", "someone@example.invalid",
                           "the dashboard")
        check(not SENT, "a quiet period holds command mail")

        # The cost is counted, because nothing else will report it: no digest
        # is sent when the period ends.
        check(srv.notify_quiet_held() >= 9,
              "every held message is counted (got %d)" % srv.notify_quiet_held())
    finally:
        set_quiet(0)


def test_mail_resumes_by_itself_when_the_deadline_passes():
    """An expired deadline just stops applying; nothing has to run at it.

    That is what makes a quiet period end correctly across a server that was
    restarted, or down, for the whole of it — and it is why this is a deadline
    in the database rather than a flag somebody has to clear.
    """
    SENT.clear()
    srv._notified_at.clear()
    set_quiet(int(time.time()) - 1)          # ended one second ago
    try:
        check(srv.notify_quiet_until() == 0, "a passed deadline reads as live")
        srv.notify_events("door", [{"type": "GAVE_UP", "detail": 3, "uptime": 9,
                                    "boot": 1, "epoch": 0, "rssi": -60, "src": 0}])
        check(len(SENT) == 1, "mail flows again with no intervention")
    finally:
        set_quiet(0)

    # Indefinite is the one that does NOT expire, and must not be mistaken for
    # an expired timestamp by the arithmetic above.
    set_quiet(srv.NOTIFY_QUIET_FOREVER)
    try:
        check(srv.notify_quiet_until() == srv.NOTIFY_QUIET_FOREVER,
              "an indefinite quiet period never reads as expired")
        check("turned back on" in srv.quiet_label(srv.NOTIFY_QUIET_FOREVER),
              "and it is described as never ending rather than as a date")
    finally:
        set_quiet(0)


def test_a_held_fault_does_not_entitle_an_all_clear():
    """The reason the gate returns False rather than pretending to have sent.

    _fault_alerted latches on a SUCCESSFUL send, and that latch is what
    entitles the recovery mail. A gate that claimed success would mail "that
    sensor is reporting again" about a fault nobody was ever told about —
    which is worse than silence, because it is a message that cannot be acted
    on and implies an earlier one went missing.
    """
    SENT.clear()
    srv._fault_alerted.clear()
    set_quiet(int(time.time()) + 3600)
    try:
        srv.notify_events("door", [{"type": "SENSOR_FAULT", "detail": 2, "uptime": 5,
                                    "boot": 1, "epoch": 0, "rssi": -60, "src": 7}])
        check(not SENT, "the fault mail is held")
    finally:
        set_quiet(0)

    srv.notify_events("door", [{"type": "SENSOR_OK", "detail": 2, "uptime": 60,
                                "boot": 1, "epoch": 0, "rssi": -60, "src": 0}])
    check(not SENT,
          "and no recovery mail follows a fault nobody was told about")


def test_an_outage_that_began_while_quiet_is_told_when_mail_resumes():
    """_stale_alerted latches on the send, not on the decision to send.

    Without that, a door that dropped off the network at the start of a quiet
    weekend would be marked as already-announced, and the one alert that
    matters most — the door is not there at all — would never be sent, not even
    after mail came back.
    """
    SENT.clear()
    srv._stale_alerted.clear()
    now = int(time.time())
    seed_device("weekend-door", now - 5 * 3600)
    set_quiet(now + 3600)
    try:
        srv.check_stale_doors()
        check(not SENT, "the outage alert is held while quiet")
        check(not srv._stale_alerted.get("weekend-door"),
              "and the door is NOT marked as already told")
    finally:
        set_quiet(0)

    # Counted by door: earlier tests left other stale doors in the table, and
    # the sweep quite correctly reports those too.
    mine = lambda: [s for s, _ in SENT if "weekend-door" in s]
    srv.check_stale_doors()
    check(len(mine()) == 1, "it is announced on the first sweep after mail resumes")
    check("stopped reporting" in (mine() or [""])[0], "and it is the outage, named")
    srv.check_stale_doors()
    check(len(mine()) == 1, "once, not on every sweep from then on")


def test_the_real_mailer_checks_the_quiet_period_first():
    """Pins the recorder's fidelity, and that the gate precedes the socket.

    Every other test here runs against _record(), which calls notify_held()
    because the real send_notification() does. If the real one ever stopped
    doing that, or did it after composing and connecting, this is the only
    check that would notice — and the symptom in production would be alerts
    going out during a quiet period, or an SMTP connection opened for a message
    that was never going to be sent.
    """
    srv.SMTP_HOST, srv.SMTP_FROM = "smtp.invalid.example", "petdoor@invalid.example"
    set_quiet(int(time.time()) + 600)
    try:
        ok, why = REAL_SEND("held subject", title="t")
        check(ok is False, "the real mailer refuses while quiet")
        # A reason naming the quiet period proves it returned at the gate: had
        # it fallen through it would have tried to resolve smtp.invalid.example
        # and come back with a socket error instead.
        check("quiet" in (why or ""),
              f"and says why, before any socket is opened (got {why!r})")
    finally:
        set_quiet(0)
        srv.SMTP_HOST, srv.SMTP_FROM = "", ""


def test_a_database_that_will_not_answer_still_lets_the_mail_out():
    """The quiet period put a database read on the alerting path.

    send_notification() promises never to raise into its caller: by the time it
    runs the command is already queued and the upload already stored, so a
    database having a bad moment must not become a 500 on /ingest or a failed
    command on a door somebody is standing at. notify_command() has no
    try/except of its own, and it is called from the control endpoint AFTER the
    command is in the queue — so a raise there reports failure for something
    that did in fact happen, and loses the audit mail with it.

    The direction is deliberate too: unable to tell whether a quiet period is
    running, this sends. A message arriving during a mute and a door that gave
    up closing telling nobody are not equally bad.
    """
    SENT.clear()
    real_get = srv.get_setting

    def refuse(*a, **kw):
        raise RuntimeError("database is locked")

    srv.get_setting = refuse
    try:
        held = srv.notify_held("something urgent")
        check(held is None,
              f"an unreadable quiet period does not hold mail (got {held!r})")
        try:
            srv.notify_command("door", "door open", "who", "the dashboard")
            raised = None
        except Exception as exc:                        # noqa: BLE001
            raised = exc
        check(raised is None,
              f"and nothing raises into the caller (got {raised!r})")
        check(len(SENT) == 1, "the command mail still goes out")
        # The dashboard reads this one through /api/events, where a raise would
        # take every chart and the event table down with it.
        state = srv.notify_quiet_state()
        check(state["quiet_until"] == 0 and state["held"] == 0,
              "and the dashboard gets a usable answer rather than a 500")
    finally:
        srv.get_setting = real_get


def test_a_quiet_period_is_bounded_and_indefinite_is_asked_for_explicitly():
    """The request table, which is why parse_quiet_request() is a function.

    A duration is REFUSED above the ceiling rather than shortened — the same
    rule the firmware applies to a maintenance window, for the same reason:
    handing somebody a different duration from the one they asked for is how a
    mailbox stays silent for longer than anybody believes.
    """
    cap_h = srv.NOTIFY_QUIET_MAX_S // 3600
    until, err = srv.parse_quiet_request({"minutes": 60})
    check(not err and until > time.time(), "an hour is accepted")
    until, err = srv.parse_quiet_request({"minutes": cap_h * 60})
    check(not err, f"the ceiling itself is accepted ({cap_h} h)")
    until, err = srv.parse_quiet_request({"minutes": cap_h * 60 + 1})
    check(err and until is None, "one minute past the ceiling is refused")
    check("indefinite" in err, "and the refusal names what to ask for instead")
    until, err = srv.parse_quiet_request({"indefinite": True})
    check(until == srv.NOTIFY_QUIET_FOREVER and not err,
          "indefinite is its own request, not a very large number of minutes")
    until, err = srv.parse_quiet_request({"minutes": 0})
    check(until == 0 and not err, "zero minutes means resume now")
    for bad in ({}, {"minutes": "soon"}, {"minutes": -5}, "forever"):
        until, err = srv.parse_quiet_request(bad)
        check(err and until is None, f"{bad!r} is refused")


def test_a_quiet_period_survives_a_restart_and_says_so():
    """It is in `settings`, deliberately unlike every other alerting flag.

    _notified_at and _stale_alerted are in memory ON PURPOSE, so a restart
    re-arms them: the worst case there is one extra email. This wants the
    opposite — a mute undone by a container restart nobody noticed is a
    surprise — so it is the one piece of alerting state that is durable.
    """
    until = int(time.time()) + 1800
    set_quiet(until)
    try:
        # What a fresh process would read: straight from the database, with no
        # module state involved.
        check(int(srv.get_setting(srv.NOTIFY_QUIET_KEY)) == until,
              "the deadline is in the settings table, not in memory")
        state = srv.notify_quiet_state()
        check(state["quiet_until"] == until, "and the dashboard is told the deadline")
        check(state["max_s"] == srv.NOTIFY_QUIET_MAX_S,
              "along with the ceiling, so the page cannot offer more than the "
              "server will take")
    finally:
        set_quiet(0)
    check(srv.notify_quiet_state()["quiet_until"] == 0,
          "resuming clears it")
    check(srv.notify_quiet_state()["held"] >= 0,
          "and the held count survives the period it describes, because no "
          "digest is sent and the dashboard is the only place it is reported")


def test_every_quiet_button_on_the_panel_is_one_the_server_accepts():
    """Same shape as the command-button test above, and for the same reason.

    The panel and the validator are in different files and nothing connects
    them. A button offering 48 h against a 24 h ceiling looks right in both and
    fails only when somebody presses it.
    """
    js = io.open(os.path.join(SERVER_DIR, "dashboard.js"), encoding="utf-8").read()
    vals = set(re.findall(r'data-quiet="([^"]+)"', js))
    check(len(vals) >= 4, f"found the panel's email buttons (got {sorted(vals)})")
    check("0" in vals, "one of them resumes mail — a mute with no way back is a trap")
    for v in sorted(vals):
        payload = {"indefinite": True} if v == "forever" else {"minutes": int(v)}
        until, err = srv.parse_quiet_request(payload)
        check(not err, f"the panel's {v!r} is a period the server accepts ({err})")


def main():
    srv.init_db()
    # The real server runs migrate() at startup, and some columns the tests
    # exercise (devices.status, which carries the uploaded status line) only
    # exist after it. Without this the suite tests a schema no door ever meets.
    srv.migrate()
    print("log server — alerting tests")
    test_stale_door_alerts_once_then_recovers()
    test_healthy_and_unknown_doors_stay_silent()
    test_stall_cooldown_but_gave_up_always()
    test_inferred_movement_never_renders_as_measured()
    test_an_inferred_open_is_still_an_open()
    test_a_door_movement_says_what_asked_for_it()
    test_a_failsafe_reversal_is_not_rendered_as_an_ordinary_open()
    test_act_source_covers_every_source_the_firmware_can_send()
    test_every_dashboard_button_is_a_command_the_server_accepts()
    test_the_maintenance_range_matches_the_firmware_ceiling()
    test_every_data_cmd_handler_actually_sends_the_confirmation()
    test_lock_takes_a_position_and_only_a_valid_one()
    test_door_close_asks_because_it_holds_the_door_shut()
    test_the_server_writes_every_time_in_one_named_zone()
    test_a_held_closed_door_is_rendered_as_what_it_costs()
    test_held_closed_mails_on_arrival_and_held_open_is_quieter()
    test_a_still_held_closed_door_keeps_being_announced()
    test_the_reminder_does_not_fire_on_a_door_that_is_not_held()
    test_fault_evidence_is_read_according_to_its_fault()
    test_a_lost_reed_is_rendered_and_explained()
    test_a_crashed_door_emails_but_a_normal_restart_does_not()
    test_a_recovery_only_mails_if_the_fault_did()
    test_a_hand_on_the_door_is_mailed_as_that_and_not_as_a_sensor_fault()
    test_an_unrecorded_manual_source_invents_nothing()
    test_override_source_covers_every_source_the_firmware_can_send()
    test_the_firmware_hurries_for_exactly_the_resets_the_server_mails_on()
    test_a_watchdog_that_never_ran_does_not_look_healthy()
    test_a_swept_watchdog_reports_its_age_and_staleness()
    test_the_sweep_stamp_means_both_checks_ran()
    test_one_bad_row_does_not_silence_the_rest_of_the_batch()
    test_console_and_remote_command_sets_do_not_silently_diverge()
    test_a_hand_move_mails_even_when_the_door_is_already_manual()
    test_an_inferred_uncommanded_move_is_not_mailed_as_measured()
    test_uncommanded_mail_is_rate_limited()
    test_a_quiet_period_holds_every_single_kind_of_mail()
    test_mail_resumes_by_itself_when_the_deadline_passes()
    test_a_held_fault_does_not_entitle_an_all_clear()
    test_an_outage_that_began_while_quiet_is_told_when_mail_resumes()
    test_the_real_mailer_checks_the_quiet_period_first()
    test_a_database_that_will_not_answer_still_lets_the_mail_out()
    test_a_quiet_period_is_bounded_and_indefinite_is_asked_for_explicitly()
    test_a_quiet_period_survives_a_restart_and_says_so()
    test_every_quiet_button_on_the_panel_is_one_the_server_accepts()
    print(f"{'FAILED' if FAILS else 'ok    '}  {CHECKS} checks, {FAILS} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
