# Running the dashboard on your own server

**Entirely optional.** Your door works, and keeps its own log, whether or not
any of this exists. This page is for when you want a web page you can open from
the sofa instead of plugging in a serial cable.

Everything here runs equally well on a Raspberry Pi on your desk or a VM on the
internet. Nothing is tied to a hosting provider and there is no vendor account —
this **is** the cloud app, and it is yours. In a cupboard it never leaves the
house; on a VM you can open the door from anywhere. Same software; the choice is
yours rather than a vendor's.

---

## How the pieces fit

```mermaid
flowchart LR
    D["🚪 Door<br/><i>ESP32</i>"]
    S["Log server<br/><i>one Python file</i>"]
    B["🌐 Dashboard<br/><i>your browser</i>"]

    D -- "signed HTTP POST<br/>when the pet is away" --> S
    S -- "stores in SQLite" --> S
    S -- "serves charts" --> B

    style D fill:#E9A23B,stroke:#C8862A,color:#3b2a10
    style S fill:#2A9D8F,stroke:#21867A,color:#ffffff
    style B fill:#f3f4f6,stroke:#9AA5B1,color:#1f2937
```

Three parts, and you can stop after any of them:

| Part | What it is | Where it runs |
|---|---|---|
| **The door** | Records events to its own memory | Always. No network needed |
| **The log server** | Receives, stores, and serves the dashboard | A machine that stays on |
| **The dashboard** | Charts in a browser | Served by the log server |

---

## Choose where it runs

```mermaid
flowchart TD
    Q{"Do you want to see it<br/>from outside the house?"}
    Q -- no --> LAN["<b>Run it on your LAN</b><br/>Pi, NAS, spare laptop<br/><i>simplest and most private</i>"]
    Q -- yes --> PUB["<b>Run it on a VM</b><br/>with a domain name"]
    PUB --> TLS["Add TLS for the dashboard<br/><i>certbot, one command</i>"]

    style LAN fill:#2A9D8F,stroke:#21867A,color:#ffffff
    style PUB fill:#E9A23B,stroke:#C8862A,color:#3b2a10
    style TLS fill:#f3f4f6,stroke:#9AA5B1,color:#1f2937
```

**On your LAN** is the better default. The data never leaves your house, there
is nothing exposed to the internet, and there is no certificate to renew.
Anything always-on will do — a Pi Zero is more than enough.

**On a public VM** if you want it from anywhere. You then need a domain name
pointing at the machine, and TLS for the dashboard.

---

## 1. Deploy it

One command, and it is the same whichever you chose:

```bash
cd tools/logserver

./deploy.sh pi@raspberrypi.local              # LAN, port 8080
./deploy.sh you@vm.example.com petdoor.example.com   # public, with nginx
```

It checks it can log in, copies two files, writes a `systemd` unit, starts the
service, and prints the shared key your door needs. **Re-running it upgrades in
place** and never touches the database or rotates the key.

What it needs on the far end: SSH key access, `python3`, `systemd`, and `sudo`.
Nothing else — no pip, no Docker, no package installs.

<details>
<summary>What if I would rather not run a script against my server?</summary>

Copy two files and run one command:

```bash
scp tools/logserver/petdoor-logserver.py tools/logserver/dashboard.html you@host:~/
ssh you@host
python3 petdoor-logserver.py --init      # prints the shared key
python3 petdoor-logserver.py --port 8080
```

That is the whole thing. `deploy.sh` only adds the `systemd` unit so it comes
back after a reboot, and the nginx vhost if you gave it a domain.
</details>

### If you gave it a domain

The DNS record has to exist **before** you deploy, or nginx has nothing to
answer for and certbot cannot verify you own it:

```
petdoor.example.com.   A   198.51.100.10
```

Then, optionally, TLS for the dashboard:

```bash
ssh you@host sudo certbot --nginx -d petdoor.example.com
```

---

## 2. Point the door at it

The deploy script prints these. Put them in `petdoor/secrets.h`, which is
git-ignored:

```c
#define WIFI_SSID        "your-network"
#define WIFI_PASSWORD    "your-password"
#define LOG_ENDPOINT_URL "http://petdoor.example.com/ingest"
#define LOG_SHARED_KEY   "4f8a1c9e2b7d3056a1e8f4c2d9b06537"
#define LOG_DEVICE_ID    "back-door"          // optional, if you have several
```

Reflash, then press `u` in the serial console to force an upload rather than
waiting for the door to find an idle moment:

```
[wifi] radio up — BLE sampling is degraded until this finishes
[wifi] uploaded 14 events, clock synced
[wifi] radio down
```

Open the dashboard and the events are there.

