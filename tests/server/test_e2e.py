#!/usr/bin/env python3
"""End to end: the simulated door, the real log server, real HTTP, real SMTP.

test_notify.py tests the alerting rules with the mailer replaced and no
network. This file tests the WIRE — the part nothing else exercised, and the
part where the firmware and the server each held their own idea of the format:

  door -> server   the upload body and its signature
  server -> door   a queued dashboard command, signed over the door's nonce
  door -> server   the acknowledgement of what was applied
  server -> you    the email, sent through smtplib to a real (local) socket

Neither side is an imitation. The server is petdoor-logserver.py, serving on a
loopback port. The door's half is tests/sim's `sim_wire`: the firmware's own
WireAuth::signBody() and judgeReply(), and upload bodies produced by the real
actuator, policy and event log driving a model of the reference door.

    tests/server/run.sh          (runs this after test_notify.py)
    SIM_WIRE=/path/to/sim_wire python3 tests/server/test_e2e.py

Needs a C++17 compiler to build sim_wire if SIM_WIRE is not given.
"""
import email
import email.policy
import http.client
import importlib.util
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SERVER_DIR = os.path.join(REPO, "tools", "logserver")
KEY = "e2e-shared-key-not-a-secret"

FAILS = 0
CHECKS = 0
CURRENT = ""


def check(cond, what):
    global FAILS, CHECKS
    CHECKS += 1
    if not cond:
        FAILS += 1
        # Prefixed with the test name: the stable identity tests/KNOWN_ISSUES.md
        # matches on.
        print(f"  FAIL  [{CURRENT}] {what}")


# ---------------------------------------------------------------- SMTP sink
# The smallest SMTP server smtplib will talk to. No STARTTLS is advertised, and
# SMTP_CRYPTO=none tells the server not to want it — the downgrade path the
# server documents for a relay on the LAN.
MAILS = []


class _SmtpHandler(socketserver.StreamRequestHandler):
    def handle(self):
        def say(s):
            self.wfile.write((s + "\r\n").encode())

        say("220 petdoor-e2e sink")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            verb = line.decode("utf-8", "replace").strip().upper()
            if verb.startswith("EHLO"):
                say("250-petdoor-e2e")
                say("250 8BITMIME")
            elif verb == "DATA":
                say("354 end with <CRLF>.<CRLF>")
                buf = []
                while True:
                    ln = self.rfile.readline()
                    if not ln or ln in (b".\r\n", b".\n"):
                        break
                    buf.append(ln[1:] if ln.startswith(b"..") else ln)
                MAILS.append(email.message_from_bytes(b"".join(buf), policy=email.policy.default))
                say("250 queued")
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("250 OK")


