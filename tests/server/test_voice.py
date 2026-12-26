#!/usr/bin/env python3
"""Host tests for Alexa and Google Home (tools/logserver/petdoor_voice.py).

What they guard, in the order it would hurt:

  * nothing reaches the door except `door open|close|auto`, through the
    server's own queue_command(), and only for a live, allowed link;
  * account linking cannot be pointed anywhere but the platforms' exact
    return addresses, codes are single use, and a withdrawn person is
    withdrawn on the next request, not at the next link;
  * a timer fires once, at its time, and a late one is dropped rather than run;
  * the routes are wired: a real server on a throwaway port, over HTTP.

No network beyond 127.0.0.1, no real database, no door. Run with tests/server/run.sh
"""
import base64
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_DIR = os.path.join(HERE, "..", "..", "tools", "logserver")
LAMBDA_DIR = os.path.join(HERE, "..", "..", "tools", "alexa-lambda")

_tmp = tempfile.mkdtemp()
os.environ["PETDOOR_DB"] = os.path.join(_tmp, "voice.sqlite3")
os.environ["PETDOOR_NOTIFY_TO"] = ""
os.environ.update({
    "PETDOOR_VOICE": "1",
    "PETDOOR_ALEXA_CLIENT_ID": "alexa-petdoor", "PETDOOR_ALEXA_CLIENT_SECRET": "a-secret",
    "PETDOOR_ALEXA_VENDOR_ID": "M2TESTVENDOR",
    "PETDOOR_GOOGLE_CLIENT_ID": "google-petdoor", "PETDOOR_GOOGLE_CLIENT_SECRET": "g-secret",
    "PETDOOR_GOOGLE_PROJECT_ID": "petdoor-test-1a2b",
    "PETDOOR_TZ": "America/Los_Angeles",
})

sys.path.insert(0, SERVER_DIR)
import importlib.util
spec = importlib.util.spec_from_file_location(
    "petdoorlog", os.path.join(SERVER_DIR, "petdoor-logserver.py"))
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
srv.init_db()
srv.migrate()
V = srv.voice
V.bind(srv)
srv.send_notification = lambda *a, **k: (True, "ok")
V._log = lambda msg: None

FAILS = 0
CHECKS = 0


def check(cond, what):
    global FAILS, CHECKS
    CHECKS += 1
    if not cond:
        FAILS += 1
        print(f"  FAIL  {what}")


def reset():
    with srv.db() as conn:
        for t in ("commands", "timers", "voice_links", "voice_tokens", "devices"):
            conn.execute(f"DELETE FROM {t}")
        conn.execute("INSERT INTO devices(device,last_seen,status) VALUES(?,?,?)",
                     ("backdoor", int(time.time()),
                      "rssi=-60 present=0 door=CLOSED locked=0 ovr=0 mute=0"))
    os.environ["PETDOOR_VOICE_USERS"] = "jacob@example.org,a@x"


def queued():
    with srv.db() as conn:
        return [r["command"] for r in conn.execute(
            "SELECT command FROM commands WHERE delivered IS NULL ORDER BY id")]


ALEXA_RETURN = "https://pitangui.amazon.com/api/skill/link/M2TESTVENDOR"
GOOGLE_RETURN = "https://oauth-redirect.googleusercontent.com/r/petdoor-test-1a2b"


def link(client="alexa", who="jacob@example.org"):
    """A whole link, through the functions: consent, code, exchange."""
    ret = ALEXA_RETURN if client == "alexa" else GOOGLE_RETURN
    ctx, why = V.authorize_request({"response_type": "code", "client_id": f"{client}-petdoor",
                                    "redirect_uri": ret, "state": "s"})
    assert why is None, why
    code = V.issue_code(who, ctx)
    st, body = V.exchange({"grant_type": "authorization_code", "code": code,
                           "redirect_uri": ret, "client_id": f"{client}-petdoor",
                           "client_secret": "a-secret" if client == "alexa" else "g-secret"})
    assert st == 200, body
    return body


