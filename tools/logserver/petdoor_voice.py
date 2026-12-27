"""Alexa and Google Home for the pet door: open, close, back to automatic,
and the same three at a time or after a delay.

    "Alexa, open the pet door."                      smart home, both platforms
    "Hey Google, close the pet door."
    "Alexa, ask Pet Door to close in 30 minutes."    Alexa's custom model
    "Alexa, ask Pet Door to open at 7 am."
    "Alexa, ask Pet Door to go back to automatic."
    "Alexa, ask Pet Door what is scheduled."  / "...to cancel the timers."
    "Alexa, ask Pet Door if the door is open."

OFF unless PETDOOR_VOICE is set, and with it unset every route here answers
404: an install that never turned this on has no new surface at all.

A VOICE IS A THIRD WAY TO THE ONE COMMAND PATH. Every spoken command becomes a
`door open`, `door close` or `door auto` line through the server's own
queue_command(), exactly as a dashboard button does, and it is delivered in the
signed reply to the door's next upload. Nothing new reaches the door, nothing in
the house is opened to the internet, and the firmware cannot tell a spoken
command from a press. That also fixes what a voice command MEANS:

  * `door open` / `door close` put the door under MANUAL control (invariant 24):
    the collar stops moving it until `door auto`. That is the dashboard's
    meaning too, and it is why "back to automatic" is offered beside them.
  * Nothing acts at once. The door calls in at most every five minutes, so a
    command, and a timer that has fallen due, takes effect within about that.
    Alexa is told the request was accepted, with a wide uncertainty, never that
    the door has moved.

ACCOUNT LINKING. This server is the OAuth 2.0 authorization server both
platforms link through (authorization-code grant). The consent page,
/api/voice/link, sits behind the same sign-in as the dashboard, and a link belongs
to the person the proxy named when they approved it. Tokens are stored as
SHA-256 digests only. PETDOOR_VOICE_USERS is the list of people who may link,
required, and asked again on every request and when a timer fires, so removing
somebody from it withdraws their voice at once. A link ends after
PETDOOR_VOICE_LINK_DAYS.

TIMERS live in this server, not in the door and not in the assistant: neither
platform's smart-home grammar carries a time, and the door has no queue of
its own. A timer that falls due is queued exactly like a spoken command. A
timer more than TIMER_LATE_S late (the server was down) is dropped, never run,
because a door that opens hours after it was asked to is a door doing
something nobody asked for now.

Everything is configured by environment, like the rest of the server:

  PETDOOR_VOICE=1                    turn it on
  PETDOOR_ALEXA_CLIENT_ID / _SECRET  the pair typed into the Alexa console
  PETDOOR_ALEXA_VENDOR_ID            Alexa developer console, Settings
  PETDOOR_GOOGLE_CLIENT_ID / _SECRET the pair typed into the Google console
  PETDOOR_GOOGLE_PROJECT_ID          Google Home Developer Console project id
  PETDOOR_VOICE_USERS                REQUIRED: comma-separated emails who may link
  PETDOOR_VOICE_LINK_DAYS            default 180, 1 to 365
  PETDOOR_VOICE_NAME                 what the assistants call it; "Pet door"
  PETDOOR_VOICE_DEVICE               which door, when more than one is known
  PETDOOR_TZ                         IANA zone for "at 7 am"; else the server's

docs/VOICE.md is the design and the setup.
"""
import base64
import binascii
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

_S = None            # the server module, bound at start (see bind())


def bind(server_module):
    """Give this module the server's db(), queue_command() and notify_command().

    The server is a script, imported as __main__, so this cannot import it by
    name without loading a second copy with a second set of globals."""
    global _S
    _S = server_module
    init_tables()


def init_tables():
    with _S.db() as conn:
        conn.executescript("""
        -- One account link per person per platform. `who` is the email the
        -- sign-in proxy named when they approved it. `refresh` is a digest.
        CREATE TABLE IF NOT EXISTS voice_links (
            id         TEXT PRIMARY KEY,
            who        TEXT NOT NULL,
            client     TEXT NOT NULL,
            created    INTEGER NOT NULL,
            refresh    TEXT NOT NULL,
            agent_user TEXT NOT NULL
        );
        -- Access tokens, as digests, each an hour long.
        CREATE TABLE IF NOT EXISTS voice_tokens (
            digest TEXT PRIMARY KEY,
            link   TEXT NOT NULL,
            exp    INTEGER NOT NULL
        );
        -- "Close in 30 minutes." Fired once, or cancelled, or dropped as late.
        CREATE TABLE IF NOT EXISTS timers (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            device    TEXT NOT NULL,
            action    TEXT NOT NULL,
            due       INTEGER NOT NULL,
            created   INTEGER NOT NULL,
            who       TEXT,
            via       TEXT,
            fired     INTEGER,
            cancelled INTEGER,
            result    TEXT
        );
        CREATE INDEX IF NOT EXISTS timers_due ON timers(due);
        -- Everything Alexa and Google asked for, were told, or were refused,
        -- so a voice action is never just a line in a container's stderr.
        -- The door cannot tell a spoken command from a dashboard button, so
        -- this is the only place the difference exists. Pruned to VOICE_LOG_KEEP.
        CREATE TABLE IF NOT EXISTS voice_log (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            at       INTEGER NOT NULL,
            platform TEXT NOT NULL,
            kind     TEXT NOT NULL,
            who      TEXT,
            detail   TEXT NOT NULL,
            ok       INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS voice_log_at ON voice_log(at);
        """)
        # The link that set each timer. A timer is that LINK's authority, not
        # merely its person's: revoking a compromised Alexa link must take its
        # timers with it even while the same person still has Google linked.
        cols = [r[1] for r in conn.execute("PRAGMA table_info(timers)")]
        if "link" not in cols:
            conn.execute("ALTER TABLE timers ADD COLUMN link TEXT")
        # Amazon's tokens for sending this person's Alexa a ChangeReport when
        # the door moves. Only ever filled by an AcceptGrant, and only when
        # PETDOOR_ALEXA_EVENTS_CLIENT_ID is set. These are Amazon's credentials
        # to Amazon's API, not ours, so they are stored as given: a digest
        # could not be sent back.
        cols = [r[1] for r in conn.execute("PRAGMA table_info(voice_links)")]
        for col, kind in (("evt_refresh", "TEXT"), ("evt_access", "TEXT"),
                          ("evt_exp", "INTEGER")):
            if col not in cols:
                conn.execute(f"ALTER TABLE voice_links ADD COLUMN {col} {kind}")


# ------------------------------------------------------------------ settings
def _env(name, default=""):
    return os.environ.get(name, default).strip()


def enabled():
    return _env("PETDOOR_VOICE").lower() in ("1", "true", "yes", "on")


CLIENTS = {"alexa": "Amazon Alexa", "google": "Google Home"}


def client_credentials(client):
    up = client.upper()
    cid = _env(f"PETDOOR_{up}_CLIENT_ID")
    secret = _env(f"PETDOOR_{up}_CLIENT_SECRET")
    return (cid, secret) if cid and secret else (None, None)


def client_for_id(client_id):
    for name in CLIENTS:
        cid, _ = client_credentials(name)
        if cid and hmac.compare_digest(str(client_id or ""), cid):
            return name
    return None


_VENDOR = re.compile(r"[A-Za-z0-9_-]{1,64}")


def redirect_uris(client):
    """The exact return addresses `client` may use, or () when its id is unset.

    Nothing else is ever redirected to: a return address we did not choose is
    exactly where an authorization code would leak."""
    if client == "alexa":
        vid = _env("PETDOOR_ALEXA_VENDOR_ID")
        if not _VENDOR.fullmatch(vid):
            return ()
        return tuple(f"https://{h}/api/skill/link/{vid}"
                     for h in ("pitangui.amazon.com", "layla.amazon.com",
                               "alexa.amazon.co.jp"))
    if client == "google":
        pid = _env("PETDOOR_GOOGLE_PROJECT_ID")
        if not _VENDOR.fullmatch(pid):
            return ()
        return tuple(f"https://{h}/r/{pid}"
                     for h in ("oauth-redirect.googleusercontent.com",
                               "oauth-redirect-sandbox.googleusercontent.com"))
    return ()


def allowed(who):
    """May this person speak to the door? Asked on EVERY request, not at link.

    REQUIRED, not optional: with PETDOOR_VOICE_USERS empty nobody may link or
    speak. The consent page believes the sign-in proxy's X-Auth-Request-Email,
    and on an installation whose proxy does not strip and set that header
    (Caddy here does; a basic-auth nginx does not) anyone past the proxy could
    claim any name. A list means that claim still has to be a name somebody
    chose to trust with the door."""
    who = str(who or "").strip().lower()
    if not who:
        return False
    names = [n.strip().lower() for n in _env("PETDOOR_VOICE_USERS").split(",") if n.strip()]
    return who in names


LINK_DAYS = 180


def link_days():
    try:
        n = int(_env("PETDOOR_VOICE_LINK_DAYS") or LINK_DAYS)
    except ValueError:
        n = LINK_DAYS
    return min(max(n, 1), 365)


def door_name():
    return _env("PETDOOR_VOICE_NAME") or "Pet door"


def target_device():
    """Which door a voice speaks to: the named one, else the only one known."""
    named = _env("PETDOOR_VOICE_DEVICE")
    if named:
        return named[:32]
    with _S.db() as conn:
        known = [r["device"] for r in conn.execute("SELECT device FROM devices")]
    return known[0] if len(known) == 1 else None


