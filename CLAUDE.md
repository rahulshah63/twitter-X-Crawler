# CLAUDE.md — alpha-radar operator context

Read this before touching anything. It is the accumulated cost of debugging
sessions you should not have to repeat. Everything here was measured on the
live host, not inferred.

**No secrets in this file.** Where a credential is needed, the path on the
server is given. Read it there.

---

## What this is

Crawl a hand-picked set of X accounts every 10 minutes, label them by rules you
can read, hand a human the shortlist newest-first. An analyst skill then **proposes**
opportunities and stories; nothing is published until an admin approves.

**No model runs in the crawl.** Judgement is invoked deliberately, afterwards.

```
40 accounts → capture (systemd, 10min, 4 most-overdue) → classify (code, labels only)
  → vault/raw/*.jsonl (SOURCE OF TRUTH) → index.db → Datasette
  → capture writes state/notes-trigger → alpha-notes.path → LLM note pass
  → vault/posts/*.md + note tables in index.db
```

---

## First 60 seconds — is it healthy?

Run these before believing anything else. **Check the output, not the exit code.**

```bash
# 1. is the box reachable, and on which port?
curl -sS https://44-219-48-165.sslip.io/api/health          # {"ok":true,"auth":{...}}
nc -z 44.219.48.165 22 || echo "SSH blocked — see the firewall note below"

# 2. is data actually arriving? (the question exit codes will NOT answer)
curl -sS -u "alpha:<pw>" "https://44-219-48-165.sslip.io/index.json?sql=\
select max(captured_at) last_capture, count(*) posts, count(distinct handle) handles from posts&_shape=array"

# 3. on the box
systemctl list-timers "alpha-*" --no-pager
grep -E "^2026-" /opt/alpha-discovery/vault/capture.log | tail -10
… bin/alpha session                                          # see the run-it-this-way block
```

`last_capture` more than ~30 min old while timers look fine is the dangerous
case. Symptom-to-cause:

| symptom | look at |
|---|---|
| SSH times out, 443 fine | Lightsail port-22 CIDR — **below** |
| runs `rc=0` but 0 posts for hours | rotation starvation / `hwm.json` coverage — **below** |
| red "session dead" but the cookie works | the flaky check — **Session** |
| timer says `NEXT -` | oneshot mid-run (jitter), not a dead timer |
| every run refuses to start | `vault/.capture.disabled` exists (rc=3 challenge) |
| `v_proposed` empty | probably nothing pending — `open` **means approved** |
| a Datasette fix looks unlanded | Caddy cache headers |
| a reviewer has the old skill | GitHub is behind the server |

## Access

| what | how |
|---|---|
| SSH | `ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@44.219.48.165` |
| AWS | `--profile elitra --region us-east-1` (Lightsail instance `alpha-discovery`). The `default` profile's token is expired — always pass `--profile elitra`. |
| Datasette | `https://44-219-48-165.sslip.io` behind basic auth, user `alpha` |
| Write API | `https://44-219-48-165.sslip.io/api` |
| credentials | all in `/etc/alpha/alpha.env` on the box (`640 root:ubuntu`) |

### If SSH times out but 443 works, it is the firewall, not the box

Port 22 has been pinned to a single `/32` before. Check and fix:

```bash
aws lightsail get-instance-port-states --instance-name alpha-discovery \
  --profile elitra --region us-east-1
# put-instance-public-ports REPLACES the whole set — always include 80 and 443
aws lightsail put-instance-public-ports --profile elitra --region us-east-1 \
  --instance-name alpha-discovery \
  --port-infos 'fromPort=22,toPort=22,protocol=tcp,cidrs=0.0.0.0/0' \
               'fromPort=80,toPort=80,protocol=tcp,cidrs=0.0.0.0/0' \
               'fromPort=443,toPort=443,protocol=tcp,cidrs=0.0.0.0/0'
```

Diagnose first: `nc -z 44.219.48.165 22` vs `443`. If 443 answers and the API
returns 200, the host is healthy and only your IP is blocked.

---

## Running anything on the server — do it this way

`bin/alpha` needs the env, and `/etc/alpha/alpha.env` is `640 root:ubuntu`, so
`. /etc/alpha/alpha.env` works as `ubuntu` but not everywhere. The reliable
form, which is exactly how systemd runs it:

```bash
sudo systemd-run --quiet --wait --pipe --uid=ubuntu \
  --property=EnvironmentFile=/etc/alpha/alpha.env \
  --working-directory=/opt/alpha-discovery \
  /opt/alpha-discovery/bin/alpha <subcommand>
```

**Never `systemctl start alpha-capture` to test.** The timer fires every 10
minutes; landing on the same second merges the jobs and you get a confusing
`status=2` that is your own doing. Either wait for the timer or call
`bin/alpha timeline` directly.

### Layout

| | |
|---|---|
| code | `/opt/alpha-discovery` |
| secrets | `/etc/alpha/{alpha.env, x-session.json, x.creds.json}` |
| data | `/opt/alpha-discovery/vault/` |
| source of truth | `vault/raw/*.jsonl` — `index.db` is derived, safe to rebuild |
| state | `vault/state/{hwm.json, governor.json, last_run.json, .relogin.last}` |
| logs | `vault/capture.log`, `vault/capture.err` |

---

## Logs, and how to read them

`vault/capture.log` interleaves two writers — this trips people up:

- `2026-09-07T06:04:12Z ok: rc=0 …` — written by `run_capture.sh` (one per run)
- `{"run_id": …}` — written by the timeline tool itself
- `  @handle  kept=0 shots=0 stop=window 6.4s` — per account

So `grep -E "^2026-"` gives you run outcomes; the JSON lines can appear without
a matching `ok:` line if the wrapper was killed.

```bash
grep -E "^2026-" vault/capture.log | tail -20      # run outcomes
tail -40 vault/capture.err                         # python tracebacks
sudo journalctl -u alpha-capture -n 40 --no-pager   # systemd's view
```

**`budget_spent` in the JSON is a ROLLING-HOUR total, not the run's cost.** It
climbs 4 → 8 → 13 across runs in the same hour. Peak observed is ~28 of the
90/hour governor ceiling.

### Exit codes

| rc | meaning |
|---|---|
| 0 | ok |
| 1 | capture error |
| 2 | session dead — needs `alpha login` |
| 3 | **CHALLENGED** — capture auto-disables itself, do not retry |
| 4 | rate limited out |
| 5 | selector drift — X changed its DOM |