def directive(ns, name, token, payload=None, eid="petdoor", instance=None):
    h = {"namespace": ns, "name": name, "payloadVersion": "3", "messageId": "m",
         "correlationToken": "c"}
    if instance:
        h["instance"] = instance
    d = {"header": h, "payload": payload or {}}
    if ns == "Alexa.Discovery":
        d["payload"]["scope"] = {"type": "BearerToken", "token": token}
    else:
        d["endpoint"] = {"endpointId": eid, "scope": {"type": "BearerToken", "token": token}}
    return {"directive": d}


def custom(intent, token, **slots):
    return {"version": "1.0", "context": {"System": {"user": {"accessToken": token}}},
            "request": {"type": "IntentRequest", "intent": {
                "name": intent, "slots": {k: {"name": k, "value": v} for k, v in slots.items()}}}}


def speech(r):
    return r["response"]["outputSpeech"]["text"]


# ------------------------------------------------------------------ OAuth
def test_oauth():
    reset()
    ok = lambda **p: V.authorize_request(dict({"response_type": "code",
                                               "client_id": "alexa-petdoor",
                                               "redirect_uri": ALEXA_RETURN, "state": "x"}, **p))
    check(ok()[1] is None, "a correct Alexa request is accepted")
    check(ok(redirect_uri="https://evil.example/api/skill/link/M2TESTVENDOR")[1],
          "a return address that is not Amazon's is refused")
    check(ok(redirect_uri=ALEXA_RETURN + "x")[1], "a return address is matched exactly")
    check(ok(client_id="nobody")[1], "an unknown client id is refused")
    check(ok(response_type="token")[1], "only the code grant is offered")
    check(ok(state="s" * 1500)[1] is None, "Amazon's ~1,100-character state fits")
    check(ok(state="s" * 3000)[1], "an absurd state is refused")

    ctx, _ = ok()
    n = V.consent_nonce("a@x", ctx)
    check(V.nonce_ok(n, "a@x", ctx), "the consent nonce verifies for its person")
    check(not V.nonce_ok(n, "b@x", ctx), "the nonce is bound to the person")
    check(not V.nonce_ok(n, "a@x", dict(ctx, state="other")), "the nonce is bound to the state")
    check(not V.nonce_ok(n, "a@x", ctx, now=time.time() + 3600), "the nonce expires")

    code = V.issue_code("a@x", ctx)
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": ALEXA_RETURN}
    basic = "Basic " + base64.b64encode(b"alexa-petdoor:wrong").decode()
    check(V.exchange(form, basic)[0] == 401, "a wrong client secret is invalid_client")
    basic = "Basic " + base64.b64encode(b"alexa-petdoor:a-secret").decode()
    st, body = V.exchange(form, basic)
    check(st == 200 and body.get("refresh_token"), "a code trades for tokens over Basic auth")
    check(V.exchange(form, basic)[0] == 400, "a code is single use")
    link_row, why = V.resolve(body["access_token"], "alexa")
    check(link_row and link_row["who"] == "a@x", "an access token resolves to its person")
    check(V.resolve(body["access_token"], "google")[0] is None, "an Alexa token is not a Google one")
    check(V.resolve(body["access_token"], "alexa", now=time.time() + 7200)[1] == "expired",
          "an access token expires after an hour, and says so, so the platform refreshes")
    st, again = V.exchange({"grant_type": "refresh_token", "refresh_token": body["refresh_token"]},
                           basic)
    check(st == 200 and V.resolve(again["access_token"], "alexa")[0], "a refresh token works")
    st, _ = V.exchange({"grant_type": "refresh_token", "refresh_token": body["refresh_token"]},
                       basic, now=time.time() + 200 * 86400)
    check(st == 400, "a link ends after PETDOOR_VOICE_LINK_DAYS")

    # One link per person per platform.
    link("alexa", "a@x")
    check(len([r for r in V.listing() if r["who"] == "a@x"]) == 1,
          "re-linking replaces the person's link rather than adding a second")
    check(V.resolve(body["access_token"], "alexa")[0] is None,
          "the replaced link's tokens stop working")

    check(V.unpack(V.pack("a=1&b=2+3%20")) == "a=1&b=2+3%20", "pack/unpack round-trips")
    check(V.unpack("not base64!") is None, "unpack refuses junk")


