# Alexa and Google Home

"Alexa, open the pet door." "Hey Google, close the pet door." "Alexa, ask Pet
Door to close in 30 minutes." This page covers what that does, what it
deliberately does not do, and how to set it up on your own log server.

**Off unless `PETDOOR_VOICE=1`.** With it unset, every route below answers 404,
so an installation that never turns this on gets no new surface at all.

## What you can say

| Say | What happens | Where |
|---|---|---|
| "Alexa, open the pet door" / "…close the pet door" | queues `door open` / `door close` | Alexa and Google |
| "Hey Google, open the pet door" / "…close…" / "is the pet door open?" | the same | Google |
| "Alexa, ask Pet Door to close in 30 minutes" | a timer, 30 minutes out | Alexa |
| "Alexa, ask Pet Door to open at 7 am" / "…on Saturday at 9" | a timer, the next 7:00 (or that day) | Alexa |
| "Alexa, ask Pet Door to go back to automatic" | queues `door auto`, now or on a timer | Alexa |
| "Alexa, ask Pet Door what is scheduled" / "…to cancel the timers" | lists or cancels the timers | Alexa |
| "Alexa, ask Pet Door if the door is open" | open or closed, locked, manual, and anything not yet collected | Alexa |

**Google cannot set timers here.** Google retired custom voice apps in 2023,
and its smart-home grammar has no time argument, so only open, close and
"is it open" exist on Google. Google's own built-in scheduling ("Hey Google,
close the pet door at 9 pm") may work, because Google holds the timer itself
and sends a plain close when it falls due. That has not been tried.

## Two things that are true of every spoken command

**It is the dashboard's command, so it means what the dashboard means.** "Open"
and "close" become `door open` and `door close`, which put the door under
**manual control** (invariant 24): from then on the collar does not move it,
in either direction, until somebody sends `door auto`. That is why "go back to
automatic" is offered beside open and close. Without it, "Alexa, close the pet
door" at bedtime would leave an animal outside unable to get back in the next
morning, until somebody found the dashboard.

**Nothing is instant.** The door calls the server; the server never calls the
door. A spoken command is delivered in the reply to the door's next upload,
which is at most about five minutes away. Alexa is told the request was
accepted, with five minutes of uncertainty, and never that the door has moved.
Google is answered `PENDING` rather than `SUCCESS`. A timer acts within about
five minutes of its time for the same reason.

## The path, and why it is this one

```
 "Alexa, open the pet door"                 "Hey Google, ..."
          │                                        │
  Amazon ──► AWS Lambda relay               Google's cloud
          │  (tools/alexa-lambda/)                 │
          ▼                                        ▼
  POST /api/voice/alexa                   POST /api/voice/google
          └──────────────┬─────────────────────────┘
                         ▼
        petdoor_voice.py: the link, the person, the timers
                         ▼
        queue_command()  ◄── the same call as a dashboard press
                         ▼
        the signed reply to the door's next /ingest ─► the door
```

A voice is a third way into the one command path. Nothing new reaches the door
and the firmware is unchanged: it cannot tell a spoken `door open` from a
press. Nothing in the house is opened to the internet either, because the door
still only connects outward.

The door-open email (`PETDOOR_NOTIFY_TO`) fires for a spoken or timed
`door open` exactly as for a dashboard one, with **from** reading `Alexa`,
`Google Home`, or `a timer set through Alexa`.

**What is offered is deliberately small.** It is one device with one control:
open or closed. Lock, maintenance, settings, OTA and reboot are not offered.
Each of them either outlasts the moment, or is something to do while looking
at the dashboard rather than while talking to a speaker in another room.

## Who a voice is

The log server is the OAuth 2.0 authorization server both platforms link
through (authorization-code grant). The person approves the link on
`/api/voice/link`, which sits behind the dashboard's sign-in. **A link belongs to the
person the proxy named when they approved it**: `X-Auth-Request-Email`, which
Caddy strips from the request and then sets from oauth2-proxy.

- **`PETDOOR_VOICE_USERS` is required**: the comma-separated list of people
  who may link. With it empty nobody can. It is **asked again on every request
  and again when a timer falls due**, so taking somebody off it withdraws their
  voice, and their timers, the next time either acts. It is required because
  the consent page believes the proxy's `X-Auth-Request-Email`. Caddy strips a
  client-sent copy and sets it itself, but a basic-auth nginx does neither, so
  there anyone past the proxy could claim any name. The list means the claim
  still has to be a name you chose to trust with the door.