`rc=3` writes `vault/.capture.disabled` and every later run refuses to start.
That is deliberate. Retrying a challenge is how it becomes a ban. Clear it only
after a confirmed manual re-login: `rm vault/.capture.disabled`.

### Timers

```bash
systemctl list-timers "alpha-*" --no-pager
```

| unit | cadence |
|---|---|
| `alpha-capture.timer` | every 10 min (`OnCalendar=*:0/10`) |
| `alpha-watchdog.timer` | every 30 min |
| `alpha-digest.timer` | 09:00 UTC |
| `alpha-ui.service` · `alpha-api.service` | long-running |

`NEXT -` on the capture timer usually means the oneshot is mid-run (startup
jitter, `JITTER_MAX=120`), not that the timer is dead. Check
`systemctl is-active alpha-capture` and `pgrep -af sleep` before panicking.
**Never set `JITTER_MAX` near the timer interval** — a oneshot stuck
`activating` blocks its own timer.

---

## Session: how it works and how it fails

Three different things, often confused:

| artifact | what | used by |
|---|---|---|
| `/etc/alpha/x-session.json` | exported `storage_state` — an already-authenticated session | **capture, on the server** |
| `/opt/alpha-discovery/.profile` | a Playwright browser profile | `alpha login` on a GUI box |
| `/etc/alpha/x.creds.json` | username/password | autonomous re-login attempts |

`ALPHA_X_STORAGE_STATE` points at the first one. `alpha session` prefers it over
the profile — checking the profile on a server reported "session dead" on a
perfectly good session.

```bash
# check (5s when healthy)
… bin/alpha session          # → "session OK — @<handle>"
```

### The check can lie, and did

It loads `x.com/home` and looks for the account-switcher. It used to sleep a
flat 3s and read once, so a slow render reported `rc=2` "session dead" on a
cookie that then passed 8 consecutive checks. It now waits for the selector
(15s) and retries once. **A challenge is never retried.**

Before blaming the session, run the check 5-8 times. Transient failures are
common; a genuinely dead session fails every time.

### Autonomous re-login does NOT work from this host

Tested directly against a throwaway profile. X's answer:

> "We've temporarily limited your login. Please try again later."

…with the username correctly filled into step 1. So the form logic is right and
the headless launch works — **X rate-limits the login endpoint for this
datacenter IP.** No code fix reaches this.

Consequences, both already implemented:

- Re-login is capped at one attempt per `RELOGIN_COOLDOWN_MIN` (default 60),
  stamped in `vault/state/.relogin.last`. Before the cap, 6 runs/hour meant up
  to 5 login attempts in an hour — exactly how a temporary limit becomes a long
  one. Do not remove this.
- The diagnostic screenshot lands at **`profile_dir.parent/login-state.png`** —
  for `--profile-dir /tmp/x` that is `/tmp/login-state.png`. Always look at it;
  it usually contains X's literal explanation.

### Real recovery (the path that works)

On a machine with a GUI:

```bash
./bin/alpha login                                  # 2-STEP: username → Sign in → password
./bin/alpha session export -o /tmp/x-session.json  # refuses to write without auth_token
scp /tmp/x-session.json ubuntu@44.219.48.165:/tmp/
ssh … 'sudo mv /tmp/x-session.json /etc/alpha/ && sudo chown root:ubuntu /etc/alpha/x-session.json && sudo chmod 640 /etc/alpha/x-session.json'
```

Login is **two steps** — username, submit, *then* password on the next screen.
And never match `Continue` by substring: it also matches "Continue with phone",
which pushes the flow into **signup**. Use `get_by_role(..., exact=True)`.

### Testing re-login without risking the live session

```bash
… bin/alpha login --credentials /etc/alpha/x.creds.json --keep \
    --timeout 200 --profile-dir /tmp/relogin-test
```

`--profile-dir` overrides the one `bin/alpha` injects (argparse takes the last),
so `/etc/alpha/x-session.json` is untouched. Verify with `md5sum` before and
after. Check success by looking for `auth_token` in
`/tmp/relogin-test/Default/Cookies` — guest cookies only (`guest_id`, `gt`,
`__cf_bm`) means it failed.

---

## The rotation model — read before changing the roster

**Roster size does not change hourly load.** Load is
`accounts_per_run × runs_per_hour` = 4 × 6 = **24 visits/hour** whether the
roster is 20 or 60. A bigger roster only lengthens the revisit interval.

| roster | revisit | margin vs a 3h window | vs a 6h window |
|---|---|---|---|
| 20 | 50 min | 2h 10 — wasteful | 5h 10 |
| **40 (deployed)** | **~1h 40** | **~1h 20** | ~4h 20 |
| 60 (`SOFT_CAP`, not yet filled) | 2h 30 | 30 min — **breaks** | **3h 30** |
| 80 | 3h 20 | negative | 2h 40 — tight |

The binding constraint is **revisit interval < the capture window**, or posts
fall out of the window before we look.

**A 6h window costs far less than doubling suggests.** Measured 2026-09-09 on
the live session: `@WatcherGuru` 7.41s at 3h vs **9.21s at 6h** (+24%), with
`past-window=13` *identical* at both depths — most accounts simply do not have
enough recent posts to fill either window, so the extra depth buys margin
almost for free. Budget ~75s for a 4-account run at 6h, against a 600s timer.

**State as of 2026-09-09:** the roster holds 40 handles and `WINDOW_HOURS=3`,
which is correct for 40. The hard 60-account ceiling on `roster.sh add` is gone
— adding an account is no longer refused, it is *costed*: the tool prints the
revisit interval the addition produces and warns when it approaches the window.
**The window is not automatic.** Past ~40 accounts someone has to raise
`WINDOW_HOURS`, and the number to watch is the OBSERVED revisit interval now
reported on every Telegram card, not this table's arithmetic.

**The window is `WINDOW_HOURS` in `/etc/alpha/alpha.env`, NOT
`defaults.window_hours` in the yaml.** Nothing reads the yaml key — see the
gotchas.

`SOFT_CAP` in `lib/roster_edit.py` is a soft guard with a documented bypass
(`ALPHA_FORCE=1`), not a limit X imposes.

`cadence_h: 0.8` is deliberately *below* the revisit interval so everything is
always "due" and `--due-only` degrades to a pure most-overdue sort. At 60
accounts the revisit is 2h30, so raising `cadence_h` above ~2.5h is what would
make `--due-only` report "nothing due" and idle the timer.

**Under the session pool `cadence_h` changes meaning entirely** — it stops being
a no-op safety margin and becomes the actual revisit control, because a cycle
takes everything overdue rather than a fixed slice. See the pool section.