def tz():
    name = _env("PETDOOR_TZ")
    if name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:                               # noqa: BLE001
            pass
    return dt.datetime.now().astimezone().tzinfo


def _log(msg):
    # The server's own line format (log_line), so voice lines interleave with
    # the request log rather than carrying a locale-dependent %b of their own.
    if _S is not None and hasattr(_S, "log_line"):
        _S.log_line(f"VOICE {msg}")
    else:
        sys.stderr.write(f"VOICE {msg}\n")


# Where a voice action came from. Stored in commands.source and
# voice_log.platform, and the dashboard colours each one differently.
#   alexa        the Smart Home half: "Alexa, close the pet door", the Alexa
#                app's device tile, or an Alexa routine. Amazon does not say
#                which, so neither can we.
#   alexa-skill  the custom half: "Alexa, ask Pet Door to ..."
#   alexa-timer  a timer set through the skill, firing
#   google       Google Home
#   dashboard    a person on the dashboard, acting on voice timers
#   server       the server itself, about the voice side (unknown token, ...)
SOURCES = {"alexa": "Alexa", "alexa-skill": "the Pet Door skill on Alexa",
           "alexa-timer": "a timer set through Alexa", "google": "Google Home",
           "dashboard": "the dashboard", "server": "the server"}
VOICE_LOG_KEEP = 5000
# Rows nobody authenticated for (a forged token, an unlinked speaker) are
# capped separately: anyone on the internet can make them, and they must not
# be able to push a real person's history out of the log.
VOICE_LOG_ANON_KEEP = 200
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _clean(text, n):
    """One printable line: a request cannot forge a log line, or a column."""
    return _CTRL.sub(" ", str(text if text is not None else ""))[:n]


def record(platform, kind, detail, who=None, ok=True, now=None):
    """One line in the voice activity log, and the same line on stderr.

    `kind` is one of: command, timer, query, link, report, refused."""
    now = int(now or time.time())
    detail = _clean(detail, 300)
    who = _clean(who, 120) or None
    _log(f"[{platform}] {kind}{'' if ok else ' (FAILED)'}: {detail}"
         + (f" ({who})" if who else ""))
    try:
        with _S.db() as conn:
            cur = conn.execute("INSERT INTO voice_log(at,platform,kind,who,detail,ok) "
                               "VALUES(?,?,?,?,?,?)",
                               (now, platform, kind, who, detail, 1 if ok else 0))
            if who is None:
                conn.execute("DELETE FROM voice_log WHERE who IS NULL AND id NOT IN "
                             "(SELECT id FROM voice_log WHERE who IS NULL "
                             "ORDER BY id DESC LIMIT ?)", (VOICE_LOG_ANON_KEEP,))
            elif cur.lastrowid and cur.lastrowid % 100 == 0:
                conn.execute("DELETE FROM voice_log WHERE who IS NOT NULL AND id NOT IN "
                             "(SELECT id FROM voice_log WHERE who IS NOT NULL "
                             "ORDER BY id DESC LIMIT ?)", (VOICE_LOG_KEEP,))
    except Exception as exc:                            # noqa: BLE001
        # The log must never be the reason a door does not open.
        _log(f"could not record that: {exc}")


def recent_activity(limit=80):
    if _S is None:
        return []
    # Anonymous refusals get at most a quarter of the view, so a burst of
    # forged requests cannot hide what a real person did.
    q = "SELECT id,at,platform,kind,who,detail,ok FROM voice_log WHERE who IS {} NULL " \
        "ORDER BY id DESC LIMIT ?"
    with _S.db() as conn:
        rows = [dict(r) for r in conn.execute(q.format("NOT"), (int(limit),))]
        rows += [dict(r) for r in conn.execute(q.format(""), (max(int(limit) // 4, 1),))]
    rows.sort(key=lambda r: r["id"], reverse=True)
    return rows[:int(limit)]


# ------------------------------------------------------------------ the door
ACTIONS = {"open": "door open", "close": "door close", "auto": "door auto"}

# How long without an upload before the door is reported unreachable. The idle
# heartbeat is 30 minutes; two missed is a door that is not there.
OFFLINE_AFTER_S = 3600


def _status_fields(text):
    out = {}
    for tok in str(text or "").split():
        k, eq, v = tok.partition("=")
        if eq:
            out[k] = v
    return out


def door_state(now=None):
    """What the door last said about itself, and how old that is."""
    now = int(now or time.time())
    dev = target_device()
    if dev is None:
        return {"device": None, "online": False, "position": None}
    with _S.db() as conn:
        row = conn.execute("SELECT status,last_seen FROM devices WHERE device=?",
                           (dev,)).fetchone()
        pend = [r["command"] for r in conn.execute(
            "SELECT command FROM commands WHERE device=? AND delivered IS NULL "
            "AND command LIKE 'door %' ORDER BY id", (dev,))]
    if row is None:
        return {"device": dev, "online": False, "position": None, "pending": pend}
    f = _status_fields(row["status"])
    age = now - int(row["last_seen"] or 0)
    pos = f.get("door")
    return {"device": dev, "online": age <= OFFLINE_AFTER_S, "age_s": max(age, 0),
            "position": pos if pos in ("OPEN", "CLOSED") else None,
            "manual": f.get("ovr") not in (None, "0"),
            "locked": f.get("locked") == "1",
            "pending": pend}


def offline_message(st):
    return (f"the door has not checked in for {spoken_delay(st.get('age_s') or 0)}, "
            "so nothing was sent")


def act(action, who, source, now=None):
    """Queue `door open|close|auto` for the door. Returns (ok, message).

    `source` is a key of SOURCES; it is stored with the command, so the
    dashboard can show that Alexa asked rather than a button.

    An undelivered command in the OTHER direction is withdrawn first: "open",
    then "no, close it" is one intent, the second, and sending both would drive
    the door twice for nothing.

    Refused outright while the door is offline. A queued command waits for the
    door's next upload, however far away that is, and "Alexa, open the pet
    door" must not quietly come true three days later when the WiFi returns.
    The dashboard still queues for an offline door; it shows the queue, and a
    voice gives no such view."""
    cmd = ACTIONS.get(action)
    if cmd is None:
        return False, f"'{action}' is not something a voice can ask"
    dev = target_device()
    if dev is None:
        record(source, "refused", f"{cmd}: no door is known", who, False, now)
        return False, "no door, or more than one, so set PETDOOR_VOICE_DEVICE"
    st = door_state(now)
    if not st.get("online"):
        why = offline_message(st)
        record(source, "refused", f"{cmd}: {why}", who, False, now)
        return False, why
    with _S.db() as conn:
        dropped = conn.execute(
            "DELETE FROM commands WHERE device=? AND delivered IS NULL "
            "AND command IN ('door open','door close','door auto') AND command<>?",
            (dev, cmd)).rowcount
        dup = conn.execute("SELECT id FROM commands WHERE device=? AND command=? "
                           "AND delivered IS NULL", (dev, cmd)).fetchone()
    if dup:
        record(source, "command", f"{cmd}: already waiting for {dev}", who, True, now)
        return True, "already waiting"
    ok, msg = _S.queue_command(dev, cmd, source, who)
    record(source, "command" if ok else "refused",
           f"{cmd} -> {msg}" + (f" (withdrew {dropped} undelivered opposite)"
                                if dropped else ""), who, ok, now)
    if ok:
        _S.notify_command(dev, cmd, who, SOURCES.get(source, source))
    return ok, msg


# ------------------------------------------------------------------ timers
TIMER_MIN_S = 60
TIMER_MAX_S = 7 * 86400
TIMERS_MAX = 20
TIMER_LATE_S = 900
TIMER_EVERY_S = 15


def add_timer(action, due, who, via, now=None, link_id=None):
    """Schedule `action` for epoch `due`. Returns (ok, message)."""
    now = int(now or time.time())
    if action not in ACTIONS:
        return False, f"'{action}' cannot be scheduled"
    dev = target_device()
    if dev is None:
        return False, "no door to schedule for"
    if due - now < TIMER_MIN_S - 1:
        return False, "that is too soon; ask for it now instead"
    if due - now > TIMER_MAX_S:
        return False, "a timer can be at most a week ahead"
    with _S.db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM timers WHERE device=? AND fired IS NULL "
                         "AND cancelled IS NULL", (dev,)).fetchone()[0]
        if n >= TIMERS_MAX:
            return False, f"there are already {n} timers waiting"
        conn.execute("INSERT INTO timers(device,action,due,created,who,via,link) "
                     "VALUES(?,?,?,?,?,?,?)", (dev, action, int(due), now, who, via, link_id))
    record("alexa-skill" if via == "Alexa" else "server", "timer",
           f"{ACTIONS[action]} scheduled for "
           f"{dt.datetime.fromtimestamp(due, tz()).strftime('%a %d %b %H:%M')}", who, True, now)
    return True, "scheduled"


def pending_timers(device=None):
    device = device or target_device()
    with _S.db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id,device,action,due,who,via FROM timers WHERE device=? "
            "AND fired IS NULL AND cancelled IS NULL ORDER BY due", (device,))]


def all_pending_timers():
    if _S is None:      # as recent_activity(): the events page must not 500
        return []
    with _S.db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id,device,action,due,who,via FROM timers WHERE fired IS NULL "
            "AND cancelled IS NULL ORDER BY due")]


