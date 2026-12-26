# Pulse — Workflow

Everything you do, in order, with the expected output at each step.

Nothing here costs money. No published app, no hosting, no billing account.

---

## Where the API credentials go — the short answer

**One command, once:**

```bash
python -m pulse setup
```

It finds the `client_secret_*.json` you downloaded from Google Cloud (checks the
current folder and `~/Downloads`), or prompts you to paste the two values. It
writes a `.env` file in the project root with `chmod 600`.

Every command reads `.env` automatically. **There is nothing to `export`, and
nothing to re-enter when you open a new terminal.** `.env` is in `.gitignore`,
so it can never be committed.

```
.env
├── GH_CLIENT_ID      = ...apps.googleusercontent.com
├── GH_CLIENT_SECRET  = GOCSPX-...
└── PULSE_TZ          = America/Chicago
```

Real environment variables still override the file, so a launchd job or a
one-off `GH_CLIENT_ID=... python -m pulse ...` works as you would expect.

---

## The mental model

```
Fitbit Air  ──Bluetooth──▶  Google Health app  ──▶  Google's servers
   (records                    (on your phone)          (stores history)
    every 2 s)                                                │
                                                     hourly, ~15 requests (GitHub Actions)
                                                              ▼
                                          pulse.db (raw JSON)  ─push.py─▶  Supabase (one row / night)
                                                                                │
                                                                    anon key, RLS, read-only
                                                                                ▼
                                                                    the PWA  (../public/)
```

Nothing polls Google continuously. The hourly job downloads a few days of
stored history, computes every night, and upserts to Supabase; the PWA reads
that. The 2-second resolution lives in the *stored data*, not in how often you
ask for it. There is no local dashboard — `render.py` keeps only `compute()`,
the numeric pipeline `push.py` calls.

---

## Step 1 — Run it with no Google account at all

Do this first. It proves the software works before credentials can confuse
anything.

```bash
cd pulse
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python -m pulse demo
```

**Expected output**

```
generating 30 synthetic days in the v4 wire format ...
ok  30 nights, 90,420 heart-rate samples
    newest: strain 12.3  recovery 61  sleep 78
```

`demo` synthesises data shaped byte-for-byte like the real API returns, then
runs the whole pipeline on it — parsing, metrics, the Supabase row shaping —
without touching an account. If it prints numbers, the code is fine; anything
that breaks later is a credentials or account problem, far easier to debug.

`python -m pulse test` additionally pins the formulas (see METRICS.md).

The front end is the PWA in `../public/` — run it with `npx vercel dev` from
the repo root, or open the deployed URL. Its demo mode (`?demo=1`) reads
`../public/demo.json`, rebuilt by `../gen-demo.mjs`.

---

## Step 2 — Google Cloud console

You have already created the OAuth client. A few things to confirm.

### 2a. API enabled

**APIs & Services → Library** → search **Google Health API**. It should say
**Manage**. If it says **Enable**, click it.

Skipping this gives you a successful login followed by a baffling 403 on every
data call.

### 2b. Publishing status — now "In production", unverified

**The app is in Production** — confirmed 2026-09-10 at Google Auth Platform
→ Audience → Publishing status. That status flip is free and instant, and it
is all that is needed: an unverified Production app works indefinitely for a
single user. Do **not** click "Back to testing".

**Production and verified are two separate things.** "Publish app" moves the
status to Production straight away. Verification — the brand / security
review — is a separate gate, and an unverified Production app:

- shows the "Google hasn't verified this app" screen — fine, it is only you
  (Advanced → Continue, once per login)
- is capped at 100 users for unapproved sensitive scopes — fine, you are 1
- issues refresh tokens with **no 7-day expiry**. That clock is *Testing*
  only. This is the whole reason to be in Production.

The one open-ended risk: Google could someday require verification for these
restricted scopes and restrict the app until it is done. No timer, and
historically loose for tiny single-user apps — but if it happens, you are
back to the domain problem below.

**Why verification itself can't pass here** (kept because it is worth having
next time this comes up). `googlehealth.*` scopes are classified
*sensitive / restricted* (real health data), so going for verification
routes you through an actual **brand-verification review**. That review
flagged four things, in order:

