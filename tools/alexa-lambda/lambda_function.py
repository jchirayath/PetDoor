"""The Alexa skill's Lambda: relay each request to the PetDoor log server, unchanged.

Amazon delivers a Smart Home skill's directives to an AWS Lambda function and
to nothing else, so this is the shortest thing that can be one. It decides
nothing and holds no secret: the person's access token travels inside the
request, and the log server checks it (tools/logserver/petdoor_voice.py).

BOTH HALVES OF THE SKILL come here: a smart-home directive ("open the pet
door") and a custom-skill request ("ask Pet Door to close in 30 minutes"). The
server tells them apart by shape. Only the failure answer differs, because
each half has its own way of saying "unreachable".

ONE SETTING: PETDOOR_URL, the log server's public https address, in the
function's environment. Plain http is refused, since the request carries a
token, and a redirect is never followed, because a 307 would re-send that
token to wherever it pointed.

LOGGING: one line per request on stdout, which is what Lambda sends to
CloudWatch. It names the request's KIND and what became of it, never the token
and never the body: a relay that fails says nothing to the person speaking
except "cannot reach its server", so this line is the only place the reason
survives. It used to log nothing at all.

Python 3.12 runtime, standard library only. Handler:
lambda_function.lambda_handler. docs/VOICE.md has the setup.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

TIMEOUT_S = 7          # Alexa waits 8 seconds for the whole answer
PATH = "/api/voice/alexa"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def target(url=None):
    """The fulfillment URL, or None when PETDOOR_URL is not a bare https origin."""
    u = (url if url is not None else os.environ.get("PETDOOR_URL", "")).strip().rstrip("/")
    p = urllib.parse.urlsplit(u)
    if p.scheme != "https" or not p.hostname or p.path not in ("", "/"):
        return None
    return u + PATH


def kind(event):
    """What was asked, without anything that identifies who asked it."""
    event = event or {}
    h = (event.get("directive") or {}).get("header") or {}
    if h:
        return f"{h.get('namespace', '?')}.{h.get('name', '?')}"
    r = event.get("request") or {}
    if isinstance(r, dict) and r:
        intent = (r.get("intent") or {}).get("name")
        return r.get("type", "?") + (f":{intent}" if intent else "")
    return "unrecognised"


def log(event, outcome, started):
    # print, not logging: Lambda captures stdout per invocation with no setup,
    # and a handler configured before the runtime's own would be dropped.
    print(f"petdoor-relay {kind(event)} -> {outcome} "
          f"({int((time.monotonic() - started) * 1000)} ms)", flush=True)


def unreachable(event, why):
    if isinstance((event or {}).get("request"), dict) and "directive" not in event:
        return {"version": "1.0", "response": {
            "outputSpeech": {"type": "PlainText",
                             "text": "Pet Door cannot reach its server right now."},
            "shouldEndSession": True}}
    d = (event or {}).get("directive") or {}
    h = d.get("header") or {}
    ev = {"header": {"namespace": "Alexa", "name": "ErrorResponse", "payloadVersion": "3",
                     "messageId": str(uuid.uuid4())},
          "payload": {"type": "BRIDGE_UNREACHABLE", "message": why[:200]}}
    if h.get("correlationToken"):
        ev["header"]["correlationToken"] = h["correlationToken"]
    eid = (d.get("endpoint") or {}).get("endpointId")
    if eid:
        ev["endpoint"] = {"endpointId": eid}
    return {"event": ev}


def lambda_handler(event, context=None, opener=None):
    started = time.monotonic()
    url = target()
    if url is None:
        why = "PETDOOR_URL is not set to an https address"
        log(event, f"FAILED: {why}", started)
        return unreachable(event, why)
    req = urllib.request.Request(url, data=json.dumps(event).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "petdoor-alexa-relay"})
    try:
        with (opener or _OPENER).open(req, timeout=TIMEOUT_S) as r:
            answer = json.loads(r.read(1 << 20))
            log(event, f"ok {r.status}", started)
            return answer
    except urllib.error.HTTPError as e:
        why = f"the server answered {e.code}"
    except (urllib.error.URLError, OSError, ValueError) as e:
        # The exception's class and its text: "timed out" and "Name or service
        # not known" are the two that matter, and the class alone hides which.
        why = f"the server could not be reached: {type(e).__name__}: {str(e)[:120]}"
    log(event, f"FAILED: {why}", started)
    return unreachable(event, why)
