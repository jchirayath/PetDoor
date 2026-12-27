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

Python 3.12 runtime, standard library only. Handler:
lambda_function.lambda_handler. docs/VOICE.md has the setup.
"""
import json
import os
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
    url = target()
    if url is None:
        return unreachable(event, "PETDOOR_URL is not set to an https address")
    req = urllib.request.Request(url, data=json.dumps(event).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "petdoor-alexa-relay"})
    try:
        with (opener or _OPENER).open(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read(1 << 20))
    except urllib.error.HTTPError as e:
        return unreachable(event, f"the server answered {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return unreachable(event, f"the server could not be reached: {type(e).__name__}")