`tier` is provenance, not priority: 1 = hand-audited whitelist (the only
accounts captured), 2 = follow-graph via 2+ seeds, 3 = via one. Every account
is tier 1, so it is currently inert.

### Changing the roster

`config/accounts.yaml` is the only file the crawler reads. `scripts/roster.sh`
is the whole procedure, and it has **two ways in** — you need one of them, not
both:

| | you have | writes land | use it for |
|---|---|---|---|
| **token** | `ALPHA_ROSTER_TOKEN` | on the server, immediately | handing a colleague roster access with no shell |
| **ssh** | `ALPHA_KEY` | in this checkout, until `deploy` | operator work that keeps git and the server in step |

`ALPHA_MODE=api|ssh` forces it; the default is token mode when the token is set.
`check` needs neither credential — x.com is public.

```bash
./scripts/roster.sh check newaccount           # 404 = do not add it
./scripts/roster.sh list                       # what the SERVER is crawling now
./scripts/roster.sh add newaccount yield       # server (token) or local (ssh)
./scripts/roster.sh deploy                     # ssh mode: scp + index build
./scripts/roster.sh pull                       # ssh mode: server yaml -> git
```

`add` inserts in the same sorted position the generator uses, keeps the header
count honest, and refuses a duplicate, a malformed handle, an unknown lane, a
handle x.com 404s, or a 41st account (see the ceiling above; `ALPHA_FORCE=1`
after raising `window_hours`). All of those are 400s on the API, never 500s.
The next capture run picks the roster up on its own — **do not**
`systemctl start alpha-capture` to hurry it.

`lib/roster_edit.py` is the **one** editor; both the script and `POST /roster`
call it. Two copies of a yaml editor would drift, and roster drift is silent —
it produces no error, just an account that is not crawled.

**Token mode drifts from git by design.** The server's yaml changes and this
repo does not, so a later `deploy` from a stale checkout would revert it. Run
`./scripts/roster.sh pull` (needs the key) to bring the server's roster back
into git, then commit and push both remotes.

**Verify every new handle against a live X profile before adding it.** A dead
handle holds a rotation slot forever and — because an empty visit now stamps
`last_ok` — looks identical to a merely quiet account. Of 28 candidates checked,
3 were wrong: `@ethena_labs` does not exist, `@sparkdotfi` is really
`@sparkprotocol`, `@hyperliquidx` is `@HyperliquidX`. `roster.sh check` catches
the first kind (measured: `@0xKarim` 200, `@ethena_labs` 404) but an
unauthenticated GET cannot see suspended, protected, or dormant — open the
profile for those.

**The yaml is GENERATED, and `roster.sh` does not touch its source.** Durable
choices go in `CURATED` in `lib/select_accounts.py`:

```bash
./bin/alpha follows select --top 40 -o config/accounts.yaml   # without -o it only PRINTS
```

Nothing runs that on a timer, so an account added by `roster.sh` alone is
crawled indefinitely — until the day someone regenerates, when it disappears
with no error and no failed run. If it is meant to be permanent, paste it into
`CURATED` too; `./scripts/roster.sh curated <handle> <lane>` prints the line.

---

## Scaling past one session — the pool

One login doing the whole roster is the real ceiling, and it is a **detection**
ceiling, not a capacity one. Measured on the box: ~7.5s per account visit, a
4-account run finishing in 60s of its 600s window, governor at 24-28 of 90. Wall
clock and budget are nowhere near binding. What binds is that 24 visits/hour is
**576 page loads/day on one account**, already past the ~340/day that
`lib/sessions.py` uses as the shape of a person.

```
config/sessions.yaml  (gitignored — it names secret paths)
  → USE_POOL=1 → bin/alpha cycle → one WORKER PROCESS per session
      each with its own storage_state, its own egress IP, its own governor
      bucket, and its own shard of the roster
```

| piece | where |
|---|---|
| the pool + sharding | `lib/sessions.py` |
| the orchestrator | `lib/cycle.py` |
| per-session budget | `lib/governor.py`, keyed by scope |
| the opt-in | `USE_POOL=1` in `/etc/alpha/alpha.env` — **on since 2026-09-09** |

**`cadence_h` lives PER ACCOUNT, not just in `defaults`.** All 40 blocks in
`config/accounts.yaml` carry their own `cadence_h`, and the per-account key wins
in both `cycle.py` and `timeline_capture.py` — so editing only the `defaults:`
line is a silent no-op that leaves every session sweeping its whole shard every
ten minutes. The generator's `CADENCE` table in `lib/select_accounts.py` is what
actually governs after a regeneration; change both, and check the generator
still reproduces the yaml byte-for-byte.

**Two per-session limits, and they are not the same limit.** `max_accounts` is
how many handles a session is given; `max_loads_per_hour` is its own rolling-hour
page budget. The number that decides whether a login looks human is
`max_accounts × 24 / cadence_h` — **loads per day** — so a bigger shard at a
slower cadence is safer than a small shard at a fast one.

**The policy (2026-09-09): 40 accounts per session, and total capacity never
below the roster.** 40 at cadence 2.0h is 480 loads/day, under the 576/day one
session carried before the pool. Growth is absorbed by adding sessions —
`ceil(roster / 40)` — never by raising a cap and never by letting the roster
exceed capacity, because accounts past capacity are simply **not visited**.

For "never miss a visit" to survive a *quarantine*, capacity has to clear the
roster with one session removed: `(sessions - 1) × 40 ≥ roster`. Two sessions
cover 40 accounts only while both are healthy.

**Sharding is capacity-aware and monotone.** Raising a session's `max_accounts`
only ever moves MORE handles onto it and never reshuffles what it already has,
which is what makes ramping a fresh login 8 → 16 → 30 a non-event. A brand-new
account handed a full shard on day one is the classic way to get challenged.

**Log in through the proxy the session will live on.** Creating it on a laptop
and moving the `storage_state` to the server means the account's first sight of
the world is one IP and every later sight is another — the pattern the pinning
rule exists to prevent. `alpha session check --storage-state <f>` honours
`ALPHA_PROXY` for the same reason.

### What flipping USE_POOL=1 used to break, and no longer does

Each was silent — capture kept working and everything looked green:

- **The note pass stopped firing.** Shard workers write `last_run.<shard>.json`;
  `run_capture.sh` reads `last_run.json` to decide whether to touch
  `state/notes-trigger`. `cycle.py` now merges the shard summaries into
  `last_run.json`, guarded on `run_id` so a quarantined shard's stale file is
  not re-counted.