class _Threaded(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


smtp = _Threaded(("127.0.0.1", 0), _SmtpHandler)
threading.Thread(target=smtp.serve_forever, daemon=True).start()

# ------------------------------------------------------------- the server
# Configured through the environment it reads at import, as in production.
_tmp = tempfile.mkdtemp()
os.environ.update({
    "PETDOOR_DB": os.path.join(_tmp, "e2e.sqlite3"),
    "PETDOOR_WEB_CONTROL": "1",
    "PETDOOR_NOTIFY_TO": "keeper@example.invalid",
    "SMTP_HOST": "127.0.0.1",
    "SMTP_PORT": str(smtp.server_address[1]),
    "SMTP_FROM": "petdoor@example.invalid",
    "SMTP_CRYPTO": "none",
    "PETDOOR_NOTIFY_COOLDOWN_S": "3600",
})
spec = importlib.util.spec_from_file_location(
    "petdoorlog_e2e", os.path.join(SERVER_DIR, "petdoor-logserver.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
srv.init_db()
if hasattr(srv, "migrate"):
    srv.migrate()
# Start the server the way main() does: the voice module shares its database
# and is consulted by /api/events whether or not voice is switched on.
if hasattr(srv, "voice"):
    srv.voice.bind(srv)
srv.set_key(KEY)

httpd = srv.Server(("127.0.0.1", 0), srv.Handler)
srv.Handler.log_message = lambda *a, **k: None   # keep the test output readable
threading.Thread(target=httpd.serve_forever, daemon=True).start()
PORT = httpd.server_address[1]

# ------------------------------------------------------- the door's half
SIM_WIRE = os.environ.get("SIM_WIRE")
if not SIM_WIRE:
    build = os.path.join(_tmp, "sim")
    r = subprocess.run([os.path.join(REPO, "tests", "sim", "run.sh"), "--build-only", build],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("  FAIL  [setup] could not build tests/sim's sim_wire:\n" + r.stderr[-2000:])
        sys.exit(1)
    SIM_WIRE = os.path.join(build, "sim_wire")


def wire(*args, stdin=""):
    r = subprocess.run([SIM_WIRE, *args], input=stdin, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"sim_wire {args[0]} failed: {r.stderr}")
    return r.stdout


def door_day(name, epoch=None):
    """An upload body from a simulated day at the reference door."""
    return wire("scenario", name, str(epoch or int(time.time()) - 3600))


def upload(device, body, nonce=None, ack=None, remote=True, ts=None, sign=True,
           key=KEY, status="door=closed"):
    """POST as WifiLogger::post() does: same headers, signed by the firmware."""
    ts = ts or str(int(time.time()))
    h = {"Content-Type": "text/csv", "X-PetDoor-Id": device, "X-PetDoor-Version": "1.1.0",
         "X-PetDoor-Build": "e2e", "X-PetDoor-Boot": "1", "X-PetDoor-IP": "10.0.0.9",
         "X-PetDoor-Timestamp": ts, "X-PetDoor-Status": status}
    if sign:
        h["X-PetDoor-Signature"] = wire("sign", key, ts, stdin=body).strip()
    if remote:
        h["X-PetDoor-Remote"] = "1"
    if nonce:
        h["X-PetDoor-Nonce"] = nonce
    if ack:
        h["X-PetDoor-Ack"] = ack
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("POST", "/ingest", body=body.encode(), headers=h)
    r = c.getresponse()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, r.read().decode())
    c.close()
    return out


def command(payload, headers=None):
    h = {"Content-Type": "application/json", "X-PetDoor-Control": "1"}
    h.update(headers or {})
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("POST", "/api/command", body=json.dumps(payload).encode(), headers=h)
    r = c.getresponse()
    out = (r.status, json.loads(r.read() or b"{}"))
    c.close()
    return out


def get(path):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("GET", path)
    r = c.getresponse()
    body = r.read().decode()
    c.close()
    return r.status, body


def dashboard():
    return json.loads(get("/api/events")[1])


def rows_of(body):
    return [ln.split(",") for ln in body.strip().splitlines()[1:]]


def subjects():
    return [m["Subject"] for m in MAILS]


# ------------------------------------------------------------------ tests
def test_a_door_day_is_signed_by_the_firmware_and_stored_by_the_server():
    body = door_day("day")
    rows = rows_of(body)
    check(any(r[3] == "OPEN" for r in rows) and any(r[3] == "CLOSE" for r in rows),
          "the simulated day contains a beacon OPEN and CLOSE to upload")
    code, _, text = upload("e2e-day", body)
    check(code == 200, f"the server accepted the firmware's signature (HTTP {code}: {text.strip()})")
    reply = json.loads(text) if code == 200 else {}
    check(reply.get("received") == len(rows) and reply.get("new") == len(rows),
          f"every row parsed and stored ({reply})")

    d = dashboard()
    stored = [e for e in d["events"] if e["device"] == "e2e-day"]
    check([e["type"] for e in stored] == [r[3] for r in rows],
          "the dashboard shows the door's events, in the door's order")
    opens = [e for e in stored if e["type"] == "OPEN"]
    check(opens and opens[0]["src"] & 0x1, "the OPEN keeps its VERIFIED flag in the src column")
    dev = [x for x in d["devices"] if x["device"] == "e2e-day"]
    check(dev and dev[0]["status"] == "door=closed" and dev[0]["remote"] == 1,
          "the device row carries the status line and 'listens for commands'")

    code, _, text = upload("e2e-day", body)
    check(code == 200 and json.loads(text).get("new") == 0,
          "the door re-sends its whole ring every upload; nothing is stored twice")
    check(not MAILS, f"an ordinary day mails nobody (got {subjects()})")


def test_the_server_refuses_what_the_door_did_not_sign():
    body = door_day("day")
    ts = str(int(time.time()))
    sig = wire("sign", KEY, ts, stdin=body).strip()
    tampered = body.replace("CLOSE", "OPEN")
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("POST", "/ingest", body=tampered.encode(),
              headers={"X-PetDoor-Id": "e2e-tamper", "X-PetDoor-Timestamp": ts,
                       "X-PetDoor-Signature": sig})
    check(c.getresponse().status == 401, "a body altered after signing is rejected")
    c.close()
    check(upload("e2e-tamper", body, key="the wrong key")[0] == 401,
          "a door with a different key is rejected")
    check(upload("e2e-tamper", body, ts=str(int(time.time()) - 3600))[0] == 401,
          "an hour-old timestamp (a replayed batch) is rejected")
    check(upload("e2e-tamper", body, sign=False)[0] == 401,
          "an unsigned upload is rejected when the server has a key")
    check(not [e for e in dashboard()["events"] if e["device"] == "e2e-tamper"],
          "and none of it reached the database")


def test_a_dashboard_command_reaches_the_door_once_and_signed():
    dev = "e2e-cmd"
    upload(dev, door_day("day"))   # the door must be known before it can be commanded
    MAILS.clear()

    code, _ = command({"command": "door open", "device": dev}, headers={"X-PetDoor-Control": ""})
    check(code == 403, "a POST without the control header is refused (CSRF)")
    code, _ = command({"command": "door open", "device": dev},
                      headers={"Origin": "http://evil.example", "Host": f"127.0.0.1:{PORT}"})
    check(code == 403, "a cross-origin POST is refused")

    code, out = command({"command": "door open", "device": dev})
    check(code == 200 and out.get("queued"), f"`door open` is queued ({out})")
    check(any("door open queued" in s for s in subjects()),
          f"queuing a door-opening command emails the keeper ({subjects()})")
    code, out = command({"command": "door open", "device": dev})
    check(out.get("queued") is False, "a double tap is one intent: not queued twice")
    check([p for p in dashboard()["pending"] if p["device"] == dev],
          "the panel shows it pending until the door calls in")

    # A build that cannot take orders: the command waits rather than vanishing.
    _, _, text = upload(dev, "epoch,uptime_s,boot,event,detail,rssi,src\n", remote=False)
    check(text.lstrip().startswith("{"), "a door without REMOTE_CONFIG is sent no orders")

    nonce = "4f1e2d3c4b5a69788796a5b4c3d2e1f0"
    code, hdr, reply = upload(dev, "epoch,uptime_s,boot,event,detail,rssi,src\n", nonce=nonce)
    check(reply == "door open\n", f"the next upload's reply carries the command ({reply!r})")
    verdict = wire("judge", KEY, nonce, hdr.get("x-petdoor-timestamp", ""),
                   hdr.get("x-petdoor-signature", ""), stdin=reply).splitlines()
    check(verdict[:2] == ["TRUSTED", "cmd door open"],
          f"the FIRMWARE's verifier trusts the server's signature and reads one command ({verdict})")

    replay = wire("judge", KEY, "00000000000000000000000000000000",
                  hdr.get("x-petdoor-timestamp", ""), hdr.get("x-petdoor-signature", ""),
                  stdin=reply).splitlines()
    check(replay[:1] == ["BAD_SIGNATURE"],
          f"the same reply replayed against a later upload is refused ({replay})")

    code, hdr, reply = upload(dev, "epoch,uptime_s,boot,event,detail,rssi,src\n",
                              nonce="1" * 32, ack="1 applied")
    check(wire("judge", KEY, "1" * 32, hdr.get("x-petdoor-timestamp", ""),
               hdr.get("x-petdoor-signature", ""), stdin=reply).startswith("PLAIN_ACK"),
          "delivered once: the following upload gets the plain ack, which the door ignores")
    acked = [c for c in dashboard()["commands"] if c["device"] == dev]
    check(acked and acked[0]["ack"] == "1 applied",
          "the door's acknowledgement is shown against the command it answers")


def test_a_night_of_stalled_closes_is_mailed_without_burying_it():
    MAILS.clear()
    upload("e2e-stall", door_day("stall"))
    s = subjects()
    check(any("door stalled while closing" in x for x in s), f"the first stall is mailed ({s})")
    check(sum("door stalled" in x for x in s) == 1,
          f"repeated stalls inside the cooldown are not each mailed ({s})")
    check(any("staying OPEN" in x for x in s), f"giving up is always mailed ({s})")
    for m in MAILS:
        check(m["Subject"].startswith("[petdoor] ") and m["To"] == "keeper@example.invalid"
              and m["From"] == "petdoor@example.invalid",
              f"addressed as configured: {m['Subject']}")
        kinds = {p.get_content_type() for p in m.walk()}
        check({"text/plain", "text/html"} <= kinds,
              f"sent as plain text and HTML: {m['Subject']} has {sorted(kinds)}")


def test_a_hand_on_the_door_is_mailed():
    MAILS.clear()
    body = door_day("hand")
    check(any(r[3] == "UNCOMMANDED" for r in rows_of(body)) and
          any(r[3] == "MANUAL" for r in rows_of(body)),
          "the simulated door logged the hand as UNCOMMANDED and took MANUAL control")
    upload("e2e-hand", body)
    check(any("nothing commanding it" in x for x in subjects()),
          f"the uncommanded move is mailed ({subjects()})")


def test_two_events_of_one_kind_in_one_second_both_survive():
    # The events table's key is (device, boot, uptime, type) — detail is not in
    # it. Two different sensor faults raised on the same tick, or MANUAL taken
    # and released within a second, are two facts; the second must not vanish.
    ep = int(time.time())
    body = ("epoch,uptime_s,boot,event,detail,rssi,src\n"
            f"{ep},500,1,SENSOR_FAULT,1,-70,0\n"
            f"{ep},500,1,SENSOR_FAULT,6,-70,0\n")
    upload("e2e-collide", body)
    got = [e["detail"] for e in dashboard()["events"] if e["device"] == "e2e-collide"]
    check(sorted(got) == [1, 6], f"both faults are stored (stored details: {got})")


def test_an_existing_database_is_rekeyed_without_losing_a_row():
    # The live server's database was created under the old key. migrate() must
    # rebuild it — every row kept, src included — and then accept the
    # same-second pair the old key dropped. Run twice to prove it is idempotent.
    import sqlite3
    old = os.path.join(_tmp, "old-schema.sqlite3")
    c = sqlite3.connect(old)
    c.executescript("""
        CREATE TABLE settings (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE events (device TEXT NOT NULL, epoch INTEGER NOT NULL,
            uptime INTEGER NOT NULL, boot INTEGER NOT NULL, type TEXT NOT NULL,
            detail INTEGER NOT NULL, rssi INTEGER NOT NULL, received INTEGER NOT NULL,
            src INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (device, boot, uptime, type));
        CREATE INDEX events_epoch ON events(epoch);""")
    c.executemany("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?)",
                  [("door", 1794000000 + i, i, 1, "OPEN" if i % 2 else "CLOSE", 0, -60, 1, 3)
                   for i in range(50)])
    c.commit()
    c.close()

    live = srv.DB_PATH
    srv.DB_PATH = old
    try:
        srv.init_db()       # creates the other tables; leaves events alone
        srv.migrate()
        srv.migrate()
        with srv.db() as conn:
            key = [r["name"] for r in sorted(conn.execute("PRAGMA table_info(events)"),
                                             key=lambda r: r["pk"]) if r["pk"]]
            n, srcs = conn.execute("SELECT COUNT(*), SUM(src) FROM events").fetchone()
            idx = [r["name"] for r in conn.execute("PRAGMA index_list(events)")]
        check("detail" in key, f"the key now includes detail ({key})")
        check(n == 50 and srcs == 150, f"all 50 rows survived with their src ({n} rows, src sum {srcs})")
        check("events_epoch" in idx, "the epoch index was recreated")
        added = srv.store("door", [
            {"epoch": 1794000999, "uptime": 999, "boot": 1, "type": "SENSOR_FAULT",
             "detail": d, "rssi": -60, "src": 0} for d in (1, 6)])
        check(added == 2, f"the rebuilt table takes the same-second pair ({added} stored)")
    finally:
        srv.DB_PATH = live


def test_the_csv_export_keeps_the_src_column():
    # Ingest stores seven columns; the export writes six. src carries the
    # actuation flags (verified, failsafe), the manual-control source and an
    # inferred move's duration — the export loses all of them.
    status, text = get("/export.csv")
    header = text.splitlines()[0] if text else ""
    check(status == 200 and header.split(",")[-1] == "src",
          f"the export carries the src column the door sent (header: {header})")


def test_the_dashboard_installs_as_a_phone_app():
    # The dashboard IS the mobile app (docs/WEB-DASHBOARD.md, "On your phone").
    # Every piece of that is a file the server must serve under /assets/ with
    # the right type, and a missing icon fails silently: the phone just offers
    # no install, or installs a blank square.
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("GET", "/assets/manifest.webmanifest")
    r = c.getresponse()
    ctype, body = r.getheader("Content-Type", ""), r.read()
    c.close()
    check(r.status == 200 and ctype.startswith("application/manifest+json"),
          f"the manifest is served as a manifest (HTTP {r.status}, {ctype})")
    try:
        m = json.loads(body)
    except ValueError:
        m = {}
    check(m.get("start_url") == "/dashboard" and m.get("display") == "standalone",
          "it opens the dashboard full screen")
    pngs = [i for i in m.get("icons", []) if i.get("type") == "image/png"]
    check(any(i.get("sizes") == "512x512" and "maskable" in i.get("purpose", "") for i in pngs)
          and any(i.get("sizes") == "192x192" for i in pngs),
          "it names a 192px icon and a 512px maskable one, which Android needs to offer install")
    for icon in pngs + [{"src": "/assets/app-icon-180.png"}]:
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
        c.request("GET", icon["src"])
        r = c.getresponse()
        data = r.read()
        c.close()
        check(r.status == 200 and data[:8] == b"\x89PNG\r\n\x1a\n",
              f"{icon['src']} is served as a real PNG")
    status, page = get("/dashboard")
    check('rel="manifest"' in page and 'name="viewport"' in page,
          "the dashboard links the manifest and has a viewport, or a phone renders it desktop-wide")


def test_every_refusal_from_the_panel_says_why_in_one_key():
    """/api/command answers {ok: false, error: why}, whichever check refused.

    The queue's own refusal used to come back as "message", and the page,
    reading "error", showed it as "Refused: unknown".
    """
    dev = "e2e-refuse"
    upload(dev, door_day("day"))
    MAILS.clear()
    code, out = command({"command": "door close", "device": dev})
    check(code == 400 and out.get("confirm_required") and out.get("error"),
          f"`door close` without a confirmation is refused, and says so ({out})")
    code, out = command({"command": "door close", "device": dev, "confirm": True})
    check(code == 200 and out.get("queued"), f"confirmed, it is queued ({out})")

    real = srv.queue_command
    srv.queue_command = lambda *a, **k: (False, "the queue said no")
    try:
        code, out = command({"command": "beep", "device": dev})
    finally:
        srv.queue_command = real
    check(code == 400 and out.get("ok") is False and out.get("error") == "the queue said no"
          and "message" not in out, f"a queue refusal carries 'error' ({out})")


def test_every_source_has_one_name_everywhere():
    """The dashboard's chips, the mail and the CLI name a source the same way.

    They were three tables. One door command read "Google" on a chip,
    "Google Home" in the mail and "google" in --commands, and "the Pet Door
    skill on Alexa" in one place was "Alexa skill" in another. The server's
    SOURCE_LABEL is now the one table; this holds the dashboard's copy to it.
    """
    js = open(os.path.join(SERVER_DIR, "dashboard.js"), encoding="utf-8").read()
    block = re.search(r"const SOURCE=\{(.*?)\};", js, re.S)
    check(block is not None, "found the dashboard's SOURCE table")
    if block is None:
        return
    pairs = dict(re.findall(r'"?([a-z-]+)"?:\["([^"]+)"', block.group(1)))
    check(pairs == srv.SOURCE_LABEL,
          f"dashboard labels match the server's: {pairs} vs {srv.SOURCE_LABEL}")
    check(set(srv.COMMAND_SOURCES) <= set(srv.SOURCE_LABEL),
          "every source a command may carry has a label")
    check(srv.source_label(None) == "not recorded" and srv.source_label("new") == "new",
          "a missing source says so, and an unknown one is shown as stored")


def main():
    global CURRENT
    print("log server, end to end — real HTTP, real SMTP, the firmware's own signer")
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    want = sys.argv[1:]
    for t in tests:
        if want and not any(w in t.__name__ for w in want):
            continue
        CURRENT = t.__name__[len("test_"):]
        before = FAILS
        MAILS.clear()   # each test reads only the mail it caused
        try:
            t()
        except Exception as e:  # a crash is a failure of that test, not of the run
            check(False, f"raised {type(e).__name__}: {e}")
        print(f"  {'fail' if FAILS > before else 'ok  '}  {CURRENT}")
    print(f"{'FAILED' if FAILS else 'ok    '} {CHECKS} checks, {FAILS} failed")
    httpd.shutdown()
    smtp.shutdown()
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