# ------------------------------------------------------------------ Alexa smart home
def test_alexa_smart_home():
    reset()
    tok = link()["access_token"]
    r = V.alexa(directive("Alexa.Discovery", "Discover", tok))
    eps = r["event"]["payload"]["endpoints"]
    check(len(eps) == 1 and eps[0]["endpointId"] == "petdoor", "discovery offers one door")
    mode = [c for c in eps[0]["capabilities"] if c["interface"] == "Alexa.ModeController"][0]
    acts = {a["actions"][0]: a["directive"]["payload"]["mode"]
            for a in mode["semantics"]["actionMappings"]}
    check(acts == {"Alexa.Actions.Open": V.MODE_OPEN, "Alexa.Actions.Close": V.MODE_CLOSED},
          "'open' and 'close' are mapped by semantics, so the words are open and close")
    check("GARAGE_DOOR" not in eps[0]["displayCategories"], "not a garage door")

    r = V.alexa(directive("Alexa", "ReportState", tok))
    props = {p["name"]: p["value"] for p in r["context"]["properties"]}
    check(props.get("mode") == V.MODE_CLOSED and props["connectivity"]["value"] == "OK",
          "state comes from the door's last status line")

    r = V.alexa(directive("Alexa.ModeController", "SetMode", tok, {"mode": V.MODE_OPEN},
                          instance=V.MODE_INSTANCE))
    check(r["event"]["header"]["name"] == "Response", "SetMode Open is accepted")
    check(queued() == ["door open"], "and queues exactly `door open`")
    unc = [p for p in r["context"]["properties"] if p["name"] == "mode"][0]
    check(unc["uncertaintyInMilliseconds"] >= 300000,
          "the reply admits the door has not moved yet")
    V.alexa(directive("Alexa.ModeController", "SetMode", tok, {"mode": V.MODE_OPEN},
                      instance=V.MODE_INSTANCE))
    check(queued() == ["door open"], "asking twice queues once")
    V.alexa(directive("Alexa.ModeController", "SetMode", tok, {"mode": V.MODE_CLOSED},
                      instance=V.MODE_INSTANCE))
    check(queued() == ["door close"], "close withdraws an undelivered open: one intent, the last")

    r = V.alexa(directive("Alexa.ModeController", "SetMode", "forged", {"mode": V.MODE_OPEN}))
    check(r["event"]["header"]["name"] == "ErrorResponse"
          and r["event"]["payload"]["type"] == "INVALID_AUTHORIZATION_CREDENTIAL",
          "a forged token is refused")
    check(queued() == ["door close"], "and queues nothing")
    r = V.alexa(directive("Alexa.PowerController", "TurnOn", tok))
    check(r["event"]["payload"]["type"] == "INVALID_DIRECTIVE", "anything else is refused")
    r = V.alexa(directive("Alexa.ModeController", "SetMode", tok, {"mode": "Position.Ajar"}))
    check(r["event"]["header"]["name"] == "ErrorResponse", "an unknown mode is refused")

    os.environ["PETDOOR_VOICE_USERS"] = ""
    check(not V.allowed("jacob@example.org"), "with the list empty, nobody may speak")
    os.environ["PETDOOR_VOICE_USERS"] = "someone-else@example.org"
    r = V.alexa(directive("Alexa.ModeController", "SetMode", tok, {"mode": V.MODE_OPEN}))
    check(r["event"]["header"]["name"] == "ErrorResponse",
          "taking a person off PETDOOR_VOICE_USERS withdraws them on the next request")
    check(queued() == ["door close"], "and their command queues nothing")
    os.environ["PETDOOR_VOICE_USERS"] = "Jacob@Example.org, other@example.org"
    r = V.alexa(directive("Alexa", "ReportState", tok))
    check(r["event"]["header"]["name"] == "StateReport", "the list is case-insensitive")

    with srv.db() as conn:
        conn.execute("UPDATE devices SET last_seen=?", (int(time.time()) - 7200,))
    r = V.alexa(directive("Alexa", "ReportState", tok))
    conn_ = [p for p in r["context"]["properties"] if p["name"] == "connectivity"][0]
    check(conn_["value"]["value"] == "UNREACHABLE", "a door silent for two hours is unreachable")