- **Telegram reported a stale single-session run**, for the same reason. The
  budget bar also hardcoded `/90`, which is wrong once a session has its own
  smaller ceiling; it now reads the budget off the run and reports the
  **busiest** session rather than a meaningless pooled total.
- **Sessions throttled each other.** One governor bucket per vault meant three
  sessions on three residential IPs competed for 90 loads/hour between them.
  The bucket is keyed per session now; an existing flat `governor.json` migrates
  into the `_default` scope on read rather than resetting.
- **Workers ran headful.** The pool branch never passed `--headless`, so on a
  server every shard would have failed.
- **A cycle could outlive its own timer.** It now runs under
  `POOL_MAX_MINUTES` (8), not `MAX_MINUTES` (30) — a oneshot still active when
  its timer fires blocks its own next scheduling, the same failure as
  `JITTER_MAX` near the interval.

### Quarantine heals itself; it is not a life sentence

A challenge is often an **interstitial on a request, not an invalidated
session**. Measured 2026-09-09: X challenged s01, and its stored cookies still
authenticated forty minutes later. A permanent quarantine there costs a third of
the roster until a human happens to look.

So a quarantined session is **probed** on a finite ladder — minutes since it was
quarantined — and the probe is `session check`, ONE page load through that
session's own proxy, never a crawl:

```
30m · 2h · 6h · 24h · then stop and wait for a human
```

A pass clears the quarantine and resets the ladder; a failure moves one rung
down, so a genuinely dead session is tried less and less rather than forever at
the same interval. The ladder is steep and finite for the reason the governor's
is: re-presenting a flagged cookie is how a challenge becomes a ban. `cycle.py`
runs the probes before it decides who is usable, and the Telegram card reports
`🟡 session recovered` when one comes back.

### Health, and why there is no pool preflight

`run_capture.sh`'s single-session check would only ever describe whichever
member `$ALPHA_X_STORAGE_STATE` points at, so it is skipped in pool mode. Health
is per shard: a failing session is stamped in `vault/state/sessions.json` and
**quarantines itself after 3 strikes** (immediately on a challenge) while the
rest of the roster keeps being captured. A cycle reports failure only when
**every** shard failed — that is what still raises the red alert.

```bash
… bin/alpha sessions list       # who is usable, and from which IP
… bin/alpha cycle --dry-run --due-only   # who gets what, without a browser
… bin/alpha governor status     # every scope's own rolling hour and ceiling
```

### Adding another session

`skills/alpha-session/SKILL.md` is the whole procedure — provisioning the
Lightsail box and its **static** IP, the firewall order that avoids locking
yourself out, the tunnel unit, the headed browser login a human has to run
(the permission classifier blocks automated credential login, and X challenges
scripted ones anyway), installing the export, and the five checks that prove it
before `USE_POOL` is touched. It is operator-only and deliberately **not** in
the installable plugin: it needs AWS credentials, the host's ssh key and a GUI,
none of which a reviewer has.

## Notifications

Telegram, `lib/notify.py`. `ALPHA_TG_CHAT` takes a comma-separated list where a
forum topic is `chat_id:thread_id` (split on the **last** colon — supergroup ids
are negative). Currently one target: a group topic, no DM.

**Routine traffic is delivered silently** (`disable_notification`) — it still
arrives and still marks unread. Muting is decided by the **message, not the
function**: `run_report` carries both the green "+3 posts" and the red "capture
failed", so muting the function would have silenced the alerts.

| message | pings? |
|---|---|
| 🟢 +N posts · ⚪️ no new posts · daily digest | no |
| 🔴 failed · 🟡 recovered · rate-limited · `.capture.disabled` | **yes** |
| 🔴 watchdog "crawl is silent" | **yes**, never mutable |

```bash
… bin/alpha notify test       # connectivity
… bin/alpha notify run        # re-send the last run's card
… bin/alpha notify digest
… bin/alpha notify watchdog
```

The **watchdog checks the clock, not exit codes** — because the failures that
matter most are the ones where nothing runs at all and silence looks like
"nothing to say".

### systemd EnvironmentFile does not strip trailing `#` comments

```
ACTIVE_HOURS=          # this becomes part of the VALUE
```

That set `ACTIVE_HOURS` to the whole comment. Put notes on their own lines.
Verify what the service actually sees:

```bash
sudo systemd-run --quiet --wait --pipe --uid=ubuntu \
  --property=EnvironmentFile=/etc/alpha/alpha.env /usr/bin/env | grep ^ALPHA
```

`ACTIVE_HOURS` is empty = 24/7 (the documented 576 loads/day design). It is
read as **UTC** and may wrap midnight (`22-6` works). It was `6-23` UTC, which
blanked 23:00–06:00Z — US evening, when this roster posts most.

---

## Datasette and the views

Read-only by design. `bin/alpha index build` rebuilds from the JSONL;
`--rebuild` is safe — `review`, `opportunities` and `stories` are **not
derived** and survive it.

| view | for |
|---|---|
| `v_post_notes` | **coverage** — every captured post with its note, or NULL |
| `v_note_backlog` | captured but not yet noted; what the note pass drains |
| `v_notes` | one flat row per note, labels re-packed. Filter here |
| `v_entity_freq` · `v_entity_cooccurrence` | what the vault is about; `distinct_sources` separates a cluster from an echo |
| `v_flow_by_token` | money by token, `stated=1` only |
| `v_source_quality` · `v_quality_flags` | per-handle hit rate; the classifier's own error rate |
| `v_note_edges` · `v_graph_edges` · `v_graph_nodes` · `v_mentions` | the graph |
| `v_accounts` · `v_search` | per-account coverage; FTS |
| `v_cofollows` · `v_follow_coverage` | the follow graph |

**Sixteen views, down from 31 on 2026-09-08.** Ten belonged to the retired
propose/approve flow (`v_triage`, `v_unreviewed`, `v_all_posts`, `v_promote`,
`v_reviewed`, `v_proposed`, `v_opportunities`, `v_stories`, `v_story_detail`,
`v_shared_subjects`); five more were a single `WHERE` on `v_notes`. The
`review`, `opportunities` and `stories` TABLES are kept — they hold real
decisions and are still preserved across a rebuild — so restoring the flow is
adding routes back, not recovering data.

### Status vocabulary — this is not obvious

`approve` does `SET status='open' WHERE status='proposed'`. So **`open` means
approved**, and `v_proposed` being empty usually means everything proposed has
already been approved, not that something is broken. Check
`select status, count(*) from stories group by status` before concluding.