1. App name **"Fitbit Air"** — that's Google's own product name; naming your
   app after it reads as brand impersonation.
2. App name doesn't match the name on the home page — direct consequence of #1.
3. The logo doesn't identify a distinct brand — a logo was uploaded that had
   no reason to be there for a single-user tool; removed.
4. **"The website of your home page URL is not registered to you."** This is
   the one that stuck.

Issues 1–3 are a five-minute fix (rename the app, e.g. to `Pulse`; remove the
logo) and resolved cleanly.

**Issue 4 did not resolve, and here's why it structurally can't.** The home
page was `https://<project>.vercel.app` — a subdomain of `vercel.app`, which
is registered on the [Public Suffix List](https://publicsuffix.org/): the
registry browsers and platforms use to mark shared, multi-tenant hosting
domains (same category as `github.io`, `netlify.app`) where no single
subdomain is treated as owning the parent. Proof was pursued two different
ways:

- **Google Cloud's own "Authorized domains" field on the Branding page**
  rejects the bare `vercel.app` outright: *"Invalid domain: must be a top
  private domain."* Adding the specific subdomain (`your-project.vercel.app`)
  IS accepted there with no error.
- **Google Search Console** was verified via the HTML-tag / URL-prefix method
  (proves you control the *content* at that exact URL) — genuinely succeeded,
  confirmed "Ownership verified."

Resubmitted for re-verification anyway, since Search Console passing was real
new evidence. **Same "not registered to you" error came back regardless.**
Two independent proofs of content ownership, both accepted by their own
respective systems, and the branding reviewer still refused the domain. That
combination is conclusive: this isn't a technical gap to route around, it's
Google's OAuth brand policy deliberately excluding shared-hosting domains as
a matter of policy, specifically because *anyone* can spin up a
`*.vercel.app` subdomain — allowing one to count as a "home page" would let
any app claim an established web presence it doesn't actually have. No amount
of resubmission changes that. **Stop trying if you land here again; it will
not pass without an independently-owned domain.**

**Other routes considered and ruled out**, for the record:
- **Google Workspace "Internal" app type** (skips verification entirely) —
  real mechanism, only available if the account is on a paid Workspace
  organization. A personal `@gmail.com` can't use it, and Workspace costs
  more per month than a domain costs per year regardless.
- **A different free/shared subdomain service** — same Public Suffix problem
  in a different costume; solves nothing.
- **Automating the human consent step itself** (headless browser, stored
  Google password) — not attempted, on purpose. Storing a password in a
  script is exactly the failure mode OAuth exists to prevent, and Google
  actively detects and blocks automated login — the likely outcome is the
  account getting flagged, not a working pipeline.
- **Dropping to non-sensitive scopes** to dodge the review — would lose most
  of what the app actually does (steps, sleep, HRV).

**If verification is ever actually needed** (Google forces it — see the risk
note above), the two paths that would pass:
- **A real, independently-registered domain** (~$10–13/yr at cost, e.g.
  Cloudflare Registrar or Porkbun — avoid teaser-priced TLDs that jump in
  price after year one) pointed at the deployment.
- **GitHub Student Developer Pack**, if eligible — includes a free Namecheap
  domain for a year, same effect at zero cost for that year.

Until then, unverified Production covers it — see 2d for the refresh token.

Either way, Branding needs a home page and privacy policy URL before
`Publish app` is even clickable — the fields are still worth having filled in
correctly regardless of which path you take:

| Branding field | Value |
|---|---|
| Application home page | `https://fitbitair-pwa.vercel.app` |
| Application privacy policy link | `https://fitbitair-pwa.vercel.app/privacy.html` |

(`public/privacy.html` in this repo's root, not `pulse/` — exists for exactly this.)

### 2d. Minting the refresh token — `refresh_login.sh`

The CI (`sync.yml`) authenticates with a refresh token in the
`GH_REFRESH_TOKEN` repo secret. To mint or replace it:

```bash
./refresh_login.sh
```

Opens the browser, you click through Google's consent screen once (the
"hasn't verified this app" warning is expected — Advanced → Continue), and it
either updates the `GH_REFRESH_TOKEN` GitHub secret directly (if `gh` is
installed and authed) or prints the new token ready to paste in by hand at
**Settings → Secrets and variables → Actions** on the repo.

Now that the app is in Production (2b), a minted token has **no 7-day
expiry** — this is a one-time step, not a weekly habit. Re-run it only if the
sync starts failing auth for another reason: access revoked at
myaccount.google.com/permissions, a Workspace session-control policy on the
account, a Google password change, or >100 live refresh tokens for the
client. The PWA's own sync-staleness banner surfaces any of these.

Historical note: while the app was in Testing (through early 2026-09) this
consent — refresh token included — expired 7 days flat after each login
regardless of activity, and this script was a weekly chore.

### 2c. Scopes

**Test users** no longer matter in Production — that list only gates Testing
mode. Any account can consent now (through the unverified-app screen).

**Data access** should list exactly three, all flagged *Restricted*:

```
.../auth/googlehealth.activity_and_fitness.readonly
.../auth/googlehealth.health_metrics_and_measurements.readonly
.../auth/googlehealth.sleep.readonly
```

---

## Step 3 — Plug in the credentials

```bash
python -m pulse setup
```

**If you downloaded the JSON**, it finds it automatically:

```
found credentials in /Users/you/Downloads/client_secret_1234-abc.json

wrote /Users/you/Downloads/pulse/.env  (chmod 600)
  Every command reads this automatically. Nothing to export.

next:  python -m pulse login
```

**If not**, it prompts:

```
Paste the two values from Google Cloud Console
  (APIs & Services -> Credentials -> your OAuth 2.0 Client ID)

  Client ID     : 1234-abc.apps.googleusercontent.com
  Client secret : GOCSPX-xxxxxxxx
  Timezone [America/Chicago] :
```

You can also point it straight at a file:

```bash
python -m pulse setup ~/Downloads/client_secret_1234-abc.json
```

Verify:

```bash
python -m pulse status
# credentials : set
# timezone    : America/Chicago
```

If it warns that your client is a **Web application** type, either recreate it
as **Desktop app** (simpler — no redirect URIs to register), or add both
`http://localhost:8765/callback` and `http://127.0.0.1:8765/callback` to its
Authorized redirect URIs.

---

## Step 4 — Connect

```bash
python -m pulse login
```

**What happens**

1. Browser opens.
2. **"Google hasn't verified this app"** → click **Advanced** → **Continue**.
   This is the entire consequence of not publishing an app. Once only.
3. Approve the three scopes.
4. The tab shows a dark **Connected** page. Close it.
5. Terminal confirms.

Pulse runs a web server on `127.0.0.1:8765` for about three seconds to catch
the authorisation code. Nothing is exposed to your network; the redirect never
leaves your machine.

Port busy? Add `PULSE_REDIRECT_URI=http://localhost:8799/callback` to `.env` —
Desktop clients accept any loopback port with no console configuration.

---

## Step 5 — Doctor  ← run this before any real sync

There is no endpoint that tells you which data types an account has, so probing
is the only way to find out.

```bash
python -m pulse doctor
```

**Expected output**

```
timezone in use : America/Chicago
credentials     : set

probing each data type with a short window ...

  OK    heart-rate                      17,280 pts
        fields: beatsPerMinute, sampleTime
  OK    sleep                                1 pts
        fields: interval, metadata, stages, summary, type
  EMPTY daily-heart-rate-variability         no points in this window
  ...

  5/7 data types returning data
```

**How to read it**

| Result | Meaning |
|---|---|
| `OK` | Data is flowing. The `fields:` line shows the **real** field names. |
| `EMPTY` | Not an error. Your Air has not recorded that metric in the window — normal for HRV or SpO2 if you have not worn it overnight yet. |
| `FAIL` | Real problem. The message says which. See troubleshooting. |

You need **at minimum** `heart-rate` and `sleep`. The daily metrics are
enrichment; the pipeline degrades gracefully without them (recovery falls back
to a neutral baseline, and resting HR is estimated from your sleeping minimum).

**`daily-sleep-temperature-derivations`** (overnight skin-temperature variation
— the Fitbit app's "Skin Temperature" screen) was added on spec. `doctor` will
show whether your account returns it and the real field name; if it comes back
`FAIL` with a `400`, the type name or filter path is wrong and it can be
removed from `config.DATA_TYPES` — a failing sync of one optional type no
longer aborts the whole run, it just prints `skipped`.

**If a field name differs from what Pulse expects, it still works.** The parser
falls back to the single numeric field in the payload. The v4 schema is pre-GA
and still moving, so this is deliberate.

---

## Step 6 — Pull real data

Start small.

```bash
python -m pulse sync 7
```

Seven days, not thirty: if scopes or the account are wrong you find out in
thirty seconds instead of five minutes.

**Expected output**

```
pulling 7 days from the Google Health API ...
  heart-rate                        138,240 points
  sleep                                   8 points
  steps                                 912 points
  daily-resting-heart-rate                8 points
  daily-heart-rate-variability            8 points
  daily-respiratory-rate                  8 points
  daily-oxygen-saturation                 8 points
  daily-sleep-temperature-derivations     8 points
ok  cached. Next:  python -m pulse push
```

Heart rate dominates because 2-second sampling is roughly 17,000 points a day.
Counts are one higher than the days you asked for: Pulse fetches an extra day so
the oldest *local* day is complete rather than truncated at the UTC boundary.

Then `python -m pulse push` computes every night and upserts to Supabase. A
first run also needs the schema (`sql/schema.sql`) and, if you set up before
Recovery Load, the one-off `sql/migrations/001_recovery_load.sql`.

Then backfill:

```bash
python -m pulse sync 30
```

Check state any time:

```bash
python -m pulse status
```

---

## Step 7 — Onto the phone

There is no local dashboard to move around. The front end is the **PWA**
deployed from this repo's root (Vercel), reading from Supabase.

- Open the deployed URL in Safari → **Share → Add to Home Screen** for a
  full-screen icon.
- Sign in with the email + password you created in Supabase
  (**Authentication → Users**). Password, not a magic link — a magic link
  authenticates Safari, which is a different storage partition from the
  home-screen app.
- Without a sign-in it shows the demo (`?demo=1`, synthetic data).

---

## Step 8 — Automate

**What's actually running: GitHub Actions**, not this section. See
[`../.github/workflows/sync.yml`](../.github/workflows/sync.yml) — hourly,
`pulse push sync`, six repo secrets (documented in the repo root
[`README.md`](../README.md)). With the app in Production (2b) the refresh
token no longer expires on a schedule, so there is nothing to keep alive —
re-run [`refresh_login.sh`](#2d-minting-the-refresh-token--refresh_loginsh)
only if auth actually breaks.

A run used to take ~4 min — 30 one-day heart-rate requests in series. Now the
catch-up sync pulls only **~5 days of heart-rate** (a finished day never
changes, and HR is the one heavy type at ~17k points/day), a full **~35-day
window of the cheap daily/sleep/steps types** so `push` can still compute a
30-day trailing baseline, and it fires every request **concurrently**.
`build_rows()` keys off the heart-rate days, so only those ~5 nights are
upserted — the rest of Supabase is already correct. A run is now well under a
minute. **Nothing is cached between runs**: this repo is public, and `pulse.db`
is raw health history. **Actions → Run workflow → full: true** re-pulls 120 days
of everything and re-pushes every night, for a `metrics.py` change or a repair.

The `launchd` approach below is the alternative for running this **entirely
on a Mac**, with no GitHub Actions and no repo secrets involved at all — never
switched to, since Actions covers it without needing this machine to stay on.
Left here in case that trade-off (own machine, own uptime, no cloud secrets)
is ever preferred over the current setup.

`cron` on modern macOS needs Full Disk Access, so `launchd` is more reliable.
Because credentials live in `.env`, the plist does not need to carry them.

```bash
mkdir -p ~/Library/LaunchAgents
cat > ~/Library/LaunchAgents/local.pulse.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
 "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.pulse</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PWD/.venv/bin/python</string>
    <string>-m</string><string>pulse</string><string>push</string><string>sync</string>
  </array>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>$PWD/sync.log</string>
  <key>StandardErrorPath</key><string>$PWD/sync.log</string>
</dict></plist>
EOF

launchctl load ~/Library/LaunchAgents/local.pulse.plist
```

`sync` with **no number** is catch-up mode: a fixed ~5-day window of
heart-rate and ~35 days of the daily metrics, merged into whatever the local
`pulse.db` already holds. A partially-synced night gets corrected on the next
run. Off for longer than ~5 days? Run `pulse sync 14` once to fill the
heart-rate gap; the daily metrics self-heal from the 35-day window.

Check it ran: `tail sync.log`.

---

## Command reference

| Command | Network? | Writes | Purpose |
|---|---|---|---|
| `demo [days]` | no | `pulse-demo.db` | Synthetic data through the whole pipeline — a fast check. Never touches your real cache. |
| `setup [json]` | no | `.env` | Store client ID/secret and timezone. |
| `login` | yes | `.token.json` | One-time browser sign-in. |
| `doctor [days]` | yes | nothing | Probe types, show real field names. |
| `sync [days]` | yes | `pulse.db` | Pull. No number = catch up. Requests run concurrently. |
| `push [days\|sync]` | yes | Supabase (`pulse.db` if a number/`sync`) | Compute every night and upsert. `sync` = catch-up pull + push (the CI path). A number pulls that many days first. |
| `test` | no | nothing | Run the metrics formula tests (METRICS.md). |
| `status` | no | nothing | Credentials, connection, cache. |

Bare `python -m pulse` prints help and touches nothing.

---

## What each number means

Full write-up, with the constants and the research behind them, in
**[METRICS.md](METRICS.md)**. The short version:

### The three headline KPIs

| KPI | Range | How it is computed |
|---|---|---|
| **Day strain** | 0–21 | Banister TRIMP-exp over the day's **waking** heart rate, log-compressed. Sleep is excluded — an elevated overnight resting HR is recovery cost, not training load. The line on the history chart is your recovery-scaled **ceiling**, a number to stay under. |
| **Recovery** | 0–100 | 55% HRV + 25% inverted resting HR + 20% sleep performance, each a z-score against your own trailing 30-day baseline. |
| **Sleep score** | 0–100 | **quality × how much of your `need` you slept.** quality = "how well you slept" (efficiency, REM/deep vs your own recent normal, wake-ups, timing — 65%) + "how settled your body got" (overnight HRV / resting HR vs baseline — 35%). A short night is capped however clean it was; a drinking night is docked through its real signal, not a per-drink penalty. |

### Everything else

| Metric | How |
|---|---|
| **Zones** | Karvonen heart-rate *reserve* from today's resting HR and Tanaka HRmax (208 − 0.7 × age), not the 220 − age shortcut. Five buckets that tile the whole day, so they sum to your recording time. |
| **Strain ceiling** | `6.0 + 0.09 × recovery`. Recovery 100 → 15.0, 50 → 10.5. A number to stay under, not a target — undershooting on a bad day is the right call. |
| **Sleep need** | A flat **7 h** personal baseline (`cfg.SLEEP_NEED_MIN`), plus up to 30 min the night after a hard day. Not the population 8 h, and debt is **not** added in. Your 8 h "goal" is a separate stretch target. |
| **Sleep debt** | Rolling shortfall vs `need` over the last 14 nights, recent nights weighted heaviest, capped at 5 h. Sleep at `need` and it falls to zero. |
| **Consistency** | Circular standard deviation of bedtime over 14 nights, mapped to 0–100. Circular maths is required because bedtimes wrap midnight. |
| **ACWR** | 7-day TRIMP ÷ 28-day TRIMP (waking-only). 0.8–1.3 is the conventional safe window. |

---

## Expectations worth setting

**Today's strain will look low.** You are looking at the day before it is over.
The card shows a "day in progress" note. Strain accumulates.

**Data is minutes to tens of minutes old.** The watch syncs to your phone about
every 15 minutes in the background, or immediately when you open the Google
Health app; on top of that the hourly push, and Google's own processing lag.
The PWA header shows how stale the last sync is and turns amber past ~100 min.

**Naps don't become "last night".** A session under 3 hours is never scored as
the main sleep. It is stored and shown as a nap on the day it started; its
minutes count toward sleep debt and nothing else — not the night, the score's
night, or recovery (`NAPS_COUNT_TOWARD_DEBT` in `config.py`). The Air only
detects a nap after ~45 min of stillness.

**Recovery needs history.** Z-scores need at least five prior days. Before that
it sits near neutral by design, not by accident.

**Sleep score needs stage data.** If your Air has only synced `CLASSIC` sleep
(no hypnogram), that night is skipped. Wear it overnight and sync again.

**Sleep score's "how settled" half needs ~5 nights of HRV.** Until then the
score is the "how well you slept" half alone, and the REM/deep components use
fixed healthy ranges rather than your own baseline (which needs ~7 nights).

**A `metrics.py` change needs a full re-sync.** The Supabase rows are computed
at sync time, so retuning a constant only takes effect for nights synced after.
Actions → Run workflow → **full: true** re-pulls 120 days and re-pushes every
night.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `403` with `UberMint` / `GaiaMint` | Legacy Fitbit account consented instead of a Google Account | Sign out of the Google Health app, sign back in via **"Continue with Google"** |
| `403` otherwise | API not enabled, or scopes not consented | Enable **Google Health API**, re-run `login` |
| `invalid_grant` on token refresh | Access revoked, a Workspace session policy on the account, or a password change (the 7-day Testing clock no longer applies — 2b) | `./refresh_login.sh` |
| `access_denied` on the consent screen | Consent was cancelled, or the app got restricted pending verification | Retry `login`; if it persists, check **Verification Center** in the console |
| `redirect_uri_mismatch` | Web client without loopback URIs | Recreate as **Desktop app**, or register both `localhost` and `127.0.0.1` |
| `Cannot listen on port 8765` | Port in use | Add `PULSE_REDIRECT_URI=http://localhost:8799/callback` to `.env` |
| `No refresh token returned` | Google withholds on repeat consent | Revoke at **myaccount.google.com/permissions**, log in again |
| `Missing credentials` | `.env` not written | `python -m pulse setup` |
| `No heart-rate data cached` | Sync has not run or returned nothing | `python -m pulse doctor` |
| `No usable sleep sessions` | Only CLASSIC sleep synced (no stages) | Wear it overnight and sync again |
| `400` mentioning query range | Window too large | Already chunked (1 day HR, 30 others). Report it if you see this. |
| `429` | Rate limited | Wait a minute. Limit is 300 req/min; a sync uses ~14. |
| Evening workouts on the wrong day | Timezone unset | `PULSE_TZ` in `.env`, or `PULSE_TZ` repo secret for CI |
| Times still on the old clock after a flight | The band has not synced to the phone since landing | Open Google Health to sync it; the next hourly run picks it up. Leave `PULSE_TZ` on home |
| PWA shows the demo when you expect your data | Not signed in, or the sync hasn't populated anything | Sign in (Supabase → Authentication → Users); check `sync_state` |
| Push `400` naming a column | Schema out of date | Run `sql/schema.sql` on a fresh project, or the migration in `sql/migrations/` |

---

## Privacy

Google's servers → your Mac (`pulse.db`, raw JSON) → Supabase (one computed
row per night). No analytics, no telemetry, no third party beyond Supabase and
the Vercel functions in `../api/`.

`.env` and `.token.json` hold your credentials and refresh token, both written
`0600` and both in `.gitignore`. Revoke Google access at
**myaccount.google.com/permissions**.

The PWA reads Supabase on the **anon key** — public by design, fenced by RLS so
`authenticated` (you, and only you — sign-ups are off) is the only role that
can read anything. The tap endpoint (`../api/tap.js`) uses the `service_role`
key server-side and a separate tag token that can only *append* a drink. See
`sql/schema.sql`.