def cancel_timers(who, now=None, platform="alexa-skill", timer_id=None):
    """Cancel every waiting timer, or one. Returns how many were cancelled."""
    now = int(now or time.time())
    dev = target_device()
    sql = ("UPDATE timers SET cancelled=?, result=? WHERE device=? "
           "AND fired IS NULL AND cancelled IS NULL")
    args = [now, f"cancelled by {who} from {SOURCES.get(platform, platform)}", dev]
    if timer_id is not None:
        sql += " AND id=?"
        args.append(int(timer_id))
    with _S.db() as conn:
        n = conn.execute(sql, args).rowcount
    record(platform, "timer", f"cancelled {n} timer{'' if n == 1 else 's'}"
           + (f" (#{timer_id})" if timer_id is not None else ""), who, True, now)
    return n


def fire_due(now=None):
    """Queue every timer that has fallen due. Returns what was done, for tests."""
    now = int(now or time.time())
    done = []
    with _S.db() as conn:
        due = [dict(r) for r in conn.execute(
            "SELECT * FROM timers WHERE fired IS NULL AND cancelled IS NULL "
            "AND due<=? ORDER BY due", (now,))]
    for t in due:
        # Claimed before acting, so two sweeps can never both fire one timer.
        with _S.db() as conn:
            claimed = conn.execute("UPDATE timers SET fired=? WHERE id=? AND fired IS NULL "
                                   "AND cancelled IS NULL", (now, t["id"])).rowcount
        if not claimed:
            continue
        if now - t["due"] > TIMER_LATE_S:
            result = f"dropped: {(now - t['due']) // 60} min late"
            record("alexa-timer", "refused", f"{ACTIONS[t['action']]}: {result}",
                   t["who"], False, now)
        elif not may_still_act(t["who"], t.get("link"), now):
            # Asked again when it falls due, not only when it was set: a timer
            # must not outlive the standing of the person who set it.
            result = "refused: its owner is no longer allowed or no longer linked"
            record("alexa-timer", "refused", f"{ACTIONS[t['action']]}: {result}",
                   t["who"], False, now)
        else:
            ok, msg = act(t["action"], t["who"], "alexa-timer", now)
            result = msg if ok else f"refused: {msg}"
        with _S.db() as conn:
            conn.execute("UPDATE timers SET result=? WHERE id=?", (result, t["id"]))
        done.append((t["id"], t["action"], result))
    return done


def may_still_act(who, link_id, now=None):
    """Is `who` still allowed, and is the link that set this timer still live?

    Fails CLOSED: a timer with no link is refused. Every timer is set by a
    voice, through a link; one without is a row nothing vouches for."""
    now = now or time.time()
    if not allowed(who) or not link_id:
        return False
    with _S.db() as conn:
        row = conn.execute("SELECT created FROM voice_links WHERE id=? AND who=?",
                           (link_id, who)).fetchone()
    return row is not None and not _link_expired(row, now)


def timer_loop():
    while True:
        time.sleep(TIMER_EVERY_S)
        try:
            fire_due()
        except Exception as exc:                        # noqa: BLE001
            _log(f"timer error (continuing): {exc}")


def start():
    """Start the timer thread. Called by the server's main() when enabled."""
    threading.Thread(target=timer_loop, daemon=True).start()


# ------------------------------------------------------------------ spoken times
_DUR = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def parse_duration(text):
    """Seconds in an ISO-8601 duration as Alexa sends it ("PT30M"), or None."""
    m = _DUR.match(str(text or "").strip().upper())
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = (int(g or 0) for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def resolve_due(time_text, date_text=None, now=None):
    """(epoch, None) for "07:00" (and an optional "2026-12-26"), or (None, why).

    No date means the next time the clock reads that: later today, else
    tomorrow. Alexa's vaguer values ("MO" for morning) are refused rather than
    guessed, because a guessed time is when the door opens."""
    zone = tz()
    now_dt = dt.datetime.fromtimestamp(now or time.time(), zone)
    m = _TIME.match(str(time_text or "").strip())
    if not m:
        return None, "say a time, like seven a m, or a delay, like in thirty minutes"
    hh, mm = int(m.group(1)), int(m.group(2))
    if hh > 23 or mm > 59:
        return None, "that is not a time of day"
    if date_text:
        dm = _DATE.match(str(date_text).strip())
        if not dm:
            return None, "say a particular day, like tomorrow, or Saturday"
        try:
            day = dt.date(int(dm.group(1)), int(dm.group(2)), int(dm.group(3)))
        except ValueError:
            return None, "that is not a date"
        when = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=zone)
        if when <= now_dt:
            return None, "that time has already passed"
        return int(when.timestamp()), None
    when = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if when <= now_dt:
        when += dt.timedelta(days=1)
        when = when.replace(hour=hh, minute=mm)     # across a DST change
    return int(when.timestamp()), None


def spoken_time(epoch, now=None):
    """"at 7:00 AM today", "at 6:30 PM tomorrow", "at 9:15 AM on Saturday"."""
    zone = tz()
    when = dt.datetime.fromtimestamp(epoch, zone)
    today = dt.datetime.fromtimestamp(now or time.time(), zone).date()
    clock = when.strftime("%I:%M %p").lstrip("0")
    gap = (when.date() - today).days
    day = {0: "today", 1: "tomorrow"}.get(gap, "on " + when.strftime("%A"))
    return f"at {clock} {day}"


def spoken_delay(seconds):
    seconds = int(seconds)
    parts = []
    for unit, n in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= n:
            parts.append(f"{seconds // n} {unit}{'' if seconds // n == 1 else 's'}")
            seconds %= n
    return " and ".join(parts) or "less than a minute"


# ------------------------------------------------------------------ OAuth
STATE_MAX = 2048          # Amazon's state has been measured at ~1,100 characters
QUERY_MAX = 4096
CODE_TTL_S = 300
CODES_MAX = 32
ACCESS_TTL_S = 3600
NONCE_TTL_S = 600
_CODES = {}
_CODES_LOCK = threading.Lock()
_NONCE_KEY = secrets.token_bytes(32)