### Handle format differs between tables

`accounts.handle` is `0xKarim`; `posts.handle` is `@0xKarim`. Any join needs
`'@' || lower(a.handle) = lower(p.handle)`. A missing `@` here is what made
`posts_captured` read 0 for every account.

### Ports, screenshots and the graph page

Datasette binds **127.0.0.1:8081**, the write API **127.0.0.1:8082**, and Caddy
fronts both with TLS + basic auth. Neither is reachable directly — that is
deliberate, the DB holds captured posts and the review decisions on them.

`alpha-ui.service` mounts the raw capture dir as static, so screenshots are at:

```
$DS/shots/<run_id>/screenshots/<handle>/<status_id>.png
```

That path is how the skill looks at a post. If a screenshot 404s, check the
post's `run_id` — the shot lives under the run that captured it, not the
current one.

`templates/pages/graph.html` is a custom Datasette page at `$DS/graph`
(cytoscape, reads `v_graph_edges.json`). Node colour and the click handler both
key off `type`; a source node is typed `author`. **They must agree** — the
builder once emitted `'account'` while the handler tested `'author'`, so every
node, crawled accounts included, fell through to the mentions view.

Caddy needs `Cache-Control "no-store"` on these or a fixed page looks unlanded.
Path routing order matters: the more specific prefixes must precede `/`.

### Screenshot retention

`bin/alpha prune` keeps any shot referenced by a post that became a proposal or
is still in the queue, gzips JSONL after 3 days, and deletes the rest after
`--keep-days` (14). It runs at the end of a capture and logs
`{"kept_referenced": N, "removed": N, "freed_mb": N}`.

### Querying it remotely

```bash
DS=https://44-219-48-165.sslip.io
curl -sS -u "alpha:<pw from /etc/alpha/alpha.env>" \
  "$DS/index/v_unreviewed.json?_shape=array&_size=50"
# arbitrary SQL, url-encoded
curl -sS -u "$AUTH" "$DS/index.json?sql=<encoded>&_shape=array"
```

---

## The skill and the approval gate

`skills/alpha-opportunities/` is the analyst pass: read queue → screenshot →
falsify against chain data → counter-sweep → review decisions → **propose** →
hand the admin a summary and stop.

Three tokens, enforced **server-side** in `lib/api.py` by the `NEEDS` table, not
by convention:

| token | can |
|---|---|
| `ALPHA_API_TOKEN` | propose only — creates rows in `status='proposed'` |
| `ALPHA_ROSTER_TOKEN` | `GET`/`POST /roster` — add or remove a crawled account |
| `ALPHA_ADMIN_TOKEN` | `/approve`, `/reject`, and anything the other two can do |

All in `/etc/alpha/alpha.env`. **Never hand a reviewer the admin token** — the
propose/approve split is the only thing making the gate real. The roster token
exists for the same reason: naming a source and judging one are different
powers, so a colleague who should be able to add an account does not thereby get
approve/reject, and a propose token deliberately **cannot** reach `/roster` —
that is the credential most likely to be passed around.

If `ALPHA_ROSTER_TOKEN` is unset, `/roster` simply answers 401 to everyone but
the admin token. Leaving it unset is a valid choice; it just means roster edits
need admin or the ssh key.

`GET /api/health` returns
`{"ok":true,"auth":{"propose":true,"roster":true,"admin":true}}`. Those booleans
exist so a 401 is unambiguous: `propose:true` means the server is armed and the
caller's credential is the problem.

Routes: `/story` · `/opportunity` · `/review` · `/approve` · `/reject` ·
`/roster` · `/health`. All accept an array to batch.

---

## Packaging and installing the skill

`.claude-plugin/marketplace.json` + `plugins/alpha-radar/` make this installable
by a reviewer with no checkout:

```
/plugin marketplace add elitraOS/alpha-radar
/plugin install alpha-radar@alpha-radar
```

**This installs from GitHub, not from the server.** A server-only fix means
reviewers still get the old skill — always push the split repo. To verify a
clean install, clear the cache first: `rm -rf ~/.claude/plugins/cache/alpha-radar`,
then re-add and grep the installed SKILL.md for whatever you changed.

Ships three skills: `post-notes` (the note pass), `datasette`
(reading the protected index over HTTP), and `alpha-roster` (adding or removing
a crawled account with a token and no shell).

`plugins/alpha-radar/skills/*/SKILL.md` are **copies** of `skills/*/SKILL.md`,
not symlinks — edit the source and copy it over, or the installed skill is the
stale one.

### A reviewer needs three things

Datasette URL + basic auth, the API base, and the **propose** token. Nothing
else. If you are writing that message, do not paste the admin token into it.

### Credential hygiene: tried, reverted, do not redo unasked

`export TOKEN=…` plus `curl -H "Authorization: Bearer $TOKEN"` leaks the token
into shell history and into `curl`'s **argv**, where any `ps` on the box can
read it for the life of the request. `curl -u user:pass` leaks the Datasette
password identically. Both are fixable with a `0600` file plus `-K -` on stdin
(measured: token present in argv with `-H`, absent with `-K -`).

That change was made and then **reverted at the operator's request**, and the
tokens were rotated back. The skill deliberately still documents
`export TOKEN=…`. Leave it unless asked — it is a known, accepted trade.

### Rotating tokens without leaking them

Send values over **stdin**, never argv, and remember systemd reads
`EnvironmentFile` as root so `640 root:ubuntu` is fine for the service:

```bash
printf '%s\n%s\n' "$NEW_PROPOSE" "$NEW_ADMIN" | ssh … '
  read -r P; read -r A
  sudo cp /etc/alpha/alpha.env /etc/alpha/alpha.env.bak.$(date +%Y%m%d%H%M%S)
  { sudo grep -v -e "^ALPHA_API_TOKEN=" -e "^ALPHA_ADMIN_TOKEN=" /etc/alpha/alpha.env
    printf "ALPHA_API_TOKEN=%s\nALPHA_ADMIN_TOKEN=%s\n" "$P" "$A"
  } | sudo tee /etc/alpha/alpha.env.new >/dev/null
  sudo chmod 640 /etc/alpha/alpha.env.new && sudo chown root:ubuntu /etc/alpha/alpha.env.new
  sudo mv /etc/alpha/alpha.env.new /etc/alpha/alpha.env
  sudo systemctl restart alpha-api'
```

Backups accumulate as `/etc/alpha/alpha.env.bak.*` — a restore is `cp` + restart,
but **check which backup you want**: an older one will also revert unrelated
keys such as `ALPHA_TG_CHAT`.