# ------------------------------------------------------------------ Alexa custom + timers
def test_custom_and_timers():
    reset()
    tok = link()["access_token"]
    now = int(time.time())
    r = V.ask(custom("CloseIntent", tok), now)
    check(queued() == ["door close"], "'ask Pet Door to close' queues now")
    check("manual" in speech(r) and "five minutes" in speech(r),
          "and says it is manual and not instant")
    r = V.ask(custom("AutoIntent", tok), now)
    check(queued() == ["door auto"], "'go back to automatic' queues `door auto`")

    reset()
    tok = link()["access_token"]
    r = V.ask(custom("CloseIntent", tok, delay="PT30M"), now)
    ts = V.pending_timers()
    check(len(ts) == 1 and ts[0]["action"] == "close" and ts[0]["due"] == now + 1800,
          "'close in 30 minutes' is a timer, 30 minutes out")
    check(queued() == [], "and nothing is queued yet")
    check("30 minutes" in speech(r), f"it says the delay back: {speech(r)!r}")
    check(V.fire_due(now + 1799) == [], "nothing fires early")
    done = V.fire_due(now + 1800)
    check(len(done) == 1 and queued() == ["door close"], "it fires at its time, through the queue")
    check(V.fire_due(now + 1900) == [], "and only once")

    reset()
    tok = link()["access_token"]
    V.ask(custom("OpenIntent", tok, delay="PT10M"), now)
    done = V.fire_due(now + 600 + V.TIMER_LATE_S + 60)
    check(done and done[0][2].startswith("dropped") and queued() == [],
          "a timer found far too late (server down) is dropped, not run")

    reset()
    tok = link()["access_token"]
    r = V.ask(custom("OpenIntent", tok, time="07:00"), now)
    ts = V.pending_timers()
    import datetime as dt
    when = dt.datetime.fromtimestamp(ts[0]["due"], V.tz()) if ts else None
    check(when and (when.hour, when.minute) == (7, 0) and 0 < ts[0]["due"] - now <= 86400,
          "'open at 7 am' is the next 7:00, within a day")
    r = V.ask(custom("OpenIntent", tok, time="MO"), now)
    check("Sorry" in speech(r) and len(V.pending_timers()) == 1,
          "'in the morning' is refused rather than guessed")
    r = V.ask(custom("OpenIntent", tok, delay="P30D"), now)
    check("week" in speech(r), "a timer more than a week out is refused")
    r = V.ask(custom("OpenIntent", tok, delay="PT10S"), now)
    check("too soon" in speech(r), "a timer under a minute is refused")
    r = V.ask(custom("TimersIntent", tok), now)
    check("open at 7:00 AM" in speech(r), f"timers are listed: {speech(r)!r}")
    r = V.ask(custom("CancelTimersIntent", tok), now)
    check(V.pending_timers() == [] and "Cancelled 1" in speech(r), "cancel clears them")

    # A timer must not outlive its owner's standing.
    V.ask(custom("OpenIntent", tok, delay="PT10M"), now)
    os.environ["PETDOOR_VOICE_USERS"] = "someone-else@example.org"
    done = V.fire_due(now + 600)
    check(done and done[0][2].startswith("refused") and queued() == [],
          "a timer whose owner was taken off the list is refused when it falls due")
    os.environ["PETDOOR_VOICE_USERS"] = "jacob@example.org,a@x"
    V.ask(custom("OpenIntent", tok, delay="PT10M"), now)
    lid = V.resolve(tok, "alexa")[0]["id"]
    V.revoke(lid)
    check(V.pending_timers() == [], "revoking a person's last link cancels their timers")
    check(V.fire_due(now + 600) == [] and queued() == [], "and nothing fires")
    tok = link()["access_token"]

    # The timer belongs to the LINK: revoking Alexa cancels Alexa's timers even
    # while the same person still has Google linked.
    link("google")
    V.ask(custom("CloseIntent", tok, delay="PT10M"), now)
    V.revoke(V.resolve(tok, "alexa")[0]["id"])
    check(V.pending_timers() == [],
          "revoking one platform's link cancels its timers despite another link")
    V.ask(custom("CloseIntent", tok, delay="PT10M"), now)
    check(V.pending_timers() == [], "and the revoked token can set no more")
    tok = link()["access_token"]
    V.ask(custom("CloseIntent", tok, delay="PT10M"), now)
    tok = link()["access_token"]                       # re-link the same platform
    check(V.pending_timers() == [], "re-linking cancels the old link's timers")
    V.add_timer("open", now + 600, "jacob@example.org", "the command line", now)
    done = V.fire_due(now + 600)
    check(done and done[0][2].startswith("refused") and queued() == [],
          "a timer with no link fails closed")
    reset()
    tok = link()["access_token"]

    r = V.ask(custom("StatusIntent", tok), now)
    check("closed" in speech(r) and "collar" in speech(r), f"status: {speech(r)!r}")
    r = V.ask(custom("OpenIntent", "forged"), now)
    check(r["response"].get("card", {}).get("type") == "LinkAccount" and queued() == [],
          "an unlinked custom request gets a link card and moves nothing")

    check(V.parse_duration("PT1H30M") == 5400 and V.parse_duration("P1D") == 86400
          and V.parse_duration("PT") is None and V.parse_duration("P1W") is None,
          "durations parse as Alexa sends them, and nothing else")
    due, why = V.resolve_due("07:00", "2000-01-01", now)
    check(due is None, "a date in the past is refused")

    model = json.load(open(os.path.join(LAMBDA_DIR, "interaction-model.json")))
    names = {i["name"] for i in model["interactionModel"]["languageModel"]["intents"]}
    check(set(V.INTENTS) <= names, "every intent the server answers is in the model")
    check({n for n in names if not n.startswith("AMAZON.")} == set(V.INTENTS),
          "and the model defines nothing the server ignores")
    for i in model["interactionModel"]["languageModel"]["intents"]:
        for s in i.get("slots", []):
            check(" " not in s["name"], f"slot names have no spaces ({s['name']})")