### Why the door uses plain HTTP even when you have TLS

Deliberate, and the nginx config above keeps `/ingest` on port 80 for exactly
this reason.

The door signs every upload with **HMAC-SHA256** over your shared key. The key
is never transmitted, so nobody can forge events or replay an old batch. What
TLS would add is hiding the contents — at a cost the ESP32 pays badly:

| | HTTP + HMAC | HTTPS |
|---|---|---|
| Extra radio time per upload | ~0 | **1–3 s handshake** |
| Extra heap | ~0 | ~40 KB |
| Forgeable by an attacker | no | no |
| Readable by a network sniffer | yes | no |

**Radio time is the one resource the door cannot spare** — the same antenna
hears the beacon, so every second spent on WiFi is a second not spent detecting
your pet. Put TLS in front of the *dashboard*, where a browser pays for it, and
leave the door speaking HTTP to nginx.

---

## 3. Read it

The server splits its routes into a **public** half and a **private** half, so
a reverse proxy can protect the part that matters without hiding the project
entirely.

```mermaid
flowchart LR
    P["/"] --> PD["Project page<br/><i>public — no data</i>"]
    I["/images/*"] --> ID["Photographs<br/><i>public</i>"]
    S["/assets/*"] --> SD["Theme, page CSS and JS<br/><i>public — code, no data</i>"]
    H["/health"] --> HD["Uptime check<br/><i>public</i>"]
    R["/dashboard"] --> RD["Analytics<br/><b>private</b>"]
    A["/api/events"] --> AD["JSON log<br/><b>private</b>"]
    C["/export.csv"] --> CD["Whole log as CSV<br/><b>private</b>"]
    T["/table"] --> TD["Plain table<br/><b>private</b>"]
    M["/api/command"] --> MD["Opens the door<br/><b>private, off by default</b>"]
    N["/api/notify"] --> ND["Silences the alerts<br/><b>private, off by default</b>"]

    style PD fill:#f3f4f6,stroke:#9AA5B1,color:#1f2937
    style ID fill:#f3f4f6,stroke:#9AA5B1,color:#1f2937
    style SD fill:#f3f4f6,stroke:#9AA5B1,color:#1f2937
    style HD fill:#f3f4f6,stroke:#9AA5B1,color:#1f2937
    style RD fill:#2A9D8F,stroke:#21867A,color:#ffffff
    style AD fill:#2A9D8F,stroke:#21867A,color:#ffffff
    style CD fill:#2A9D8F,stroke:#21867A,color:#ffffff
    style TD fill:#2A9D8F,stroke:#21867A,color:#ffffff
    style MD fill:#C4453B,stroke:#9E3730,color:#ffffff
    style ND fill:#E9A23B,stroke:#C4852C,color:#1f2937
```

**Why bother splitting it.** A door log is a record of when somebody is home.
Trips per day, first out, last out and the daily-rhythm strip together describe
a household's routine precisely enough to tell a stranger when the house is
reliably empty. That is worth a login. The project page is not.