## The follow graph

A separate, slower loop from capture. A mention is incidental — people mention
scammers, critics and jokes. A **follow is a standing endorsement**, and
co-following is stronger still.

```
alpha-follows.timer  → 03:40 UTC daily → scripts/run_follows.sh
  → 8 stalest roster accounts → vault/graph/follows.jsonl
  → index build → follows table → v_cofollows / v_follow_coverage
```

8/day covers a 40-account roster in **5 days**; follows change slowly so that
refresh rate is plenty. Rotation state is `vault/graph/follows_state.json`,
stamped **per seed** (a crash costs one account, not the sweep) and stamped even
when a seed yields nothing — the same lesson as `hwm.commit`.

| view | for |
|---|---|
| `v_cofollows` | accounts followed by **2+** of the roster, roster members excluded. This is the signal; a single follow is personal taste |
| `v_follow_coverage` | per-roster-account follow counts and crawl time, never-crawled first — so a partly-swept roster is visible instead of looking like accounts that follow nobody |

**Follow edges are deliberately NOT in `v_graph_edges`.** A full sweep is
~2,600 edges against a few dozen post-derived ones; adding them would swamp the
graph page. Query `v_cofollows` instead — the overlap is the interesting part.

### Why it is not in the digest or in capture

Asked and decided: a following list needs ~6-8 scrolls, so 40 accounts is
20-40 minutes of wall clock — far past the capture timer's 10-minute window.
Follow pages also rate-limit harder than timelines, and this is the most
challenge-prone activity after login. The digest is a notifier and should stay
fast.

`run_follows.sh` yields to capture: it refuses if the capture lock is held or
`.capture.disabled` exists, and it **will not start without a confirmed
session** — a logged-out crawl writes zeros and is indistinguishable from a
roster of private accounts.

### The trap this had

`follow_graph.py` only accepted `--profile-dir`, a Playwright browser profile.
The server has no authenticated profile — it authenticates from an exported
`storage_state` — and the `.profile` that exists there is leftover from failed
re-logins, holding guest cookies only. So a scheduled crawl would have written
zero follows while exiting 0. It now takes `--storage-state` (defaulting to
`$ALPHA_X_STORAGE_STATE`), and on a missing `UserCell` it distinguishes
"logged out" from "protected/rate-limited" and **exits 2 rather than reporting
zeros as a result**.

While fixing that: `timeline_capture.py`'s `--storage-state` help claimed it
defaulted to `$ALPHA_X_STORAGE_STATE` but `default=None` ignored the env var.
`run_capture.sh` compensated explicitly; nothing else had to. Both tools now
actually read it.

Measured: `@0xKarim` 70, `@0xngmi` 68, `@amitisinvesting` 70, `@blknoiz06` 50 —
so budget roughly 65 edges per account. X caps a third party's view at ~107 and
the crawler prints `[X shows only N of ~M]` when it is being truncated.

**Still open (was "step 3"):** nothing yet diffs two sweeps, so the highest-value
signal — *"3 of your yield accounts started following @X this week"* — is not
built. It needs two snapshots to exist first, and `follows.jsonl` is append-only
with `captured_at`, so the history is being recorded for it. Feeding approved
co-follow deltas into `relations` is what would finally put a *conclusion* in
the graph.

## The digest

`bin/alpha notify digest` at 09:00 UTC. It reports the **last 24h**, not the
raw log tail — it once counted a 500-line tail and reported a debugging session
as "12 failed" in production. It also prints roster coverage (`9/20 visited`),
which is what would have exposed the starvation bug much earlier.

### The note pass (LLM) — event-driven, no timer

```
capture lands posts → index build → writes vault/state/notes-trigger
                                          │
                     alpha-notes.path watches it (systemd, not polling)
                                          ↓
                     alpha-notes.service → scripts/run_notes.sh
                       prep (deterministic) → notes analyze (LLM)
                       → alpha note (validates) → notes index
```

**There is no timer.** A timer either polls when there is nothing to do or lags
a post by up to its interval. Capture already knows the exact moment posts
arrive, so it writes one file and systemd starts the pass.

**Capture still runs no model.** The only thing `run_capture.sh` does about
notes is `printf` a filename — it never waits on an API call. That matters
beyond the invariant: an HTTP call inside the 10-minute window can outlast it,
and a oneshot still running when its timer fires blocks its own timer, the same
failure as `JITTER_MAX` near the interval.

The trigger is written **only when the run captured something** (`posts > 0` in
`state/last_run.json`) — a trigger on an empty run spends a wake-up to discover
there is nothing to do.

**Missed events self-heal without a timer.** Every pass runs
`prep --new-only --window "$NOTES_WINDOW"` (default 6h), so it sweeps the whole
window and drops what is already noted. If the service was masked, the box
rebooted, or a pass was still running when the next capture landed, the next
post to arrive picks the backlog up. `NOTES_LIMIT` caps each pass, so a large
backlog drains over successive captures instead of in one expensive burst.

| env | meaning |
|---|---|
| `ALPHA_LLM_PROVIDER` | `openai` (default) · `anthropic` · `fixture` |
| `ALPHA_LLM_MODEL` | **required, no default** — provider line-ups change and a hardcoded name silently becomes wrong |
| `ALPHA_LLM_API_KEY` | or `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`, or `ALPHA_LLM_KEY_FILE` (a `0600` file). **Never argv** |
| `ALPHA_LLM_BASE_URL` | any OpenAI-compatible endpoint |
| `NOTES_WINDOW` · `NOTES_LIMIT` | how far back, and the **cost cap per pass** (default 90 min / 12) |

Gates, in order: `.capture.disabled` → lock → model set → key set. `--new-only`
makes it idempotent (skips anything in `posts.jsonl`). Measured: three
consecutive passes at `NOTES_LIMIT=5` drained a 13-post backlog 5 → 5 → 3, then
reported "nothing new".

```bash
sudo systemctl enable --now alpha-notes.path     # NOT .service, NOT a timer
systemctl status alpha-notes.path
sudo systemctl start alpha-notes.service         # force one pass by hand
```

Enabling `alpha-notes.service` directly would run it once at boot and never
again — the `.path` unit is the thing to enable.

The lock is `mkdir`-based, not `flock`: `flock` is absent on macOS, where
`if ! flock -n 9` succeeded and the run logged "already running" — a gate that
lies about why it skipped. And the runner counts notes before and after rather
than `find -newermt` (GNU-only), which reported `notes_written=0` while five
notes had just landed.