# ------------------------------------------------------------------ Google
def test_google():
    reset()
    tok = link("google")["access_token"]
    lk, _ = V.resolve(tok, "google")
    r = V.google({"requestId": "1", "inputs": [{"intent": "action.devices.SYNC"}]}, lk)
    dev = r["payload"]["devices"][0]
    check(dev["type"] == "action.devices.types.PETDOOR"
          and dev["traits"] == ["action.devices.traits.OpenClose"], "SYNC offers a pet door")
    check(r["payload"]["agentUserId"] == lk["agent_user"], "with the link's own agent id")
    r = V.google({"requestId": "2", "inputs": [{"intent": "action.devices.QUERY"}]}, lk)
    check(r["payload"]["devices"]["petdoor"]["openPercent"] == 0, "QUERY reads closed")
    ex = {"requestId": "3", "inputs": [{"intent": "action.devices.EXECUTE", "payload": {
        "commands": [{"devices": [{"id": "petdoor"}], "execution": [
            {"command": "action.devices.commands.OpenClose", "params": {"openPercent": 100}}]}]}}]}
    r = V.google(ex, lk)
    check(r["payload"]["commands"][0]["status"] == "PENDING" and queued() == ["door open"],
          "EXECUTE open queues `door open` and answers PENDING, not SUCCESS")
    ex["inputs"][0]["payload"]["commands"][0]["execution"][0]["command"] = \
        "action.devices.commands.OnOff"
    r = V.google(ex, lk)
    check(r["payload"]["commands"][0]["status"] == "ERROR", "any other command is refused")
    V.google({"requestId": "4", "inputs": [{"intent": "action.devices.DISCONNECT"}]}, lk)
    check(V.resolve(tok, "google")[0] is None, "unlinking in the Home app revokes the link here")