def _digest(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def authorize_request(params):
    """(ctx, None) for a request we will show the consent page for, or
    (None, why). A `why` is shown as an error page and NEVER redirected."""
    if params.get("response_type") != "code":
        return None, "only the authorization-code grant is offered"
    client = client_for_id(params.get("client_id"))
    if client is None:
        return None, "that client id is not one this server knows"
    uri = str(params.get("redirect_uri") or "")
    if uri not in redirect_uris(client):
        return None, f"that return address is not the one configured for {CLIENTS[client]}"
    state = str(params.get("state") or "")
    if len(state) > STATE_MAX:
        return None, "the state parameter is too long"
    return {"client": client, "redirect_uri": uri, "state": state}, None


def _mac(*parts):
    return hmac.new(_NONCE_KEY, "\x1f".join(parts).encode(), hashlib.sha256).hexdigest()


def consent_nonce(who, ctx, now=None):
    exp = str(int((now or time.time()) + NONCE_TTL_S))
    return exp + "." + _mac(who, ctx["client"], ctx["redirect_uri"], ctx["state"], exp)


def nonce_ok(nonce, who, ctx, now=None):
    exp, _, mac = str(nonce or "").partition(".")
    if not exp.isdigit() or int(exp) < (now or time.time()):
        return False
    return hmac.compare_digest(mac, _mac(who, ctx["client"], ctx["redirect_uri"],
                                         ctx["state"], exp))


def issue_code(who, ctx, now=None):
    now = now or time.time()
    code = secrets.token_urlsafe(32)
    with _CODES_LOCK:
        for k in [k for k, v in _CODES.items() if v["exp"] < now]:
            del _CODES[k]
        while len(_CODES) >= CODES_MAX:
            del _CODES[min(_CODES, key=lambda k: _CODES[k]["exp"])]
        _CODES[_digest(code)] = {"who": who, "client": ctx["client"],
                                 "redirect_uri": ctx["redirect_uri"],
                                 "exp": now + CODE_TTL_S}
    return code


def _take_code(code, now):
    with _CODES_LOCK:
        rec = _CODES.pop(_digest(code), None)          # single use, even if refused
    return rec if rec is not None and rec["exp"] >= now else None


def _client_auth(form, basic):
    cid, secret = form.get("client_id"), form.get("client_secret")
    if basic and basic.startswith("Basic "):
        try:
            raw = base64.b64decode(basic[6:].strip(), validate=True).decode()
            u, _, p = raw.partition(":")
            cid, secret = urllib.parse.unquote_plus(u), urllib.parse.unquote_plus(p)
        except (ValueError, UnicodeDecodeError):
            return None
    client = client_for_id(cid)
    if client is None:
        return None
    _, want = client_credentials(client)
    return client if want and hmac.compare_digest(str(secret or ""), want) else None


def _issue_access(conn, link_id, now):
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM voice_tokens WHERE exp<?", (int(now),))
    conn.execute("INSERT INTO voice_tokens(digest,link,exp) VALUES(?,?,?)",
                 (_digest(token), link_id, int(now + ACCESS_TTL_S)))
    return token


def _link_expired(link, now):
    return now - int(link["created"]) > link_days() * 86400


def exchange(form, basic=None, now=None):
    """POST /oauth/token -> (status, JSON body), per RFC 6749 section 5."""
    now = now or time.time()
    client = _client_auth(form, basic)
    if client is None:
        return 401, {"error": "invalid_client"}
    grant = form.get("grant_type")
    if grant == "authorization_code":
        rec = _take_code(form.get("code") or "", now)
        if (rec is None or rec["client"] != client
                or rec["redirect_uri"] != (form.get("redirect_uri") or "")):
            return 400, {"error": "invalid_grant"}
        refresh = secrets.token_urlsafe(32)
        lid = secrets.token_hex(8)
        with _S.db() as conn:
            # One link per person per platform: a re-link replaces the old one.
            for old in conn.execute("SELECT id FROM voice_links WHERE who=? AND client=?",
                                    (rec["who"], client)).fetchall():
                conn.execute("DELETE FROM voice_tokens WHERE link=?", (old["id"],))
                conn.execute("DELETE FROM voice_links WHERE id=?", (old["id"],))
                # Re-linking ends the old link, and its timers end with it, as
                # on revoke. Carrying them over would hand an old link's
                # authority to a new one nobody was shown it on.
                conn.execute("UPDATE timers SET cancelled=?, result=? WHERE link=? AND "
                             "fired IS NULL AND cancelled IS NULL",
                             (int(now), "cancelled: link replaced", old["id"]))
            conn.execute("INSERT INTO voice_links(id,who,client,created,refresh,agent_user) "
                         "VALUES(?,?,?,?,?,?)", (lid, rec["who"], client, int(now),
                                                 _digest(refresh), secrets.token_hex(16)))
            access = _issue_access(conn, lid, now)
        record("alexa" if client == "alexa" else "google", "link",
               f"{CLIENTS[client]} linked (link {lid})", rec["who"], True, now)
        mail_link(f"{CLIENTS[client]} can now open and close your pet door", rec["who"], lid,
                  "Somebody approved this on the consent page. From now on, a voice on "
                  "that account can open and close the door, and set timers to.")
        return 200, {"token_type": "Bearer", "access_token": access,
                     "expires_in": ACCESS_TTL_S, "refresh_token": refresh}
    if grant == "refresh_token":
        want = _digest(form.get("refresh_token") or "")
        with _S.db() as conn:
            link = conn.execute("SELECT * FROM voice_links WHERE client=? AND refresh=?",
                                (client, want)).fetchone()
            if link is None or _link_expired(link, now):
                return 400, {"error": "invalid_grant"}
            access = _issue_access(conn, link["id"], now)
        # Not rotated: a rotated refresh token lost to one timeout is a link
        # the person has to make again for no reason they can see.
        return 200, {"token_type": "Bearer", "access_token": access,
                     "expires_in": ACCESS_TTL_S}
    return 400, {"error": "unsupported_grant_type"}


def resolve(token, client, now=None):
    """(link dict, None) for a live access token, or (None, "expired"|"invalid")."""
    now = now or time.time()
    if not token:
        return None, "invalid"
    with _S.db() as conn:
        row = conn.execute(
            "SELECT l.*, t.exp AS exp FROM voice_tokens t JOIN voice_links l ON l.id=t.link "
            "WHERE t.digest=? AND l.client=?", (_digest(token), client)).fetchone()
    if row is None or _link_expired(row, now):
        return None, "invalid"
    if row["exp"] < now:
        return None, "expired"
    return dict(row), None


def revoke(link_id, why="revoked"):
    with _S.db() as conn:
        row = conn.execute("SELECT who,client FROM voice_links WHERE id=?",
                           (link_id,)).fetchone()
        conn.execute("DELETE FROM voice_tokens WHERE link=?", (link_id,))
        n = conn.execute("DELETE FROM voice_links WHERE id=?", (link_id,)).rowcount
        # The link's timers go with it, whatever other links the person has.
        # fire_due() asks again anyway; this makes the cancellation visible in
        # --timers rather than a refusal that only appears when it falls due.
        conn.execute("UPDATE timers SET cancelled=?, result=? WHERE link=? AND "
                     "fired IS NULL AND cancelled IS NULL",
                     (int(time.time()), "cancelled: link revoked", link_id))
    if n:
        mail_link(f"{CLIENTS.get(row['client'], row['client'])} was unlinked from your "
                  "pet door", row["who"], link_id,
                  f"The link was ended: {why}. Its timers were cancelled with it.")
        record("alexa" if row["client"] == "alexa" else "google", "link",
               f"{CLIENTS.get(row['client'], row['client'])} unlinked: {why} "
               f"(link {link_id})", row["who"], True)
    return bool(n)


def mail_link(title, who, link_id, lede):
    """A link is a new way to open the door, so it is news, today: mailed.

    Unlinking too, so a link ended by somebody else is not a silent loss."""
    if not getattr(_S, "NOTIFY_TO", ""):
        return
    try:
        ok, why = _S.send_notification(
            title, title=title, lede=lede,
            rows=[("account", who), ("link", link_id),
                  ("when", dt.datetime.now(tz()).strftime("%Y-%m-%d %H:%M %Z"))],
            note="If this was not you: petdoor-logserver.py --voice-revoke "
                 f"{link_id}, and take the address off PETDOOR_VOICE_USERS.",
            accent="door")
        if not ok:
            _log(f"link mail failed: {why}")
    except Exception as exc:                            # noqa: BLE001
        _log(f"link mail failed: {exc}")


def listing():
    with _S.db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id,who,client,created FROM voice_links ORDER BY created")]


def pack(query):
    return base64.urlsafe_b64encode(query.encode()).rstrip(b"=").decode("ascii")


def unpack(token):
    t = str(token or "")
    if not t or len(t) > QUERY_MAX * 2 or not re.fullmatch(r"[A-Za-z0-9_-]+", t):
        return None
    try:
        return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4)).decode("utf-8")
    except (binascii.Error, ValueError):
        return None


def with_query(uri, **params):
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    return uri + ("&" if "?" in uri else "?") + q


# ------------------------------------------------------------------ Alexa: smart home
ENDPOINT_ID = "petdoor"
MODE_INSTANCE = "PetDoor.Position"
MODE_OPEN, MODE_CLOSED = "Position.Open", "Position.Closed"