### Scoring and ranking were removed (2026-09-08)

`lib/score.py` and `lib/rank.py` are **deleted**. `posts.score` and `posts.rank`
are gone from `index.db`, from every view, from the digest and from the notes.
`lib/classify.py` stays — it labels (`evidence`, `categories`, `usd_magnitude`)
and does not order.

The number was wrong often enough to be misleading and readers treated it as a
verdict: top rank in one 24h window was a **425-view promo**, and a first-party
PR statement reached **93.55** — above two independently verified multi-million
perp positions — because a hex address in its text scored `evidence=onchain`.
Ordering is now recency, everywhere.

Two things this changes operationally:

- **`alpha triage` no longer takes `MIN_RANK`.** It is
  `capture → classify → shortlist`, newest first, and narrows with
  `--handle` / `--category` / `--evidence` instead.
- **`--min-score` is gone** from `timeline_capture.py` and `search_capture.py`.
  Capture never judged; now it cannot.

**Deploying this needs no flag but does rebuild the index.** `upsert_post`
writes `INSERT INTO posts VALUES (…)` positionally, so a `posts` table left from
the old 31-column schema has the wrong arity and every insert raises. The ingest
loop used to swallow that: a build against a stale database reported
`posts: 0, rows_read: 0` and **exited 0**. `index build` now compares the live
column set against `POSTS_COLUMNS` and rebuilds itself when they differ —
carrying `review`, `opportunities` and `stories` across — and counts failed rows
into `rows_failed` instead of discarding them.

## Hard-won gotchas

Each of these cost real debugging time.

- **A green status can hide a dead system.** Seen three times: blank
  screenshots reporting "16/16"; a timer at `Trigger: n/a`; and 131 consecutive
  runs at `rc=0` capturing nothing. **Verify the output, never the exit code.**
- **`hwm.commit` is the only writer of `last_ok`.** It was gated on the account
  having produced posts, so a successful-but-empty visit never recorded itself,
  `--due-only` scored it `1e9` ("never captured") forever, and 7 quiet handles
  took all 4 slots on every run for 34 hours. A visit that found nothing is
  still a visit.
- **Extract every scroll round, not once at the end.** X virtualises the
  timeline. Scroll-then-extract returned 3-8 posts/page; extract-per-round
  returned 38.
- **Snowflake ids exceed `Number.MAX_SAFE_INTEGER`.** They must cross into JS
  as **strings** or the window and dedupe boundaries corrupt silently.
- **A quote-tweet embeds the quoted post's link**, so `:has(a[href*="/status/ID"])`
  matched two articles and the quoted post got the quoter's screenshot.
  Identify a post by the link wrapping its own `<time>`.
- **On a permalink page the focal post's timestamp is not a link** — fall back
  to `articles[0]` when `location.pathname` contains the id.
- **Screenshots: use Playwright `locator.screenshot()`.** CDP clips are in
  DOCUMENT coordinates while `getBoundingClientRect()` is viewport-relative —
  mixing them produced blank 2-7KB PNGs.
- **`lib/extract.js` is the ONE extractor.** Two copies drift; a stale duplicate
  in `capture_playwright.py` was carrying its own old logic.
- **Scope follow-graph reads to `primaryColumn`.** X's "Who to follow" sidebar
  reuses the same `UserCell` markup, so suggestions got ranked as real follows.
- **Search is a strict subset of the timeline** — 38 posts/11-of-11 gold vs
  17/5. Search belongs in the counter-sweep, not in capture.
- **Never quote an APY without its TVL floor.** 14.95% organic is ordinary at
  ≥$10m and does not exist at ≥$200m, where the ceiling is 7.04%. Split
  `apyBase` from `apyReward`.
- **A keyword query without a crypto anchor is ~90% noise.** "under
  investigation" matched a college-football probe. Hence a whitelist.
- **X caps a third party's view of a following list at ~107 accounts**, so
  co-follow overlap is suppressed by truncation rather than genuinely absent.
  Record observed-vs-stated following counts so truncation is visible.
- **`lib/vault.py` iterated strings character by character.**
  `parts.extend(f"- {v}" for v in d["verification"])` on a *string* yields one
  bullet per character. Coerce `str -> [str]` for any field that may be either.
- **`defaults.window_hours` in `config/accounts.yaml` is READ BY NOTHING.**
  `timeline_capture.py` only ever uses the `--window-hours` CLI arg, which
  `run_capture.sh` fills from `WINDOW_HOURS` in `/etc/alpha/alpha.env`; the
  argparse default (10) applies only to a hand-run command. The file that
  documents the window does not set it, so editing the yaml alone is a silent
  no-op. The key is kept, and labelled, so the roster and its window cannot be
  read apart — change both.
- **Removing a field means grepping for `d['field']`, not just the schema.**
  Dropping note-level `confidence` from the contract, the prompt and the
  validator left FOUR unguarded `d['confidence']` reads in `lib/vault.py` — the
  frontmatter renderer, the index row, the note_meta payload, and a relation
  fallback. The first one raised `KeyError` at write time, so the model call was
  paid for, the note was analysed, and then **nothing was written**: two posts
  sat as `pending` while capture stayed green. The Telegram alert added the same
  morning is what surfaced it. `.get()` is not automatically the fix either —
  the renderer must OMIT the key rather than write `confidence: null`, and the
  relation fallback had to be deleted outright rather than defaulted, or an edge
  silently inherits a certainty the note no longer states.
- **A schema check that hardcodes a COUNT goes stale with the schema.**
  `schema_is_stale` compared `len(live_columns)` against `POSTS_COLUMNS = 29`,
  written before the note columns were merged into `posts` on 2026-09-08 and
  never updated. From that day every `index build` saw 38 != 29, declared drift
  and rebuilt the whole index — 149 times in the log, correct but wasteful, and
  the message was permanent so a REAL drift would have read as the usual noise.
  It now derives the expected set from `SCHEMA` itself and compares sets, so it
  cannot go stale again; the DDL is the one definition.
- **Dropping a view silently guts whatever queries it.** The 2026-09-08 view
  cleanup removed `v_unreviewed`, `v_proposed` and `v_opportunities`, which
  `lib/notify.py` queried inside a `try: … except sqlite3.Error: pass`. Because
  `v_unreviewed` was the FIRST statement in the block, every Telegram capture
  card lost its counts AND its post previews for a day, with no error anywhere.
  Notify now reads the `posts`/`review`/`stories`/`opportunities` TABLES, which
  hold real decisions and cannot be refactored away. **A bare `except` around a
  block of queries turns a schema change into silence** — grep for the view
  before you drop it.