# ------------------------------------------------------------------ over HTTP
def test_http():
    reset()
    s = srv.Server(("127.0.0.1", 0), srv.Handler)
    port = s.server_address[1]
    threading.Thread(target=s.serve_forever, daemon=True).start()
    srv.Handler.log_message = lambda *a: None

    def req(method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode()

    q = urllib.parse.urlencode({"response_type": "code", "client_id": "alexa-petdoor",
                                "redirect_uri": ALEXA_RETURN, "state": "abc&def"})
    st, hd, _ = req("GET", "/oauth/authorize?" + q)
    check(st == 302 and hd["Location"].startswith("/api/voice/link?p="),
          "authorize hands the request on in one parameter")
    check("&" not in hd["Location"], "with no `&` for the sign-in to cut off")
    loc = hd["Location"]
    st, _, _ = req("GET", loc)
    check(st == 401, "the consent page refuses anybody the proxy did not name")
    who = {"X-Auth-Request-Email": "jacob@example.org", "Host": "door.example"}
    st, _, page = req("GET", loc, headers=who)
    check(st == 200 and "manual control" in page and "Amazon Alexa" in page,
          "the consent page names the platform and what a link may do")
    nonce = page.split('name="nonce" value="')[1].split('"')[0]
    form = urllib.parse.urlencode({"client_id": "alexa-petdoor", "redirect_uri": ALEXA_RETURN,
                                   "state": "abc&def", "response_type": "code",
                                   "nonce": nonce, "decision": "allow"})
    fh = dict(who, **{"Content-Type": "application/x-www-form-urlencoded"})
    st, _, _ = req("POST", "/api/voice/link", form, dict(fh, Origin="https://evil.example"))
    check(st == 403, "a cross-origin consent post is refused")
    st, hd, _ = req("POST", "/api/voice/link", form, dict(fh, Origin="null"))
    check(st == 303 and hd["Location"].startswith(ALEXA_RETURN + "?code="),
          "approving redirects to Amazon's exact address with a code")
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(hd["Location"]).query)["code"][0]
    check(urllib.parse.parse_qs(urllib.parse.urlsplit(hd["Location"]).query)["state"][0]
          == "abc&def", "and Amazon's state comes back intact")
    tf = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code,
                                 "redirect_uri": ALEXA_RETURN})
    st, _, body = req("POST", "/oauth/token", tf, {
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": "Basic " + base64.b64encode(b"alexa-petdoor:a-secret").decode()})
    check(st == 200 and "access_token" in body, "the token route trades the code")
    tok = json.loads(body)["access_token"]
    st, _, body = req("POST", "/api/voice/alexa",
                      json.dumps(directive("Alexa.ModeController", "SetMode", tok,
                                           {"mode": V.MODE_OPEN})),
                      {"Content-Type": "application/json"})
    check(st == 200 and json.loads(body)["event"]["header"]["name"] == "Response"
          and queued() == ["door open"], "a directive over HTTP opens the door, via the queue")
    V.add_timer("close", int(time.time()) + 600, "jacob@example.org", "Alexa")
    st, _, body = req("GET", "/api/events")
    check(st == 200 and [t["action"] for t in json.loads(body)["timers"]] == ["close"],
          "/api/events carries the timers still waiting")
    st, _, _ = req("POST", "/api/voice/google", "{}", {"Authorization": "Bearer forged"})
    check(st == 401, "Google with a forged token is 401")

    os.environ["PETDOOR_VOICE"] = ""
    for m, p in (("GET", "/oauth/authorize"), ("GET", "/api/voice/link"),
                 ("POST", "/oauth/token"), ("POST", "/api/voice/alexa"),
                 ("POST", "/api/voice/google"), ("POST", "/api/voice/link")):
        st, _, _ = req(m, p, "" if m == "POST" else None)
        check(st == 404, f"with PETDOOR_VOICE unset, {m} {p} is 404")
    os.environ["PETDOOR_VOICE"] = "1"
    s.shutdown()


# ------------------------------------------------------------------ the Lambda
def test_lambda():
    sys.path.insert(0, LAMBDA_DIR)
    import lambda_function as L
    check(L.target("https://door.example") == "https://door.example/api/voice/alexa",
          "the relay posts to the server's Alexa route")
    check(L.target("http://door.example") is None, "plain http is refused")
    check(L.target("https://door.example/elsewhere") is None, "a path is refused")
    r = L.unreachable({"directive": {"header": {"correlationToken": "c"},
                                     "endpoint": {"endpointId": "petdoor"}}}, "x")
    check(r["event"]["payload"]["type"] == "BRIDGE_UNREACHABLE"
          and r["event"]["header"]["correlationToken"] == "c", "a failure is an Alexa error")
    r = L.unreachable({"request": {"type": "IntentRequest"}}, "x")
    check("outputSpeech" in r["response"], "and for a question, a sentence")


for t in (test_oauth, test_alexa_smart_home, test_custom_and_timers, test_google,
          test_http, test_lambda):
    t()

print(f"voice: {CHECKS - FAILS}/{CHECKS} checks passed")
sys.exit(1 if FAILS else 0)