- **A timer belongs to the link that set it.** Revoking or replacing that
  link cancels it, and when it falls due it is refused unless that link is
  still live and its person still on the list.
- **A link ends after `PETDOOR_VOICE_LINK_DAYS`** (default 180, 1 to 365): the
  refresh is refused and the app asks the person to link again.
- **One link per person per platform.** Linking again replaces the old one, and
  its tokens stop working.
- **Tokens are stored as SHA-256 digests**, in `voice_links` and
  `voice_tokens`, so the database is not a list of working credentials. Access
  tokens last an hour; codes last five minutes and are single use.
- **Return addresses must be exact**: Amazon's three regional
  `/api/skill/link/<vendor id>` addresses and Google's two `/r/<project id>`
  addresses, built from the configured ids. Anything else gets an error page
  and is never redirected.
- **The consent form's CSRF defence is a nonce** signed per process, bound to
  the person, platform, return address and state. Origin cannot be required:
  under `Referrer-Policy: no-referrer` a browser sends `Origin: null` on a form
  post. A foreign Origin is still refused.
- **Rate limits are the voice routes' own.** A good token is counted against
  its link (120 a minute). A failed token is counted against the address that
  sent it (20 a minute), and an address's failures never refuse a good token,
  because Amazon's Lambdas share egress addresses with everybody else's.
- **Google's DISCONNECT** (unlinking in the Home app) revokes the link here too.

The consent page is under `/api/` on purpose, like `/api/command`: every proxy
recipe in `docs/WEB-DASHBOARD.md` already protects `/api/*`, so it is behind
the sign-in on an installation that followed them, without a new rule.

`/oauth/authorize` is past the sign-in on purpose. It decides nothing: it
repacks the platform's request into one base64url parameter and redirects to
`/api/voice/link`. The sign-in's hand-off carries the return URL in a query string
that Caddy cannot percent-encode, so the first `&` in Amazon's request would
end it.

```bash
python3 petdoor-logserver.py --voice-links          # who is linked
python3 petdoor-logserver.py --voice-revoke <id>    # unlink one
python3 petdoor-logserver.py --timers               # recent timers and what became of them
python3 petdoor-logserver.py --cancel-timers        # cancel every timer not yet fired
```

## Timers

Timers live on the server, in the `timers` table, because neither platform's
smart-home grammar carries a time and the door has no queue of its own. A
thread checks every 15 seconds and queues what is due through the same
`act()` path a spoken command takes.

- **At most a week ahead and at least a minute**, and at most 20 waiting.
- **"At 7"** means the next time the clock reads 7:00: later today, otherwise
  tomorrow. `PETDOOR_TZ` (an IANA name such as `America/Los_Angeles`) sets
  the clock. Without it the server's own zone is used, which in a container is
  UTC unless `TZ` is set.
- **"In the morning" is refused, not guessed.** Alexa sends vague times as
  `MO`, `AF`, `EV` and `NI`. A guessed time is when the door opens, so the
  person is asked for a real time instead.
- **A timer found more than 15 minutes late is dropped, not run**, for example
  when the server was down when it fell due. A door that opens hours after it
  was asked to is doing something nobody asked for now. The drop is recorded
  in the timer's `result`, which `--timers` shows.
- **A new command in the opposite direction withdraws an undelivered one.**
  "Open", then "no, close it" is one intent. Sending both would drive the door
  twice for nothing.

## Setting it up

You need the log server reachable over https with the private routes behind a
sign-in that sets `X-Auth-Request-Email` (see `docs/WEB-DASHBOARD.md`), a free
Amazon developer account and AWS account for Alexa, and a Google Home
Developer Console project for Google. Each platform is independent.

### 1. The proxy

Two changes to the vhost, both in `tools/logserver/caddy/`:

- Let **`/oauth/authorize`, `/oauth/token`, `/api/voice/alexa` and
  `/api/voice/google`** (those four exact paths, not a prefix) pass the
  sign-in, as `/ingest` does. Each carries
  its own credential. `/api/voice/link` must stay behind the sign-in. Check:
  `curl -o /dev/null -w '%{http_code}\n' https://<host>/api/voice/link` must be a
  302 to the identity provider.
- Add Amazon's and Google's return origins to the CSP's `form-action`. The
  consent form is answered with a 303 to one of them, and a browser holds that
  redirect to `form-action`.

### 2. Credentials

For each platform, choose a client id (`alexa-petdoor`, `google-petdoor`) and
a long random secret (`openssl rand -hex 32`). They go into the platform's
console and into the server's environment:

```
PETDOOR_VOICE=1
PETDOOR_ALEXA_CLIENT_ID=alexa-petdoor
PETDOOR_ALEXA_CLIENT_SECRET=<hex>
PETDOOR_ALEXA_VENDOR_ID=<from the Alexa developer console>
PETDOOR_GOOGLE_CLIENT_ID=google-petdoor
PETDOOR_GOOGLE_CLIENT_SECRET=<hex>
PETDOOR_GOOGLE_PROJECT_ID=<from the Google Home Developer Console>
PETDOOR_VOICE_USERS=you@example.org
PETDOOR_TZ=America/Los_Angeles
```

### 3. Alexa

1. In the [Alexa developer console](https://developer.amazon.com/alexa/console/ask),
   create a skill of type **Smart Home**. Note the **skill ID**. Your
   **vendor ID** is at
   [developer.amazon.com/settings/console/mycid](https://developer.amazon.com/settings/console/mycid).
2. In AWS, create a Lambda function, **Python 3.12**, in the region Amazon
   names for your language (US English: `us-east-1`). Paste in
   `tools/alexa-lambda/lambda_function.py`. Set the environment variable
   `PETDOOR_URL` to `https://<your host>` and the timeout to 8 seconds. Add
   the trigger **Alexa Smart Home** with the skill ID.
3. In the skill, set the default endpoint to the Lambda's ARN.
4. Under **Account Linking**:
   - Authorization URI: `https://<host>/oauth/authorize`
   - Access Token URI: `https://<host>/oauth/token`
   - Client ID and secret: from step 2
   - Authentication scheme: **HTTP Basic**
   - Scope: `door` (Amazon requires one; the server ignores it)
5. **The timers (the same skill).** Under *Build*, add the **Custom** model,
   which makes the skill multi-capability. In *Interaction Model → JSON
   Editor*, paste `tools/alexa-lambda/interaction-model.json`, save and
   **Build**. Point the custom endpoint at the same Lambda ARN, and add the
   Lambda trigger **Alexa Skills Kit** with the same skill ID.
6. In the Alexa app, under *Skills → Your Skills → Dev*, enable the skill and
   sign in. Approve on the consent page, then **Discover devices**.
7. **Check the name on Alexa's "what do you want to call this device" screen.**
   Alexa may propose names of its own. "Ask Pet Door…" works whatever
   the device is called, but "open the pet door" needs the device to be
   called *Pet door*.

### 4. Google Home

1. In the [Google Home Developer Console](https://console.home.google.com/),
   create a project, then a **cloud-to-cloud** integration of type *Pet door*.
   Note the **project id**.
2. Fulfillment URL: `https://<host>/api/voice/google`.
3. Account linking (OAuth, authorization code):
   - Client ID and secret: from step 2
   - Authorization URL: `https://<host>/oauth/authorize`
   - Token URL: `https://<host>/oauth/token`
4. In the Google Home app, choose *Add → Works with Google*, find the
   integration (marked `[test]`), and link it.

The integration stays in test mode, which needs no certification for your own
accounts.

## Seen working, and still unverified

Everything above is built from Amazon's and Google's published formats and
checked by `tests/server/test_voice.py`. That covers linking end to end over
HTTP, every directive and intent, the timers, and the 404s with the feature
off. Below is what a real account has and has not shown.

**Seen on the reference deployment (2026-12-25):** the four platform routes
pass the sign-in and answer from the app, the consent page stays behind it,
and with `PETDOOR_VOICE` unset all of them are 404. Amazon's console accepted
the Smart Home endpoint, account linking and the Custom model in one skill,
and built the interaction model first time. The Lambda's code goes in most
easily as a zip ("Upload from .zip"), because the web editor re-indents
pasted Python.

**Not yet seen on a real speaker:**

- that "Alexa, open the pet door" reaches the ModeController's `Open`
  semantics for a `DOOR` endpoint, rather than needing "set the pet door to
  open"
- what Alexa says for an accepted mode change whose state is reported with
  five minutes of uncertainty
- Google's own built-in scheduling ("…at 9 pm") against a `PETDOOR` device
- how Alexa hears "go back to automatic"

## What is not done

- **Proactive state.** Neither platform is told when the door moves; each
  asks. Pushing changes needs Amazon's event gateway and Google's HomeGraph,
  two new outbound credentials, for a door that already emails.
- **Timers on the dashboard.** `/api/events` carries them, but the page does
  not show them yet. `--timers` does, and so does "ask Pet Door what is
  scheduled".