**The server does no authentication itself** — it is 400 lines of stdlib Python
and has no business holding credentials. It only arranges the routes so your
proxy can. See [protecting the private routes](#protecting-the-private-routes).

### The public page

<p align="center">
  <img src="assets/screenshot-public.jpg" alt="The public project page: the headline, a chart of the collar signal crossing the open and close thresholds, and the site bar with links to the sample dashboard and sign-in" width="760">
</p>

Served at `/`. It explains what the door is, shows the build, and links to the
analytics behind sign-in. No event data of any kind reaches it.

### The sample dashboard

<p align="center">
  <img src="assets/screenshot-demo.png" alt="The sample dashboard, marked as a demonstration, showing synthetic data" width="860">
</p>

Served at `/demo`, and **public**. The sample data is baked into the page, so it
never touches `/api/events` — there is no route from the demo to any real log.
It exists so somebody deciding whether to build one of these can see what they
would get, without you having to expose your own household to show them.

It is **generated** from the real dashboard's three files, so edit those and
re-run the generator. Never hand-edit `demo.html`, `demo.css` or `demo.js`:

```bash
tools/logserver/make-demo.py          # rebuilds demo.{html,css,js}
tools/logserver/make-demo.py --check  # are the committed ones in step?
```

`tests/server/run.sh` runs `--check`, because this drifted once and nothing
could see it: the generator's anchors all lived in the page's inline `<style>`
and `<script>`, so extracting those for the Content-Security-Policy left it
refusing to run — and the only thing that runs it is a person. By the time it
was noticed the sample was eighteen functions behind the dashboard, had no tab
bar, and still called its heading "Door Log", a name the real page had dropped.
A stale sample page looks exactly like a current one.

**The sample shows no control panel**, and that is deliberate. Its synthetic
payload carries no `control` key, so the page sees web control as off exactly
as a real server does without `--allow-web-control`: the Settings tab hides
itself and the Controls tab keeps only its log. A public page offering Open,
Close and Lock would look like it can drive somebody else's door. The same
choice is why the sample says nothing about email alerts or quiet periods —
those controls live inside the panel that is off.

### The analytics

<p align="center">
  <img src="assets/screenshot-analytics.png" alt="The analytics dashboard: trips a day, typical trip, longest trip, time outside, first and last out, and a daily rhythm strip" width="860">
</p>

Six numbers across the top, then the **daily rhythm** — one row per day, every
trip drawn in place, night shaded. The pattern is the point: you can see the
routine, and you can see the day it changed.

<p align="center">
  <img src="assets/screenshot-analytics-charts.png" alt="Trip duration histogram, trips per day, time of day, and the beacon signal trend" width="860">
</p>

Then how long the trips actually are, how many per day, which hours are busy,
and a **beacon-signal trend** — the strength at each return. A steady decline
there is a flat battery, weeks before the door starts missing.

### What the door says about itself

The panel under the headline figures is the door's own report, refreshed with
every upload:

```
  petdoor-sample
  firmware v1.1.0 · 1 boot · last heard 1 h ago
  [beacon away]  [door CLOSED]
  -61 dBm · ~1.2 m · worst gap 1840 ms
  push to 192.168.1.57
```

This is the `s` console output, for a door nobody can plug into. It also flags
what is wrong rather than leaving you to spot it — free heap running low, a
worst gap past the three-second fix timeout, or firmware too old to accept
commands at all. And it gives you the address to push an update to, which the
server cannot work out for itself: behind a reverse proxy it only ever sees the
proxy.

### Settings changed

<p align="center">
  <img src="assets/screenshot-changes.png" alt="A table of configuration commands sent to the door, with the door's own verdict on each" width="860">
</p>

Every remote configuration change, with what the door made of it — including
refusals, in the door's own words.

It sits on the same page as the charts deliberately. A door that started closing
sooner, or stopped opening reliably, usually did so **because something told it
to**, and having the change log beside the behaviour turns "what happened on the
14th?" into a question you can answer by looking.

> The screenshots above are generated from synthetic data, not from a real
> household. That is deliberate: they are in a public repository, and the whole
> reason the analytics sit behind a login is that this data describes when a
> house is empty.

**Times are shown in the viewer's local timezone.** The door uploads UTC and the
server stores UTC; only the display is local. Every chart here answers a
question about a human day, and a UTC day is the wrong day for anyone who does
not live on one — at UTC-7 an evening outing at 18:38 would otherwise report as
"01:38" and land on the following row. The zone is named in the facts strip
("Times in").

**Everything else the server writes uses one zone: `PETDOOR_TZ`.** That covers
`/table`, every email, the `--commands` and `--doors` listings, and voice
timers read back. Set it to an IANA name such as `America/Los_Angeles`. If it
is unset, the server's own zone is used, which on a cloud VM is usually UTC.
Every one of those times carries its zone, so a mail reading 06:38 PST and a
dashboard reading 07:38 in Denver describe the same event. Before this they
were a mixture of UTC, the server's zone and `PETDOOR_TZ`, with no zone
shown on some of them.

The dashboard shows daily rhythm, how long your pet stays out, trips per day,
time of day, and a beacon-signal trend that warns of a flat battery before it
starts missing.

Across the top it also lists each door with **the firmware it is running, how
many times it has rebooted, and when it last called in**. That row is the
health check: a reboot count climbing between uploads is a power problem, and a
door that has not been heard from in hours is off, off the network, or failing
to upload. It says so rather than leaving you to notice. It refreshes itself once a minute, which is plenty — the door
uploads in bursts, not continuously.

---

## Controlling the door from the browser

**Off by default.** Start the server with `--allow-web-control` (or set
`PETDOOR_WEB_CONTROL=1`) and the dashboard grows a control panel: open, close,
hand back to the collar, lock, unlock, and a beep to prove the door is awake.

```bash
python3 petdoor-logserver.py --allow-web-control
```

Without the flag the panel does not render, and `POST /api/command` and
`POST /api/notify` both return 403.
That default is deliberate. An existing install whose private routes are
protected by nothing but an unguessable hostname must not silently acquire a
button that opens the door; turning this on should be a decision somebody took.

> **Read [protecting the private routes](#protecting-the-private-routes) before
> you turn it on.** `/api/command` is matched by the same `/api/*` rule as the
> rest — so if you followed those instructions you are already covered — but
> the consequence of getting it wrong changes completely. An unprotected
> `/api/events` leaks your household routine. An unprotected `/api/command`
> lets a stranger open your door.

### Two panels, because there are two kinds of change

**Control** is the one-tap half, on the Controls tab:

| Button | Sends | Notes |
|---|---|---|
| Open | `door open` | Opens and takes **manual control**: nothing automatic moves the door until Auto, across reboots |
| Close | `door close` | The same, closed. **(asks first)** — an animal outside cannot get in until Auto |
| Auto | `door auto` | Releases manual control, handing the door back to the collar. Reads "Back to auto" while the door is held |
| Lock / Unlock | `lock` / `unlock` | Stops the collar opening the door. Does **not** stop an open door closing |
| Beep | `beep` | Sounds the buzzer. A cheap "is it alive" that touches nothing |
| Mute / Unmute | `mute` / `unmute` | Silences the door's **routine** sounds. Faults still sound |
| Quiet 1 h / 8 h / 24 h | nothing — `POST /api/notify` | Holds this **server's email**, all of it. Reaches no door; takes effect at once. [What it costs](#silencing-the-alerts-for-a-while) |
| Quiet until further notice | nothing — `POST /api/notify` | The same, with no expiry. **(asks first)** |
| Send alerts again | nothing — `POST /api/notify` | Ends a quiet period. Held messages are not resent |

**Settings** is everything you would otherwise tune over a serial cable. It
lives on its own tab, and holds typed fields with ranges rather than buttons —
because a threshold is a value you consider, not something you tap by accident:

| Group | Fields | Command |
|---|---|---|
| Detection | open at / close at, dBm | `thresholds` |
| | close filter: median window, smoothing | `filter` |
| | open filter: median window, smoothing | `openfilter` |
| Timing | open after, close after, lockout | `dwell` |
| | door travel time: open leg, close leg | `travel` |
| | wake press: idle ms before an extra press | `wake` |
| | stalled close: minutes between attempts, attempts | `retry` |
| Relay | pulse length | `pulse` |
| | presses per actuation, and the gap | `presses` |
| | interlock dead time | `gap` |
| Buzzer | GPIO pin, active/passive, polarity | `buzzer` |
| Sensors | limit switches: open-end pin, closed-end pin, polarity | `sensors` |
| | vibration sensor pin (-1 for none) | `vibration` |
| Calling in | settle, minimum interval, heartbeat | `upload` |
| Device | upload a beacon scan | `scan` |
| | reset statistics | `resetstats` **(asks first)** |
| | open an OTA window | `ota` **(asks first)** |
| | restart the door | `reboot` **(asks first)** |
| | revert every stored setting | `defaults` **(asks first)** |
| | change the beacon list | `macs` — not on the page: `petdoor-logserver.py --queue macs ...` |

Only the credentials are off limits — `wifi`, the endpoint, the shared key and
the OTA password. Those are the channel the command itself travels over, and
changing one remotely is how a door stops being reachable with no way back but
a ladder. The firmware refuses them, and so does the server.

### How the page is laid out

The banner carries the three facts you look for first — **firmware version**,
**event count**, and **when the door last called in**. That last one turns amber
past three hours, because a door that has gone quiet is a door to walk out and
look at, and that should not be something you have to scroll to find.

Under it sits the door's live status, then three tabs:

| Tab | Holds |
|---|---|
| **Activity** | The charts, the event log and the cameras. Its own second-level menu carries **Download CSV** and **Plain table** |
| **Controls** | The buttons, and the **controls log** — what was asked of the door and what it did |
| **Settings** | The form, and the **settings log** — what was changed and what the door made of it |

The two logs used to be one table called "Settings changed". Splitting them
follows what the commands actually do: asking the door to open is a thing you
did to it today, retuning its exit threshold changes how it behaves from now on.
One belongs beside the buttons, the other beside the form.

The tab you last used is remembered in that browser. With `--allow-web-control`
off, the **Settings** tab is not rendered at all and the **Controls** tab keeps
only its log — which is still worth reading, since commands queued from the
command line appear there either way.

### The form shows what the door is actually set to

Each field is filled from the door's own report, not from what was last queued.
The door sends its full configuration with every upload, so the boxes show the
values in force right now — and if you change one, the box keeps showing the
old value until the door confirms the new one, because until then the old value
*is* what is in force.

A door that has not reported yet — one still running older firmware, or one
that has not called in since this server was updated — gets a banner saying so,
and the fields fall back to greyed placeholder defaults rather than pretending.

> **The form never redraws under your fingers.** The page polls every minute,
> but the settings only re-render when the door itself reports something
> different. Otherwise a half-finished edit would be wiped by a background
> refresh, and the box you just changed would snap back to the old value —
> which reads as "it didn't work", and gets pressed again.

### Validation happens twice, on purpose

The server checks every value against the same ranges the firmware enforces —
`pulse` 50–10000 ms, an odd median window, the open threshold above the close
one, the minimum interval below the close dwell — and refuses out-of-range
input immediately, naming the range.

The firmware then checks it all again, because it has to: anyone can run a
server, so the door cannot trust one. The duplication buys you the difference
between being told *now* and being told in five minutes' time when the door
next calls in. That difference is most of what tuning a door remotely feels
like.

### Nothing here is instant

A command is **queued**, not sent. The door has no open connection to the
server — it calls in, opportunistically, when the collar is away, which is
usually within about five minutes. Only then does it collect what is waiting.

So the panel never pretends. A press moves the command into a visible
**Waiting for the door** list and it stays there until the door has actually
taken it, at which point it appears in *Settings changed* with the door's own
verdict on it.

That delay is also the safety net: while a command is still waiting, **Cancel**
recalls it. That is why there is no confirmation dialog on every press — a
confirm adds friction to the one thing people actually want, which is to open
the door from the garden with cold hands, and it does nothing about the press
you regret thirty seconds later.

### Email when something consequential happens

Set `PETDOOR_NOTIFY_TO` and the server mails you when a command with a
consequence is queued — from the dashboard or the command line, either way:

| Mailed | Not mailed |
|---|---|
| `door open`, `lock`, `unlock` | `door close`, `door auto` |
| `defaults`, `macs`, `reboot`, `ota` | every settings change, `beep`, `scan` |

The exclusions are the point. A tuning session is a dozen commands in a minute,
and a mailbox that fills with `pulse 500` is one whose PetDoor mail gets
filtered into a folder nobody opens — at which point the alert that mattered is
lost with the rest. Settings changes are recorded on the Settings tab, they are
reversible, and none of them is a thing happening *at* the door.

`door close` and `door auto` are missing for the same reason the lockout only
gates closing: they are the safe direction.

#### …and when the door reports something wrong

Commands are things *you* did. These are things the door found out, and they
arrive on their own:

| Mailed | Why it earns an interruption |
|---|---|
| **`GAVE_UP`** | Close attempts are exhausted and **the doorway is standing open** until someone deals with it. Every other event here is a record of something that happened; this one is a request. Never rate limited |
| **`STALLED`** | A travel started and never arrived — an obstruction, a jam, or a switch that stopped making. **Rate limited to one an hour per door**, because a persistent cause produces one per attempt and they would bury the `GAVE_UP` that follows |
| **`SENSOR_FAULT`** | A sensor has been caught lying, diagnosed by cross-checking it against the other one. Latched in the firmware, so one failure is one message |
| **`BEACON_LOW`** | The collar's battery is going flat. Days of warning, not minutes |
| **`CONSOLE`** (wrong password) | Somebody tried the door's network console and failed. That port can open the door |
| **a door that has gone quiet** | See below — the only one not triggered by the door itself |

Everything else is logged and visible on the dashboard but does not interrupt
you: ordinary opens and closes, refusals, `RETRY`, `WAKE`, `UNCOMMANDED`,
`NO_MOVEMENT`, maintenance windows.

#### Silencing the alerts for a while

The **Email alerts** row on the Controls tab holds everything above for a
stretch you choose — **1 h**, **8 h**, **24 h**, or until you turn it back on.
It is the log server's own state, not a command for the door: nothing is
queued, nothing waits for a check-in, and it takes effect on the next alert.

**It is total.** A stall, a sensor fault, a wrong console password and a door
that has given up closing and is standing open are all held. That is the
opposite of the buzzer's `mute`, which deliberately lets faults sound, and the
difference is who is muting and why:

| | Muted by | So |
|---|---|---|
| **buzzer `mute`** | somebody at bedtime who still wants to hear a stall at 3 a.m. | faults still sound |
| **a quiet period** | somebody *working on the door* — commissioning, recalibrating, a weekend with the flap propped | nothing is sent |

A commissioning run produces exactly the stalls, uncommanded travels and sensor
faults that a "faults still mail" exception would deliver, and a mute that
still sent the loudest alerts is one nobody would trust. What people reach for
instead is unsetting `PETDOOR_NOTIFY_TO` — which does the same thing, silently,
with nothing to remind them and no way back without a redeploy.

**Nothing held is resent.** No digest follows, by choice, so these pay for the
silence instead:

- the **masthead** carries *Email quiet — for another 6 h* beside the door's
  own state, coloured like a stale check-in;
- the **Controls tab** says what a quiet period means and how many messages it
  has held — and still says how many it held *after* it ends, because the page
  is the only place that number is ever reported;
- every held message is written to the **server log** by subject;
- the **startup banner** says so in capitals if the server comes up inside a
  quiet period. It survives a restart deliberately, and alerting that sends
  nothing must not look healthy in the logs;
- the events themselves are **stored and shown exactly as usual**. Only the
  mail stops.

**A timed period is capped at a week** (`PETDOOR_NOTIFY_QUIET_MAX_S`), and a
longer duration is *refused* rather than quietly shortened — the same rule the
firmware applies to a maintenance window, for the same reason. Going quiet with
no end at all is a separate request with its own confirmation, so a mistyped
duration cannot become one.

It expires by itself, and the deadline lives in the database: a quiet period
that passed while the server was down is simply over when it comes back, with
nothing needing to run at the moment it ended.

> **It is behind `--allow-web-control`, with the buttons that open the door.**
> Silencing the alerts is not an action on the door, but it is the action
> somebody would take *before* one — so it sits with the other writes rather
> than with the read-only dashboard. `POST /api/notify` is matched by the same
> `/api/*` rule as everything else private, so a deployment that followed the
> proxy instructions here already covers it.

#### The watchdog, which is the only alert the door does not send

Every alert above depends on the door **sending** something. A door that has
lost WiFi, browned out, or whose ESP32 has died sends nothing by definition — so
the more completely it fails, the less this system has to say about it. Silence
looked exactly like a door with nothing to report.

So the server watches the *absence*: a background pass every five minutes mails
if any door's last upload is older than `PETDOOR_STALE_AFTER_S` (default two
hours), and mails again when it comes back. One message per outage, not one per
check.

Two hours is roughly four missed heartbeats. A healthy door calls in every 30
minutes even with nothing happening, and misses one now and then to a busy radio
or an OTA window, so a single miss must not raise an alarm.

**It says the door may still be working.** The door decides entirely on its own
and never needs this server — a door that has dropped off WiFi can still be
letting the animal in and out perfectly well. What has been lost is the ability
to see or change anything remotely, and the message says so rather than implying
the door is dead.

The message says what was queued, for which door, when, from where, and — when
it came from the dashboard — **which signed-in account asked**, taken from the
identity the proxy passes through rather than anything the caller supplied. It
also mentions that a queued command can still be cancelled, because it can.

SMTP settings come from the environment (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`,
`SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_CRYPTO`), deliberately sharing the names a
host's other services already use, so one set of credentials serves all of them
rather than a second copy going stale on its own.

**Give it its own `SMTP_FROM` even so.** Sharing the credentials is sensible;
sharing the sender is not. A door telling you it opened should not arrive
looking like whatever else that host sends, and a dedicated address is one you
can filter on. Any address on a domain the relay is already authorised for
works — the SPF and DKIM that pass for one address on it pass for another.

**A relay having a bad afternoon never breaks a command.** The command is
queued before the mail is attempted, the send cannot raise into the caller, and
a failure is written to the server log — because a notification that never
arrives is otherwise indistinguishable from nothing having happened.

> **`SMTP_FROM` is a setting, not a guess.** A default like
> `petdoor@<somedomain>` sends as a domain you may not own, fails SPF and DKIM
> at any real relay, and quietly lands every future alert in spam — precisely
> the failure this feature exists to prevent. With nothing to send as, the
> server refuses and names the missing setting.

### How it is protected from other sites

Your proxy decides *who* you are, with a cookie. But a browser attaches that
cookie to any request to this origin — including one started by a completely
different site you happen to visit. Authentication alone does not prove the
request came from you.

Two checks close that, neither of which a cross-origin page can satisfy:

- **A custom `X-PetDoor-Control` header.** Browsers refuse to send one
  cross-origin without a CORS preflight, and this server answers no preflight,
  so the request is never made.
- **`Origin` must match `Host`** whenever the browser sends an `Origin`.

Every accepted and rejected command is written to the server log with the source
address, so there is a record of who opened the door and when.

---

### By voice

Alexa and Google Home can queue `door open`, `door close` and `door auto` as
well, and Alexa can set timers for them ("close in 30 minutes"). It is off
unless `PETDOOR_VOICE=1`, and it adds four routes that must pass the sign-in
because Amazon's and Google's servers have no session to present. They are
`/oauth/authorize`, `/oauth/token`, `/api/voice/alexa` and `/api/voice/google`,
and they are the only exception to "everything under `/api/` is private": list
those exact paths, never `/api/voice/*`, because the consent page,
`/api/voice/link`, must stay behind the sign-in, and so must
`/api/voice/timers`, which cancels voice timers from the Controls tab. Each
public route carries its own credential. See [VOICE.md](VOICE.md).

### On your phone, as an app

There is no separate mobile app. The dashboard is one: open it on the phone,
sign in, and use **Add to Home Screen** (Safari's share menu on an iPhone, or
**Install app** in Chrome's menu on Android). It then opens full screen from its
own PetDoor icon, straight to `/dashboard`, with the same tabs, controls and
logs as the browser, because it *is* the same page. A change to the dashboard is
a change to the app; there is nothing to rebuild or publish to a store.

What makes that work, all under `/assets/` and therefore public, because a
phone fetches the manifest without the sign-in cookie:

| File | What it is |
|---|---|
| `manifest.webmanifest` | name, icons, `start_url: /dashboard`, standalone display |
| `app-icon.svg` | the icon's source; the door mark inside the central 80%, so it survives a launcher's circular crop |
| `app-icon-180.png`, `-192.png`, `-512.png` | rendered from the SVG: iOS home screen, Android, and the large/maskable size |

Re-render the PNGs after editing the SVG:

```bash
cd tools/logserver/assets
for s in 180 192 512; do rsvg-convert -w $s -h $s app-icon.svg -o app-icon-$s.png; done
```

**Deliberately no service worker, so no offline mode.** An offline copy of
this page would show a door position that is no longer true and let you queue
commands into nothing. When the phone cannot reach the server, the app says so
the way the browser does, and that is the honest answer.

Opened as an app, the site bar keeps only the mark and "Your door", the page
keeps clear of the notch and the home indicator, and the page's own
**Refresh** button gets a thumb-sized target, because an installed app has no
reload button. The sample dashboard at `/demo` is not installable: an app made
from it would open somebody's private door.

## Protecting the private routes

The split is only worth anything if something enforces it. The server listens on
localhost; your proxy decides who reaches which path.

Whatever you use, the rule is the same shape:

| Path | Who |
|---|---|
| `/`, `/demo*`, `/images/*`, `/assets/*`, `/health` | anyone — `/assets/*` must be public or `/` renders unstyled |
| `/dashboard`, `/api/*`, `/table`, `/export.csv` | you — `/api/*` **includes `/api/command`, which opens the door, and `/api/notify`, which silences the alerts** |
| `/ingest` | the door — POST only, HMAC-signed, **never** behind the login |

**`/ingest` must stay outside the login.** The door signs its uploads with the
shared key and cannot complete a browser sign-in flow. Put it behind SSO and
uploads fail silently with a redirect the firmware records as an HTTP error.

### Caddy

```caddyfile
petdoor.example.com {
    # Private: everything derived from the log
    @private path /dashboard* /api/* /table* /export.csv*
    basic_auth @private {
        you $2a$14$...        # caddy hash-password
    }
    reverse_proxy 127.0.0.1:8080

    # Set these too. The dashboard shows when a house is empty, so it wants the
    # stricter end of each: DENY rather than SAMEORIGIN, no-referrer rather
    # than strict-origin-when-cross-origin.
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Frame-Options           "DENY"
        X-Content-Type-Options    "nosniff"
        Referrer-Policy           "no-referrer"
        Permissions-Policy        "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        -Server                   # the log server announces its Python version
        # Report-Only to begin with — see below. This reports, and blocks nothing.
        Content-Security-Policy-Report-Only "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
    }

    # A security contact behind a sign-in page is not a security contact, so this
    # goes with the PUBLIC routes, explicitly, rather than falling through to the
    # private catch-all. Served by the proxy rather than the app so a deploy
    # cannot break it.
    handle /.well-known/security.txt {
        header Content-Type "text/plain; charset=utf-8"
        respond `Contact: mailto:you@example.com
Expires: 2027-01-01T00:00:00.000Z
Policy: https://github.com/you/PetDoor/blob/main/SECURITY.md
` 200
    }
}
```

With an identity provider, replace `basic_auth` with your `forward_auth` block
against the same `@private` matcher — the matcher is the part that matters.

**Put the headers on the HTTPS vhost only.** If you run a second plain-HTTP
vhost so the door can reach `/ingest` without TLS — which is the usual shape,
because an ESP32 cannot afford a handshake — it must not carry HSTS. HSTS is
ignored on a plaintext response anyway, and advertising it there is just
confusing.

**The CSP above is `-Report-Only`, and that is step one of two.**
`dashboard.html` is a single file with its script and style inline plus two
inline `on*` handlers, so the enforcing version of that same policy would break
it outright — and the failure looks like a server fault, not a header.

Report-Only cannot break anything: the browser enforces nothing and logs what it
*would* have blocked. Load `/dashboard`, open the console, and the violations are
the inventory of what the page actually needs. Step two is to move the inline
script and the two handlers into a served file, then drop `-Report-Only`.

The two font permissions are real and will survive into the enforcing policy:
the page loads IBM Plex, so `fonts.googleapis.com` serves the stylesheet and
`fonts.gstatic.com` serves the font files — different directives, both required.
Drop both if you self-host the fonts, which is the tidier end state.

### nginx

```nginx
server {
    server_name petdoor.example.com;

    location ~ ^/(dashboard|api|table|export\.csv) {
        auth_basic           "PetDoor";
        auth_basic_user_file /etc/nginx/petdoor.htpasswd;
        proxy_pass           http://127.0.0.1:8080;
    }

    location / {                       # public page, images, health, ingest
        proxy_pass http://127.0.0.1:8080;
    }
}
```

`htpasswd -c /etc/nginx/petdoor.htpasswd you` creates the password file.

### Apache

```apache
<Location "/dashboard">
    AuthType Basic
    AuthName "PetDoor"
    AuthUserFile /etc/apache2/petdoor.htpasswd
    Require valid-user
</Location>
# repeat for /api, /table, /export.csv
ProxyPass        / http://127.0.0.1:8080/
ProxyPassReverse / http://127.0.0.1:8080/
```

### Checking it

```bash
curl -o /dev/null -w '%{http_code}\n' https://petdoor.example.com/            # 200
curl -o /dev/null -w '%{http_code}\n' https://petdoor.example.com/health      # 200
curl -o /dev/null -w '%{http_code}\n' https://petdoor.example.com/dashboard   # 401
curl -o /dev/null -w '%{http_code}\n' https://petdoor.example.com/api/events  # 401
```

If `/api/events` returns 200 without a credential, your rule is matching the
page but not the data behind it, and the analytics are protected in appearance
only. That is the check worth running after any proxy change.

### If you would rather not publish anything

Put the whole host behind the login. The public page is a convenience, not a
requirement, and nothing in the door depends on it.

---

## Managing a door you can no longer reach

Once the door is installed the serial console is gone, and with it the only way
to open an OTA window or change a threshold. The server's reply to an upload
doubles as a command channel that closes that loop — signed with the same key,
and unable to change the WiFi, endpoint or key it depends on.

```bash
python3 petdoor-logserver.py --queue pulse 500
python3 petdoor-logserver.py --queue ota        # then push firmware
python3 petdoor-logserver.py --commands         # queued / delivered / acknowledged
```

Full command set and the reasoning: **[REMOTE-CONFIG.md](REMOTE-CONFIG.md)**.

---

## Managing the shared key

```bash
ssh you@host
cd /opt/petdoor
python3 petdoor-logserver.py --show-key      # what the door should be using
python3 petdoor-logserver.py --rotate-key    # issue a new one
python3 petdoor-logserver.py --no-key        # accept unsigned uploads
```

**Rotating takes effect immediately.** The door's next upload is rejected until
you reflash it with the new key — deliberately, since a key you could change
without touching the door would not be worth much. The door says so plainly:

```
[wifi] upload REJECTED (HTTP 401) — the server did not accept our signature.
[wifi] events are kept locally and will be retried
```

Nothing is lost meanwhile. Events stay in the door's ring and go up once the key
matches, as long as you fix it before 128 newer events push them out.

---

## When it does not work

| Symptom | Where to look |
|---|---|
| Dashboard says "could not reach the log server" | `sudo systemctl status petdoor-log` |
| Door logs `HTTP 401` | Key mismatch — compare `--show-key` with `secrets.h` |
| Door logs `HTTP 404` | The URL must end in `/ingest` |
| Door logs `endpoint unreachable` | Firewall, wrong IP, or nginx not proxying |
| Door logs `could not associate` | WiFi credentials or signal, not the server |
| Dashboard is empty but ingest returns 200 | Events arrived with no clock; check the plain `/table` view |

On the server:

```bash
sudo journalctl -u petdoor-log -f      # live, including rejected uploads
```

A rejected upload is logged with the reason, so a key mismatch is visible from
both ends.

---

## Privacy

Door events say when somebody is coming and going from your house. On a LAN that
stays between your devices. If you publish it, put it behind TLS and consider
whether it should be reachable without a login at all — nginx `auth_basic` is
two lines, and the [nginx docs] cover it.

The log server itself has no accounts and no login: it assumes whoever can reach
it is allowed to read it. That is fine on a home network and is the reason the
LAN option is the recommended one.

[nginx docs]: https://docs.nginx.com/nginx/admin-guide/security-controls/configuring-http-basic-authentication/