- **Caddy sends no cache headers by default** — add `Cache-Control "no-store"`
  or your fixes look unlanded.
- **Check GitHub is not behind the server.** The plugin installs from GitHub, so
  a server-only fix means reviewers get the old skill.

---

## State of things, and what is NOT done

Accurate as of 2026-09-07. Correct this section rather than letting it rot.

**Working:** capture on a 10-min timer over 40 accounts, deterministic
classification, element-bounded screenshots, SQLite index + Datasette behind
auth, the graph page, Telegram monitoring (routine silent, failures loud), the
write API with a server-enforced propose/approve split, and the analyst skill
installable as a plugin.

**Known limits and open work:**

- **Autonomous re-login does not work from this IP** — X rate-limits the login
  endpoint. Recovery is manual (see Session). A **pinned residential proxy** is
  the single change that would most improve reliability here; discussed, never
  implemented. It must be pinned to the session — an account seen from two
  countries in an hour reads as a stolen credential.
- **"Directly consumed by the Elitra product" is not true yet.**
  `v_opportunities` sits behind basic auth with no service auth, and nothing in
  `elitra-v3` reads it. That is a real integration, not a wiring detail.
- **Phases 2 and 3 are delivered by the skill** — do not repeat the earlier
  mistake of reading "not started" off the original plan file. Phase 2 was
  defined as "skill + tool driven, judgment fields, digest" and Phase 3 as
  "agent hypotheses on flows/stories/graph, admin verifies, then storage".
  Both describe `alpha-opportunities` plus the approval gate. Evidence: 27
  review decisions with reasons, 3 agent-authored stories approved, a live
  graph, a 09:00 UTC digest. The *shape* differs from the plan — judgment lives
  in `review`/`opportunities`/`stories` rather than as per-post fields, and
  vault notes were dropped by decision — but the function is there.

  Two real gaps remain, both narrower than a missing phase:

  - ~~**`/opportunity` has never created a row.**~~ **Closed 2026-09-09:** the
    table holds 4 rows, all `status='open'`, all with real verdicts
    (`inflated/high`, `inflated/medium`). The write path is proven against a
    real payload.
  - **@spotonchain fails with `SELECTOR_DRIFT`** (fail_streak 3, in 6 of 284
    runs — the only account affected, so it is that profile's markup, not a
    global DOM change). Everything else in the roster captures cleanly.
  - **The zero-post backfill was started and abandoned.** 26 accounts had never
    yielded a post, because a visit only looks back `window_hours` (3) and 20 of
    them were added the same day. A one-off `--window-hours 24 --budget 220`
    pass is the fix (hwm makes it safe to repeat), but the first attempt was
    launched 13 seconds after an 18-minute 40-account follow sweep and returned
    3 posts across 13 accounts, so it was stopped.
    **Do not chain the two heaviest jobs back to back** — leave an hour.
    Note the obvious explanation did NOT hold up: two timer-driven captures ran
    immediately after the same sweep and returned normal yields, so the session
    was not throttled. Whether high-volume accounts like @lookonchain and
    @WatcherGuru genuinely return ~1 post per 24h in our view is still
    unresolved, and needs one clean single-account test on a quiet session.
  - **No co-follow delta yet.** The follow graph is being collected daily but
    nothing compares two sweeps, so the earliest social signal is unbuilt. See
    the follow-graph section.
  - **`relations` is empty and has no API route.** `add_relation` exists as a
    local CLI only, so a remote reviewer cannot assert one. `v_graph_edges` is
    built entirely from `posts JOIN entities` plus quotes — objective Phase-1
    data. So the graph shows what accounts *talk about*, never what the analyst
    *concluded*. Closing the "agent asserts a relationship, admin verifies,
    then it is stored" loop means adding a `/relation` route behind the propose
    token and sourcing `v_graph_edges` from approved relations too.
- **`tier` is inert** — all 40 accounts are tier 1. It only matters if the
  follow-crawl starts adding discovered accounts.
- **Roster headroom**: ~40 is the comfortable ceiling at `window_hours: 3`.
  Going further means raising the window first.
- Automated collection is against X's ToS. Pacing, jitter and session caps keep
  this in personal-research territory; use a secondary account.

## Where to change what

| want to change | edit |
|---|---|
| the roster | `CURATED` in `lib/select_accounts.py`, then regenerate the yaml |
| cadence / window / caps | `config/accounts.yaml` `defaults:` |
| capture behaviour | `lib/timeline_capture.py` (orchestrator) · `lib/timeline_playwright.py` (driver) |
| DOM extraction | `lib/extract.js` — the only copy |
| classification (labels) | `lib/classify.py` — the only judgement stage in capture |
| the shortlist | `lib/shortlist.py` |
| LLM provider wiring | `lib/llm.py` — add a provider here, ~25 lines |
| the note prompt | `lib/note_analyze.py` (`SYSTEM`); vocabulary comes from `lib/vocab.py` |
| post notes / entity layer | `lib/{vocab,vault,note_prep,notes_index,contract}.py` |
| schema / views / approval gate | `lib/index_db.py` |
| write API | `lib/api.py` |
| telegram | `lib/notify.py` |
| scheduling / recovery / gates | `scripts/run_capture.sh` |
| analyst judgement | `SYSTEM` in `lib/note_analyze.py` — **this is what the server sends**; read it rendered at `references/contract/prompt.md` |
| the note vocabulary | `lib/vocab.py`, one source for the prompt AND the validator |
| a by-hand note pass | `skills/post-notes/SKILL.md` — the server never reads this |
| units | `deploy/*.service`, `deploy/*.timer` |
| the session pool | `config/sessions.yaml` (gitignored; `.example` documents it) |
| adding a whole new session | `skills/alpha-session/SKILL.md` — infra, login, verification |
| sharding / per-session limits | `lib/sessions.py` |
| the pooled cycle | `lib/cycle.py` |

`bin/alpha` is the only entry point; everything else is a library.

## Deploying a change

```bash
scp -i ~/.ssh/alpha-lightsail.pem lib/<file>.py ubuntu@44.219.48.165:/opt/alpha-discovery/lib/
# services need a restart; the oneshot timers pick up changes on their next run
ssh … 'sudo systemctl restart alpha-api'
```

Then push to **both** remotes — `elitraOS/elitra-v3` (this tree, under
`alpha-discovery/`) and the filtered split at `elitraOS/alpha-radar`, which is
what `/plugin install` reads. Audit for secrets before pushing the split.