def _iso(t=None):
    t = t or dt.datetime.now(dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _header(namespace, name, correlation=None):
    h = {"namespace": namespace, "name": name, "payloadVersion": "3",
         "messageId": str(uuid.uuid4())}
    if correlation:
        h["correlationToken"] = correlation
    return h


def _labels(*names, asset=None):
    out = [{"@type": "text", "value": {"text": n, "locale": "en-US"}} for n in names]
    if asset:
        out.insert(0, {"@type": "asset", "value": {"assetId": asset}})
    return {"friendlyNames": out}


def alexa_endpoint():
    """The one endpoint: a door with a two-position mode Alexa can open and close.

    ModeController with semantics, not PowerController, so the words are "open"
    and "close" rather than "turn on". Category DOOR rather than GARAGE_DOOR,
    which Alexa treats as a security device with its own PIN rules."""
    mode = {
        "type": "AlexaInterface", "interface": "Alexa.ModeController", "version": "3",
        "instance": MODE_INSTANCE,
        # Proactive only when this server can actually send ChangeReports. A
        # device that claims it reports and never does goes stale in the app.
        "properties": {"supported": [{"name": "mode"}],
                       "proactivelyReported": events_credentials() is not None,
                       "retrievable": True},
        "capabilityResources": _labels("Position", "Door", asset="Alexa.Setting.Opening"),
        "configuration": {"ordered": False, "supportedModes": [
            {"value": MODE_OPEN, "modeResources": _labels("Open", asset="Alexa.Value.Open")},
            {"value": MODE_CLOSED, "modeResources": _labels("Closed", asset="Alexa.Value.Close")},
        ]},
        "semantics": {
            "actionMappings": [
                {"@type": "ActionsToDirective", "actions": ["Alexa.Actions.Open"],
                 "directive": {"name": "SetMode", "payload": {"mode": MODE_OPEN}}},
                {"@type": "ActionsToDirective", "actions": ["Alexa.Actions.Close"],
                 "directive": {"name": "SetMode", "payload": {"mode": MODE_CLOSED}}},
            ],
            "stateMappings": [
                {"@type": "StatesToValue", "states": ["Alexa.States.Open"], "value": MODE_OPEN},
                {"@type": "StatesToValue", "states": ["Alexa.States.Closed"], "value": MODE_CLOSED},
            ],
        },
    }
    health = {"type": "AlexaInterface", "interface": "Alexa.EndpointHealth", "version": "3",
              "properties": {"supported": [{"name": "connectivity"}],
                             "proactivelyReported": False, "retrievable": True}}
    return {"endpointId": ENDPOINT_ID, "manufacturerName": "PetDoor",
            "friendlyName": door_name(),
            "description": "Pet door, through the PetDoor log server",
            "displayCategories": ["DOOR"],
            "capabilities": [{"type": "AlexaInterface", "interface": "Alexa", "version": "3"},
                             mode, health]}


def _prop(namespace, name, value, uncertainty_ms, instance=None):
    p = {"namespace": namespace, "name": name, "value": value, "timeOfSample": _iso(),
         "uncertaintyInMilliseconds": int(uncertainty_ms)}
    if instance:
        p["instance"] = instance
    return p


def alexa_properties(st, want=None):
    """Context properties. `want` is what was just asked, reported with five
    minutes' uncertainty: accepted, not yet done."""
    out = [_prop("Alexa.EndpointHealth", "connectivity",
                 {"value": "OK" if st.get("online") else "UNREACHABLE"}, 0)]
    if want:
        out.append(_prop("Alexa.ModeController", "mode", want, 300000, MODE_INSTANCE))
    elif st.get("position"):
        out.append(_prop("Alexa.ModeController", "mode",
                         MODE_OPEN if st["position"] == "OPEN" else MODE_CLOSED,
                         (st.get("age_s") or 0) * 1000, MODE_INSTANCE))
    return out


def alexa_error(kind, message, correlation=None, endpoint_id=None):
    ev = {"header": _header("Alexa", "ErrorResponse", correlation),
          "payload": {"type": kind, "message": str(message)[:400]}}
    if endpoint_id:
        ev["endpoint"] = {"endpointId": endpoint_id}
    return {"event": ev}


def alexa_token_of(directive):
    ep = directive.get("endpoint") or {}
    pl = directive.get("payload") or {}
    for scope in (ep.get("scope"), pl.get("scope"), pl.get("grantee")):
        if isinstance(scope, dict) and scope.get("token"):
            return str(scope["token"])
    return ""


def is_custom(body):
    return isinstance(body, dict) and isinstance(body.get("request"), dict) \
        and "directive" not in body


def custom_token_of(body):
    for user in (((body.get("context") or {}).get("System") or {}).get("user"),
                 (body.get("session") or {}).get("user")):
        if isinstance(user, dict) and user.get("accessToken"):
            return str(user["accessToken"])
    return ""


def alexa(body, now=None):
    """One request from the Lambda -> one answer. Both halves of the skill."""
    if is_custom(body):
        return ask(body, now)
    d = (body or {}).get("directive") if isinstance(body, dict) else None
    if not isinstance(d, dict):
        return alexa_error("INVALID_DIRECTIVE", "not an Alexa directive")
    h = d.get("header") or {}
    ns, name, corr = h.get("namespace"), h.get("name"), h.get("correlationToken")
    eid = (d.get("endpoint") or {}).get("endpointId")
    link, why = resolve(alexa_token_of(d), "alexa", now)
    if link is None:
        record("server", "refused", f"Alexa {_clean(ns, 40)}.{_clean(name, 40)}: "
               f"{why} token", None, False, now)
        return alexa_error("EXPIRED_AUTHORIZATION_CREDENTIAL" if why == "expired"
                           else "INVALID_AUTHORIZATION_CREDENTIAL",
                           "this link is not valid; link the skill again", corr, eid)
    who = link["who"]
    if not allowed(who):
        record("alexa", "refused", f"{ns}.{name}: no longer on PETDOOR_VOICE_USERS",
               who, False, now)
        return alexa_error("INVALID_AUTHORIZATION_CREDENTIAL",
                           f"{who} may no longer use the pet door", corr, eid)
    if ns == "Alexa.Discovery" and name == "Discover":
        record("alexa", "query", "discovered the door", who, True, now)
        return {"event": {"header": _header("Alexa.Discovery", "Discover.Response"),
                          "payload": {"endpoints": [alexa_endpoint()]}}}
    if ns == "Alexa.Authorization" and name == "AcceptGrant":
        return accept_grant(d, link, now)
    if eid != ENDPOINT_ID:
        record("alexa", "refused", f"{ns}.{name} for unknown device {eid}", who, False, now)
        return alexa_error("NO_SUCH_ENDPOINT", "there is no such device", corr, eid)
    st = door_state(now)
    if ns == "Alexa" and name == "ReportState":
        record("alexa", "query", "asked for the door's state: "
               + (("offline, " + offline_message(st).split(",")[0]) if not st.get("online")
                  else (st.get("position") or "position unknown")), who, True, now)
        return {"event": {"header": _header("Alexa", "StateReport", corr),
                          "endpoint": {"endpointId": eid}, "payload": {}},
                "context": {"properties": alexa_properties(st)}}
    if ns == "Alexa.ModeController" and name == "SetMode" \
            and h.get("instance") in (None, MODE_INSTANCE):
        mode = (d.get("payload") or {}).get("mode")
        action = {MODE_OPEN: "open", MODE_CLOSED: "close"}.get(mode)
        if action is None:
            record("alexa", "refused", f"SetMode {mode}: not a position", who, False, now)
            return alexa_error("INVALID_VALUE", f"{mode} is not a position", corr, eid)
        if st.get("device") is None:
            record("alexa", "refused", "SetMode: no door is known", who, False, now)
            return alexa_error("ENDPOINT_UNREACHABLE", "no door is known", corr, eid)
        ok, msg = act(action, who, "alexa", now)
        if not ok:
            # Offline is ENDPOINT_UNREACHABLE, which Alexa speaks as "not
            # responding": the honest answer, since nothing was sent.
            return alexa_error("ENDPOINT_UNREACHABLE" if not st.get("online")
                               else "INTERNAL_ERROR", msg, corr, eid)
        return {"event": {"header": _header("Alexa", "Response", corr),
                          "endpoint": {"endpointId": eid}, "payload": {}},
                "context": {"properties": alexa_properties(st, want=mode)}}
    record("alexa", "refused", f"{ns}.{name}: not something the door does", who, False, now)
    return alexa_error("INVALID_DIRECTIVE", f"{ns}.{name} is not something the door does",
                       corr, eid)


# ------------------------------------------------------------------ Alexa: change reports
# When the door moves, Alexa is told, rather than waiting to be asked. That is
# what makes the door usable as a ROUTINE TRIGGER ("when the pet door closes,
# turn on the porch light") and keeps the Alexa app's tile honest.
#
# Needs the skill's "Send Alexa Events" permission. Amazon then shows a second
# client id and secret on the skill's Permissions page, distinct from the
# account-linking pair, and sends an AcceptGrant with each new link: a code
# that buys a refresh token for that person's event gateway.
LWA_TOKEN_URL = "https://api.amazon.com/auth/o2/token"
EVENTS_URL = "https://api.amazonalexa.com/v3/events"
REPORT_RECENT_S = 900     # a move this soon after a command was that command's


def events_credentials():
    cid = _env("PETDOOR_ALEXA_EVENTS_CLIENT_ID")
    sec = _env("PETDOOR_ALEXA_EVENTS_CLIENT_SECRET")
    return (cid, sec) if cid and sec else None


def events_url():
    # North America by default; Europe is api.eu.amazonalexa.com and the Far
    # East api.fe.amazonalexa.com, by the region the skill's ARN lives in.
    return _env("PETDOOR_ALEXA_EVENTS_URL") or EVENTS_URL


def _https_post(url, body, headers):
    """POST and return (status, parsed JSON or {}). Replaced in tests."""
    if not url.startswith("https://"):
        return 0, {"error": "refusing a non-https URL"}
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:      # noqa: S310
            raw = r.read(65536)
            code = r.status
    except urllib.error.HTTPError as e:
        raw, code = e.read(65536), e.code
    except Exception as e:                                    # noqa: BLE001
        return 0, {"error": f"{type(e).__name__}: {e}"}
    try:
        return code, json.loads(raw or b"{}")
    except ValueError:
        return code, {}


HTTP_POST = _https_post


def _lwa(form):
    creds = events_credentials()
    form = dict(form, client_id=creds[0], client_secret=creds[1])
    return HTTP_POST(LWA_TOKEN_URL, urllib.parse.urlencode(form).encode(),
                     {"Content-Type": "application/x-www-form-urlencoded"})


def accept_grant(d, link, now=None):
    """Alexa.Authorization AcceptGrant: swap Amazon's code for event tokens."""
    now = int(now or time.time())
    ok_reply = {"event": {"header": _header("Alexa.Authorization", "AcceptGrant.Response"),
                          "payload": {}}}
    if events_credentials() is None:
        record("alexa", "link", "Alexa offered state reports; not configured, so the "
               "door is only ever asked", link["who"], True, now)
        return ok_reply
    code = (((d.get("payload") or {}).get("grant")) or {}).get("code") or ""
    st, body = _lwa({"grant_type": "authorization_code", "code": code})
    if st != 200 or not body.get("refresh_token"):
        record("alexa", "link", f"state reports NOT set up: Amazon answered {st} "
               f"{body.get('error', '')}".strip(), link["who"], False, now)
        # Per Amazon's contract: a grant we cannot use is a failed link, which
        # the person sees, rather than a link that silently never reports.
        return {"event": {"header": _header("Alexa.Authorization", "ErrorResponse"),
                          "payload": {"type": "ACCEPT_GRANT_FAILED",
                                      "message": "the door could not get Alexa's event "
                                                 "permission"}}}
    with _S.db() as conn:
        conn.execute("UPDATE voice_links SET evt_refresh=?, evt_access=?, evt_exp=? "
                     "WHERE id=?", (body["refresh_token"], body.get("access_token"),
                                    now + int(body.get("expires_in") or 0), link["id"]))
    record("alexa", "link", "Alexa will be told when the door moves", link["who"], True, now)
    return ok_reply


def _events_token(link, now):
    if link["evt_access"] and (link["evt_exp"] or 0) > now + 60:
        return link["evt_access"]
    st, body = _lwa({"grant_type": "refresh_token", "refresh_token": link["evt_refresh"]})
    if st != 200 or not body.get("access_token"):
        if st in (400, 401):
            # The person disabled the skill, or Amazon withdrew the grant.
            with _S.db() as conn:
                conn.execute("UPDATE voice_links SET evt_refresh=NULL, evt_access=NULL, "
                             "evt_exp=NULL WHERE id=?", (link["id"],))
        record("alexa", "report", f"could not renew Amazon's event token: {st} "
               f"{body.get('error', '')}".strip(), link["who"], False, now)
        return None
    with _S.db() as conn:
        conn.execute("UPDATE voice_links SET evt_access=?, evt_exp=? WHERE id=?",
                     (body["access_token"], now + int(body.get("expires_in") or 3600),
                      link["id"]))
    return body["access_token"]


def _cause(device, now):
    """Why the door moved, in Amazon's words, from the last door command."""
    with _S.db() as conn:
        row = conn.execute("SELECT source FROM commands WHERE device=? AND command LIKE "
                           "'door %' AND delivered>=? ORDER BY delivered DESC LIMIT 1",
                           (device, now - REPORT_RECENT_S)).fetchone()
    src = row["source"] if row else None
    if src in ("alexa", "alexa-skill", "google"):
        return "VOICE_INTERACTION"
    if src == "alexa-timer":
        return "RULE_TRIGGER"
    if src in ("dashboard", "cli"):
        return "APP_INTERACTION"
    return "PHYSICAL_INTERACTION"     # the collar, or a hand


def change_report(token, position, cause, back=False):
    """`back`: what changed is that the door is reachable again, not where it is."""
    conn_prop = _prop("Alexa.EndpointHealth", "connectivity", {"value": "OK"}, 0)
    mode = [_prop("Alexa.ModeController", "mode",
                  MODE_OPEN if position == "OPEN" else MODE_CLOSED, 0, MODE_INSTANCE)] \
        if position in ("OPEN", "CLOSED") else []
    if back or not mode:
        changed, context = [conn_prop], mode
    else:
        changed, context = mode, [conn_prop]
    return {"event": {"header": _header("Alexa", "ChangeReport"),
                      "endpoint": {"scope": {"type": "BearerToken", "token": token},
                                   "endpointId": ENDPOINT_ID},
                      "payload": {"change": {"cause": {"type": cause},
                                             "properties": changed}}},
            "context": {"properties": context}}


def report_change(position, cause, now=None, back=False):
    """Send one ChangeReport to every Alexa link that granted events."""
    now = int(now or time.time())
    with _S.db() as conn:
        links = [dict(r) for r in conn.execute(
            "SELECT * FROM voice_links WHERE client='alexa' AND evt_refresh IS NOT NULL")]
    sent = 0
    for link in links:
        if not allowed(link["who"]) or _link_expired(link, now):
            continue
        tok = _events_token(link, now)
        if tok is None:
            continue
        st, body = HTTP_POST(events_url(), json.dumps(
            change_report(tok, position, cause, back)).encode(),
            {"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
        what = "door back online" if back or not position else f"door {position.lower()}"
        if st == 202:
            sent += 1
            record("alexa", "report", f"told Alexa: {what} ({cause.lower()})",
                   link["who"], True, now)
        else:
            if st == 403:
                with _S.db() as conn:
                    conn.execute("UPDATE voice_links SET evt_refresh=NULL, evt_access=NULL, "
                                 "evt_exp=NULL WHERE id=?", (link["id"],))
            record("alexa", "report", f"Alexa refused '{what}': {st} "
                   f"{(body.get('payload') or {}).get('code') or body.get('error') or ''}"
                   .strip(), link["who"], False, now)
    return sent


REPORT_ASYNC = True


def on_upload(device, old_status, old_seen, new_status, now=None):
    """Called by the server after every upload. Reports a move, or a return.

    Off the upload's own thread: Amazon being slow must never slow the door's
    channel, which is how every command, voice or not, reaches it."""
    if _S is None or not enabled() or events_credentials() is None:
        return False
    if device != target_device():
        return False
    now = int(now or time.time())
    old = _status_fields(old_status).get("door")
    new = _status_fields(new_status).get("door")
    was_away = old_seen is None or now - int(old_seen) > OFFLINE_AFTER_S
    moved = new in ("OPEN", "CLOSED") and new != old
    if not moved and not was_away:
        return False
    cause = _cause(device, now) if moved else "PERIODIC_POLL"
    pos = new if new in ("OPEN", "CLOSED") else None
    back = not moved
    if REPORT_ASYNC:
        threading.Thread(target=_report_safely, args=(pos, cause, back), daemon=True).start()
    else:
        report_change(pos, cause, now, back)
    return True


def _report_safely(pos, cause, back):
    try:
        report_change(pos, cause, back=back)
    except Exception as exc:                            # noqa: BLE001
        _log(f"change report failed: {type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ Alexa: custom model
INTENTS = ("OpenIntent", "CloseIntent", "AutoIntent", "StatusIntent",
           "TimersIntent", "CancelTimersIntent")
HELP = ("You can ask Pet Door to open or close, now, in thirty minutes, or at a time "
        "like seven a m; to go back to automatic; whether the door is open; what is "
        "scheduled; or to cancel the timers.")
LINK_CARD = ("To use Pet Door, link your account in the Alexa app. "
             "I have sent a card there.")


def say(text, end=True, card=None, reprompt=None):
    """Plain speech, never SSML."""
    r = {"outputSpeech": {"type": "PlainText", "text": str(text)[:7000]},
         "shouldEndSession": bool(end)}
    if card:
        r["card"] = card
    if reprompt:
        r["reprompt"] = {"outputSpeech": {"type": "PlainText", "text": reprompt}}
    return {"version": "1.0", "response": r}


def _slot(intent, name):
    s = ((intent or {}).get("slots") or {}).get(name) or {}
    return str(s.get("value") or "").strip()


_VERB = {"open": "open", "close": "close", "auto": "go back to automatic"}


def _now_phrase(action, st):
    if action == "auto":
        return ("OK, the pet door goes back to automatic when it next checks in, "
                "within about five minutes. The collar decides again after that.")
    pos = st.get("position")
    if pos == ("OPEN" if action == "open" else "CLOSED") and not st.get("pending"):
        lead = f"The pet door already reads {pos.lower()}. I have asked it to stay that way"
    else:
        lead = f"OK, I have asked the pet door to {action}"
    return (f"{lead}. It acts when it next checks in, within about five minutes, and "
            "stays under manual control until you ask for automatic.")


def _door_intent(action, intent, who, now, link_id=None):
    delay = _slot(intent, "delay")
    clock = _slot(intent, "time")
    day = _slot(intent, "date")
    st = door_state(now)
    if not delay and not clock and not day:
        if st.get("device") is None:
            return say("I cannot tell which pet door to use. The server knows no door yet.")
        if not st.get("online"):
            act(action, who, "alexa-skill", now)        # refused, and recorded
            return say(f"The pet door has not checked in for "
                       f"{spoken_delay(st.get('age_s') or 0)}, so I have not sent that. "
                       "It would only happen whenever the door came back. If you want "
                       "it queued anyway, use the dashboard.")
        ok, msg = act(action, who, "alexa-skill", now)
        return say(_now_phrase(action, st) if ok else f"Sorry, that was refused: {msg}.")
    now = int(now or time.time())
    if delay:
        secs = parse_duration(delay)
        if secs is None:
            return say("Sorry, I did not catch how long. Try: in thirty minutes.")
        due = now + secs
        when = f"in {spoken_delay(secs)}, {spoken_time(due, now)}"
    else:
        due, why = resolve_due(clock, day or None, now)
        if due is None:
            return say(f"Sorry, {why}.")
        when = spoken_time(due, now)
    ok, msg = add_timer(action, due, who, "Alexa", now, link_id=link_id)
    if not ok:
        record("alexa-skill", "refused", f"timer for {ACTIONS[action]}: {msg}", who, False, now)
        return say(f"Sorry, {msg}.")
    warn = ""
    if st.get("device") is not None and not st.get("online"):
        warn = (f" The door has not checked in for {spoken_delay(st.get('age_s') or 0)},"
                " though. If it is still away then, the timer will not run.")
    return say(f"OK, the pet door will {_VERB[action]} {when}, within about five minutes "
               "of that." + warn)


def status_phrase(now=None):
    st = door_state(now)
    if st.get("device") is None:
        return "The server has not heard from a pet door yet."
    if not st.get("online"):
        return (f"The pet door has not checked in for {spoken_delay(st.get('age_s') or 0)}, "
                "so I do not know.")
    pos = st.get("position")
    out = [f"The pet door is {pos.lower()}." if pos else
           "The pet door does not know whether it is open or closed."]
    if st.get("locked"):
        out.append("It is locked, so the collar cannot open it.")
    if st.get("manual"):
        out.append("It is under manual control.")
    elif pos:
        out.append("The collar is in charge.")
    if st.get("pending"):
        out.append(f"It has not yet collected: {', '.join(st['pending'])}.")
    return " ".join(out)


def timers_phrase(now=None):
    ts = pending_timers()
    if not ts:
        return "Nothing is scheduled for the pet door."
    items = [f"{_VERB[t['action']]} {spoken_time(t['due'], now)}" for t in ts[:5]]
    more = f", and {len(ts) - 5} more" if len(ts) > 5 else ""
    return (f"{len(ts)} scheduled: " if len(ts) > 1 else "Scheduled: ") \
        + "; ".join(items) + more + "."


def ask(body, now=None):
    req = (body or {}).get("request") or {}
    kind = req.get("type")
    if kind == "SessionEndedRequest":
        return {"version": "1.0", "response": {}}
    link, _why = resolve(custom_token_of(body), "alexa", now)
    if link is None:
        record("server", "refused", f"Pet Door skill {_clean(kind, 40)}: not linked ({_why})",
               None, False, now)
        return say(LINK_CARD, card={"type": "LinkAccount"})
    who = link["who"]
    if not allowed(who):
        record("alexa-skill", "refused", "no longer on PETDOOR_VOICE_USERS", who, False, now)
        return say("This account may no longer use the pet door.")
    if kind == "LaunchRequest":
        return say("Pet Door. What should the door do?", end=False,
                   reprompt="For example: close in thirty minutes.")
    if kind != "IntentRequest":
        return say(HELP)
    intent = req.get("intent") or {}
    name = intent.get("name")
    if name in ("OpenIntent", "CloseIntent", "AutoIntent"):
        return _door_intent({"OpenIntent": "open", "CloseIntent": "close",
                             "AutoIntent": "auto"}[name], intent, who, now, link["id"])
    if name == "StatusIntent":
        text = status_phrase(now)
        record("alexa-skill", "query", f"asked if the door is open: \"{text}\"", who, True, now)
        return say(text)
    if name == "TimersIntent":
        text = timers_phrase(now)
        record("alexa-skill", "query", f"asked what is scheduled: \"{text}\"", who, True, now)
        return say(text)
    if name == "CancelTimersIntent":
        n = cancel_timers(who, now, "alexa-skill")
        return say("There were no timers to cancel." if not n else
                   f"Cancelled {n} timer{'' if n == 1 else 's'}. Anything already sent "
                   "to the door still happens.")
    if name in ("AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.NavigateHomeIntent"):
        return say("Goodbye.")
    return say(HELP)


# ------------------------------------------------------------------ Google
def google(body, link, now=None):
    """One Google smart-home intent, for an already-resolved link."""
    rid = str((body or {}).get("requestId") or "")
    inputs = (body or {}).get("inputs") or [{}]
    intent = (inputs[0] or {}).get("intent")
    who = link["who"]
    if intent == "action.devices.SYNC":
        record("google", "query", "synced the device list", who, True, now)
        return {"requestId": rid, "payload": {
            "agentUserId": link["agent_user"],
            "devices": [{
                "id": ENDPOINT_ID, "type": "action.devices.types.PETDOOR",
                "traits": ["action.devices.traits.OpenClose"],
                "name": {"name": door_name(), "defaultNames": ["Pet door"],
                         "nicknames": [door_name()]},
                "willReportState": False,
                "attributes": {"discreteOnlyOpenClose": True},
                "deviceInfo": {"manufacturer": "PetDoor", "model": "PetDoor"},
            }]}}
    st = door_state(now)
    if intent == "action.devices.QUERY":
        record("google", "query", "asked for the door's state: "
               + ("offline" if not st.get("online") else (st.get("position") or "unknown")),
               who, True, now)
        if not st.get("online"):
            state = {"online": False, "status": "OFFLINE"}
        else:
            state = {"online": True, "status": "SUCCESS"}
            if st.get("position"):
                state["openPercent"] = 100 if st["position"] == "OPEN" else 0
        return {"requestId": rid, "payload": {"devices": {ENDPOINT_ID: state}}}
    if intent == "action.devices.EXECUTE":
        results = []
        for c in (inputs[0].get("payload") or {}).get("commands") or []:
            ids = [d.get("id") for d in c.get("devices") or []]
            for ex in c.get("execution") or []:
                if ENDPOINT_ID not in ids:
                    results.append({"ids": ids, "status": "ERROR",
                                    "errorCode": "deviceNotFound"})
                    continue
                if ex.get("command") != "action.devices.commands.OpenClose":
                    results.append({"ids": ids, "status": "ERROR",
                                    "errorCode": "functionNotSupported"})
                    continue
                try:
                    pct = float((ex.get("params") or {}).get("openPercent"))
                except (TypeError, ValueError):
                    results.append({"ids": ids, "status": "ERROR",
                                    "errorCode": "valueOutOfRange"})
                    continue
                action = "open" if pct > 0 else "close"
                if st.get("device") is None:
                    record("google", "refused", f"{ACTIONS[action]}: no door is known",
                           who, False, now)
                    results.append({"ids": ids, "status": "OFFLINE",
                                    "errorCode": "deviceOffline"})
                    continue
                ok, msg = act(action, who, "google", now)
                if not ok and not st.get("online"):
                    # Google speaks deviceOffline as "it is offline": nothing was sent.
                    results.append({"ids": ids, "status": "OFFLINE",
                                    "errorCode": "deviceOffline"})
                    continue
                if ok:
                    # PENDING, not SUCCESS: the door has been asked, and acts
                    # when it next calls in.
                    results.append({"ids": ids, "status": "PENDING",
                                    "states": {"online": True,
                                               "openPercent": 100 if action == "open" else 0}})
                else:
                    results.append({"ids": ids, "status": "ERROR",
                                    "errorCode": "transientError"})
        return {"requestId": rid, "payload": {"commands": results}}
    if intent == "action.devices.DISCONNECT":
        revoke(link["id"], "unlinked in the Google Home app")
        return {}
    return {"requestId": rid, "payload": {"errorCode": "notSupported"}}


# ------------------------------------------------------------------ HTTP
FORM_MAX = 8192
BODY_MAX = 64000
WINDOW_S = 60
LINK_RATE = 120
FAIL_RATE = 20
TOKEN_RATE = 20
_buckets = {}
_bucket_lock = threading.Lock()


def _take(kind, key, limit, now=None):
    now = now or time.time()
    with _bucket_lock:
        if len(_buckets) > 4096:
            for k in [k for k, v in _buckets.items() if not v or v[-1] < now - WINDOW_S]:
                del _buckets[k]
        hits = [t for t in _buckets.get((kind, key), []) if t > now - WINDOW_S]
        if len(hits) >= limit:
            _buckets[(kind, key)] = hits
            return False
        hits.append(now)
        _buckets[(kind, key)] = hits
        return True


def _client_key(h):
    # Behind Caddy, client_address is Caddy. X-Forwarded-For's last hop is the
    # one Caddy appended, so it is the only part not written by the caller.
    xff = (h.headers.get("X-Forwarded-For") or "").split(",")
    return xff[-1].strip() or h.client_address[0]


def _read(h, limit):
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        return None
    if n < 0 or n > limit:
        return None
    return h.rfile.read(n) if n else b""


def _form(h):
    raw = _read(h, FORM_MAX)
    if raw is None:
        return None
    try:
        q = urllib.parse.parse_qs(raw.decode("utf-8"), keep_blank_values=True,
                                  max_num_fields=32)
    except (UnicodeDecodeError, ValueError):
        return None
    return {k: v[0] for k, v in q.items() if v}


def _page(h, code, title, body_html):
    doc = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
           "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
           f"<title>{html.escape(title)}</title>"
           "<link rel=\"stylesheet\" href=\"/assets/theme.css\">"
           "<link rel=\"stylesheet\" href=\"/assets/voice.css\"></head>"
           f"<body class=\"voice\"><main><h1>{html.escape(title)}</h1>{body_html}"
           "</main></body></html>").encode()
    h.send_response(code)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(doc)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(doc)


def _redirect(h, code, target):
    h.send_response(code)
    h.send_header("Location", target)
    h.send_header("Cache-Control", "no-store")
    h.send_header("Content-Length", "0")
    h.end_headers()


def _who(h):
    """The signed-in person, as the proxy named them. Caddy strips any
    client-sent copy of this header before authenticating, so it is the
    proxy's word, not the caller's."""
    return (h.headers.get("X-Auth-Request-Email") or "").strip().lower()


# Under /api/ on purpose, like /api/command: every proxy recipe in
# docs/WEB-DASHBOARD.md already protects /api/*, so the consent page is behind
# the sign-in on an installation that followed them without a new rule.
LINK_PATH = "/api/voice/link"


def _consent_body(who, ctx, params):
    fields = "".join(
        f'<input type="hidden" name="{k}" value="{html.escape(v)}">'
        for k, v in (("client_id", params.get("client_id", "")),
                     ("redirect_uri", ctx["redirect_uri"]), ("state", ctx["state"]),
                     ("response_type", "code"), ("nonce", consent_nonce(who, ctx))))
    return (f"<p>Link <b>{html.escape(CLIENTS[ctx['client']])}</b> to the pet door as "
            f"<b>{html.escape(who)}</b>.</p>"
            f"<p>It will see one device, <b>{html.escape(door_name())}</b>, and can:</p>"
            "<ul><li>open it and close it;</li>"
            + ("<li>set timers to open, close or go back to automatic, up to a week "
               "ahead;</li>" if ctx["client"] == "alexa" else "")
            + "<li>ask whether it is open.</li></ul>"
            "<p>Opening or closing by voice puts the door under <b>manual control</b>, "
            "exactly as the dashboard's buttons do: the collar stops moving it until "
            "somebody asks for automatic. Every spoken command acts when the door "
            "next checks in, within about five minutes, and the door-open email "
            "says it came by voice.</p>"
            "<p class=\"warn\">Only continue if you started this yourself, from the "
            "Alexa or Google Home app. Anyone who can speak to that account's "
            "speakers can then open this door.</p>"
            f"<form method=\"post\" action=\"{LINK_PATH}\">{fields}"
            "<button class=\"go\" name=\"decision\" value=\"allow\">Link</button>"
            "<button name=\"decision\" value=\"deny\">Cancel</button></form>")


def handle_get(h, path):
    """True if this module answered the GET."""
    if path not in ("/oauth/authorize", LINK_PATH):
        return False
    if not enabled():
        h._send(404, "not found")
        return True
    query = urllib.parse.urlsplit(h.path).query
    if path == "/oauth/authorize":
        # PAST the sign-in, deliberately. It reads and decides nothing; it
        # carries the platform's whole request to the consent page in ONE
        # base64url parameter. The sign-in's hand-off cannot carry a query
        # string with `&` in it: Amazon's request would be cut at the first,
        # and one parameter with no `&`, `+`, `%` or `=` survives it.
        if len(query) > QUERY_MAX:
            _page(h, 400, "This link cannot be made",
                  "<p>The request from the voice assistant is too long.</p>")
            return True
        _redirect(h, 302, f"{LINK_PATH}?p={pack(query)}")
        return True
    who = _who(h)
    if not who:
        _page(h, 401, "Sign in first", "<p>This page needs the dashboard's sign-in.</p>")
        return True
    if not allowed(who):
        _page(h, 403, "This account cannot be linked",
              "<p>It is not on this door's list of people who may use a voice "
              "assistant (PETDOOR_VOICE_USERS). That list is required: with it "
              "empty, nobody can link.</p>")
        return True
    sent = urllib.parse.parse_qs(query, max_num_fields=4)
    inner = unpack((sent.get("p") or [""])[0])
    if inner is None:
        _page(h, 400, "This link cannot be made",
              "<p>Start linking again from the Alexa or Google Home app.</p>")
        return True
    params = {k: v[0] for k, v in urllib.parse.parse_qs(inner, max_num_fields=32).items()}
    ctx, why = authorize_request(params)
    if why:
        _page(h, 400, "This link cannot be made", f"<p>{html.escape(why)}.</p>")
        return True
    _page(h, 200, "Link a voice assistant", _consent_body(who, ctx, params))
    return True


def handle_post(h, path):
    """True if this module answered the POST."""
    if path not in (LINK_PATH, "/oauth/token", "/api/voice/alexa", "/api/voice/google",
                    TIMERS_PATH):
        return False
    if not enabled():
        h._send(404, "not found")
        return True
    try:
        if path == LINK_PATH:
            _link_post(h)
        elif path == "/oauth/token":
            _token_post(h)
        elif path == "/api/voice/alexa":
            _alexa_post(h)
        elif path == TIMERS_PATH:
            _timers_post(h)
        else:
            _google_post(h)
    except Exception as exc:                            # noqa: BLE001
        # No detail to the caller; the whole story to the log.
        _log(f"{path} failed: {type(exc).__name__}: {exc}")
        h._json(500, {"error": "internal error"})
    return True


def _link_post(h):
    # A form post under Referrer-Policy: no-referrer sends `Origin: null`, so
    # Origin cannot be required; a FOREIGN one is still refused, and the nonce,
    # bound to this person and this request, is the CSRF defence.
    origin = h.headers.get("Origin")
    if origin not in (None, "null") and \
            urllib.parse.urlparse(origin).netloc != (h.headers.get("Host") or ""):
        return h._json(403, {"error": "cross-origin request refused"})
    who = _who(h)
    if not who or not allowed(who):
        return _page(h, 403, "This account cannot be linked", "<p>Sign in first.</p>")
    form = _form(h)
    if form is None:
        return h._json(400, {"error": "the form could not be read"})
    ctx, why = authorize_request(form)
    if why:
        return _page(h, 400, "This link cannot be made", f"<p>{html.escape(why)}.</p>")
    if not nonce_ok(form.get("nonce"), who, ctx):
        return _page(h, 400, "This page has expired",
                     "<p>Start linking again from the Alexa or Google Home app.</p>")
    platform = "alexa" if ctx["client"] == "alexa" else "google"
    if form.get("decision") != "allow":
        record(platform, "link", f"declined linking {CLIENTS[ctx['client']]} on the "
               "consent page", who, False)
        return _redirect(h, 303, with_query(ctx["redirect_uri"], error="access_denied",
                                            state=ctx["state"]))
    code = issue_code(who, ctx)
    record(platform, "link", f"approved linking {CLIENTS[ctx['client']]} on the consent page",
           who, True)
    _redirect(h, 303, with_query(ctx["redirect_uri"], code=code, state=ctx["state"]))


def _token_post(h):
    if not _take("token", _client_key(h), TOKEN_RATE):
        return h._json(429, {"error": "slow_down"})
    form = _form(h)
    if form is None:
        return h._json(400, {"error": "invalid_request"})
    code, body = exchange(form, h.headers.get("Authorization"))
    if code != 200:
        record("server", "refused", f"token request: {body.get('error')}", None, False)
    h._json(code, body)


def _json_body(h):
    raw = _read(h, BODY_MAX)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _alexa_post(h):
    data = _json_body(h)
    if data is None:
        return h._json(400, {"error": "expected a JSON object"})
    tok = custom_token_of(data) if is_custom(data) else \
        alexa_token_of(data.get("directive") or {})
    link, _ = resolve(tok, "alexa")
    # A failure is throttled by address; a good token never is, because
    # Amazon's Lambdas share egress addresses with everybody else's.
    if link is None:
        if not _take("fail", _client_key(h), FAIL_RATE):
            return h._json(429, {"error": "slow down"})
    elif not _take("link", link["id"], LINK_RATE):
        if is_custom(data):
            return h._json(200, say("Too many requests just now. Try again in a minute."))
        d = data.get("directive") or {}
        return h._json(200, alexa_error(
            "RATE_LIMIT_EXCEEDED", "too many requests from this link",
            (d.get("header") or {}).get("correlationToken"),
            (d.get("endpoint") or {}).get("endpointId")))
    h._json(200, alexa(data))


# PRIVATE: behind the sign-in, like /api/command. It is not one of the four
# exact paths the vhost lets through unauthenticated.
TIMERS_PATH = "/api/voice/timers"


def _timers_post(h):
    """Cancel one voice timer, or all of them, from the dashboard."""
    # The same gate as every other control on the page. Cancelling only ever
    # removes an action, but "the dashboard cannot change what the door does
    # unless web control is on" is a rule worth keeping without exceptions.
    if not getattr(_S, "ALLOW_WEB_CONTROL", False):
        return h._json(403, {"ok": False, "error":
            "web control is off; start the server with --allow-web-control"})
    bad = h._csrf_problem()
    if bad:
        return h._json(403, {"ok": False, "error": f"rejected: {bad}"})
    data = _json_body(h)
    if data is None:
        return h._json(400, {"ok": False, "error": "expected a JSON object"})
    who = _who(h) or "someone on the dashboard"
    which = data.get("cancel")
    if which == "all":
        n = cancel_timers(who, platform="dashboard")
    else:
        try:
            n = cancel_timers(who, platform="dashboard", timer_id=int(which))
        except (TypeError, ValueError):
            return h._json(400, {"ok": False, "error": 'expected {"cancel": id or "all"}'})
    h._json(200, {"ok": True, "cancelled": n, "timers": all_pending_timers()})


def _google_post(h):
    got = h.headers.get("Authorization") or ""
    tok = got[7:].strip() if got.startswith("Bearer ") else ""
    link, _ = resolve(tok, "google")
    if link is None or not allowed(link["who"]):
        if not _take("fail", _client_key(h), FAIL_RATE):
            return h._json(429, {"error": "slow down"})
        return h._json(401, {"error": "invalid_token"})
    if not _take("link", link["id"], LINK_RATE):
        return h._json(429, {"error": "slow down"})
    data = _json_body(h)
    if data is None:
        return h._json(400, {"error": "expected a JSON object"})
    h._json(200, google(data, link))


# ------------------------------------------------------------------ CLI
def cli(args):
    """--voice-links, --voice-revoke ID, --timers, --cancel-timers."""
    if args.voice_links:
        rows = listing()
        for r in rows:
            when = dt.datetime.fromtimestamp(r["created"]).strftime("%Y-%m-%d %H:%M")
            print(f"  {r['id']}  {CLIENTS.get(r['client'], r['client']):<13} {when}  {r['who']}")
        print(f"{len(rows)} voice link(s)")
    if args.voice_revoke:
        print("revoked" if revoke(args.voice_revoke, "revoked on the server's command line")
              else "no such link")
    if args.timers:
        with _S.db() as conn:
            rows = list(conn.execute("SELECT * FROM timers ORDER BY due DESC LIMIT 30"))
        if not rows:
            print("no timers")
        for r in rows:
            when = dt.datetime.fromtimestamp(r["due"], tz()).strftime("%Y-%m-%d %H:%M")
            state = (r["result"] or ("cancelled" if r["cancelled"] else
                                     "firing" if r["fired"] else "WAITING"))
            print(f"  #{r['id']:<4} {when}  {r['device']:<14} {ACTIONS[r['action']]:<11} "
                  f"{state}  ({r['who']}, {r['via']})")
    if args.cancel_timers:
        print(f"cancelled {cancel_timers(os.environ.get('USER', 'the command line'), platform='server')} timer(s)")
