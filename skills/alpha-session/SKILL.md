---
name: alpha-session
description: "Add another X login to the alpha-radar capture pool, with its own egress IP on a Lightsail box, then prove it works. Provisions the instance and static IP, builds the SSH tunnel, hands the human a headed browser to log in, installs the exported session, registers it in the pool and verifies capture end to end. Use when asked to add a session, add another X account to the crawler, scale the crawl across more logins, spread capture over more IPs, set up a proxy for a session, or reduce per-account load."
---

# Adding a session to the capture pool

A **session** is one X account plus one permanent egress IP. That is all it is —
adding one does not add a database, a Datasette, or a dataset. Every worker runs
on the capture host and appends to the same `vault/raw/*.jsonl`; `hwm.json`
dedupes across them, so a post is captured once no matter which session saw it.

Say that out loud to the user early. It is the question this task always
provokes, and the wrong mental model leads people to ask for a second stack.

## Why the user wants this

Load is `accounts_per_run × runs_per_hour`, so **more accounts on the roster
never reduce per-login load**. Only more sessions do. At the default 4-per-run
every 10 minutes, one login does **576 page loads/day**, already past the
~340/day that `lib/sessions.py` treats as the shape of a person. Splitting the
roster halves it.

The second benefit is blast radius: a challenged session costs its shard, not
the crawl.

## What this does NOT give you

**AWS has only datacenter IPs.** Lightsail and EC2 ranges are published, and the
reverse DNS is literally `ec2-….compute.amazonaws.com`. This removes the
*correlation* between two accounts sharing one address; it does not disguise
datacenter origin. If the user asks for a residential IP, say plainly that AWS
cannot provide one and that it needs a commercial provider with a **sticky**
(non-rotating) endpoint.

Known-good on this deployment: capture from a datacenter IP has run for weeks
without a challenge, while **login** from one is rate-limited
(*"We've temporarily limited your login"*). So the login happens on the human's
own machine and only capture goes through the proxy.

---

## 0. Preflight — check before you build anything

Half of this is unrecoverable-ish (billable infra, a locked-out firewall), so
check first.

```bash
# AWS reachable, and with which identity?
aws sts get-caller-identity --profile elitra --region us-east-1
```

Three distinct failures, three different answers:

| what you see | it means | do |
|---|---|---|
| `command not found: aws` | no CLI | install it; stop |
| `The config profile (elitra) could not be found` | no profile | ask the user which profile owns the Lightsail account |
| `CreateOAuth2Token … grant is invalid, expired, revoked` | **token expired** | the profile uses browser login. Ask the user to run `! aws login --profile elitra`. Do not try to refresh it yourself |
| an ARN | good | continue |

**The token can expire mid-sequence.** It happened during the s02 build, between
creating the instance and attaching its static IP, leaving a running box with a
dynamic IP and an open firewall. Re-run `get-caller-identity` before each
destructive or billable step, and if you are resuming, *check what already
exists* before creating anything.

Also confirm:

```bash
ls -l ~/.ssh/alpha-lightsail.pem              # key to the capture host
./bin/alpha session                            # existing session still alive
git check-ignore -v secrets/ config/sessions.yaml   # both MUST be ignored
```

And that this machine can run a browser — the login is headed and a human does
it here:

```bash
./.venv/bin/python -c "from playwright.sync_api import sync_playwright
with sync_playwright() as p: b=p.chromium.launch(headless=True); print(b.version); b.close()"
```

If there is no `.venv`, make one — PEP 668 blocks pip into the system python:

```bash
python3 -m venv .venv && ./.venv/bin/pip install -q playwright pyyaml
./.venv/bin/python -m playwright install chromium
```

## 1. Decide three things, with the user

**The name.** `alpha-egress-<session>`. **The instance name must differ from the
key-pair name** — Lightsail shares one namespace across them and answers
`Some names are already in use` if they collide, which reads like the instance
already exists when it does not.

**The region.** Match the geography of the IP the account will be *logged in*
from, not the capture host's region. The account is born on the human's
residential IP and then lives on the proxy forever; Nepal→Mumbai is a small
jump, Nepal→Virginia is not. `date +%z` on the human's machine is a decent
proxy for where they are. Putting each session in a different region also makes
two logins look like two unrelated users rather than two accounts in one rack.

**The ramp.** How many roster handles this session starts with. **A brand-new
X account gets 8**, not a full shard — a fresh login doing hundreds of profile
loads a day is the classic way to get challenged. An aged, normally-used account
can start at its full share.

## 2. Provision — order matters

Bundle IDs are **per region**: `nano_3_0` in us-east-1, `nano_3_1` in
ap-south-1. Query, never hardcode.

```bash
REGION=ap-south-1; NAME=alpha-egress-s03; KEYNAME=alpha-proxy-s03
CAPTURE_HOST=44.219.48.165

aws lightsail get-bundles --profile elitra --region $REGION \
  --query 'bundles[?isActive==`true`].{id:bundleId,usd:price,ram:ramSizeInGb}' --output table
```

`nano` (USD 5/mo) is ample — a SOCKS hop for 30 accounts is ~11GB/month.
(Written without a dollar sign on purpose: the skill loader expands `$N`
positionals in this file, so `$5` renders as garbage at invocation time.)

```bash
umask 077
aws lightsail create-key-pair --key-pair-name $KEYNAME \
  --profile elitra --region $REGION \
  --query 'privateKeyBase64' --output text > ~/.ssh/$KEYNAME.pem
chmod 400 ~/.ssh/$KEYNAME.pem
```

Redirect the key straight to a file. Do not print it.

```bash
aws lightsail create-instances --profile elitra --region $REGION \
  --instance-names $NAME --availability-zone ${REGION}a \
  --blueprint-id ubuntu_22_04 --bundle-id nano_3_1 \
  --key-pair-name $KEYNAME \
  --tags key=project,value=alpha-radar key=role,value=egress-proxy

# wait for running
until aws lightsail get-instance --instance-name $NAME --profile elitra --region $REGION \
        --query 'instance.state.name' --output text | grep -q running; do sleep 10; done
```

**Attach a static IP. This is not optional.** A Lightsail dynamic IP changes on
stop/start, and a session whose IP silently moves country is exactly the "stolen
credential" signal the pool exists to avoid.

```bash
aws lightsail allocate-static-ip --static-ip-name ${NAME}-ip --profile elitra --region $REGION
aws lightsail attach-static-ip --static-ip-name ${NAME}-ip --instance-name $NAME \
  --profile elitra --region $REGION
PROXY_IP=$(aws lightsail get-static-ip --static-ip-name ${NAME}-ip --profile elitra \
  --region $REGION --query 'staticIp.ipAddress' --output text); echo "$PROXY_IP"
```

The IP **changes** when the static one attaches. Use the new value from here on.

### Push the key to the capture host BEFORE locking the firewall

Lock first and you lock yourself out of the setup.

```bash
scp -i ~/.ssh/alpha-lightsail.pem ~/.ssh/$KEYNAME.pem ubuntu@$CAPTURE_HOST:/home/ubuntu/.ssh/
ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@$CAPTURE_HOST \
  "chmod 600 ~/.ssh/$KEYNAME.pem && ssh -i ~/.ssh/$KEYNAME.pem -o StrictHostKeyChecking=accept-new \
   ubuntu@$PROXY_IP 'echo tunnel-endpoint-ok'"
```

Only once that prints `tunnel-endpoint-ok`:

```bash
aws lightsail put-instance-public-ports --profile elitra --region $REGION \
  --instance-name $NAME \
  --port-infos "fromPort=22,toPort=22,protocol=tcp,cidrs=$CAPTURE_HOST/32"
```

`put-instance-public-ports` **replaces the whole set** — the single rule above is
the whole firewall, which is what you want here. Verify it *both ways*: your own
machine should now time out, and the capture host should still get through. A
firewall you only checked from the allowed side is not checked.

## 3. The tunnel

Use an **SSH SOCKS tunnel, not a proxy daemon**. Nothing listens on a public
interface, so there is no open relay for scanners to find within the hour, and
Chromium supports `socks5://` natively so no capture code changes.

Copy `deploy/alpha-proxy-s02.service` as the template, change the session name,
key path and IP, then:

```bash
scp -i ~/.ssh/alpha-lightsail.pem deploy/alpha-proxy-<s>.service ubuntu@$CAPTURE_HOST:/tmp/
ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@$CAPTURE_HOST '
  sudo mv /tmp/alpha-proxy-<s>.service /etc/systemd/system/
  sudo systemctl daemon-reload && sudo systemctl enable --now alpha-proxy-<s>'
```

The unit carries `ExitOnForwardFailure=yes` for a reason: without it ssh stays up
when the local bind fails and systemd reports **active** over a dead tunnel.

### Verify the egress actually differs

`systemctl is-active` proves nothing. Check the output:

```bash
ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@$CAPTURE_HOST '
  echo "direct: $(curl -s --max-time 15 https://api.ipify.org)"
  echo "tunnel: $(curl -s --max-time 15 --socks5-hostname 127.0.0.1:1080 https://api.ipify.org)"'
```

Two different addresses, or stop and fix it.

## 4. The login — the human does this one

Automated credential login is **blocked by the permission classifier**, and it
would be the wrong tool anyway: X challenges scripted logins, and a human at a
headed browser can clear a CAPTCHA. Hand them the command:

```
! ./bin/alpha login --profile-dir /tmp/<s>-profile --timeout 600
```

Use a `--profile-dir` under `/tmp`, never the default — the default is the live
session's profile. Record `md5` of the existing `/etc/alpha/x-session.json`
first and re-check it afterwards to prove you did not disturb it.

Tell them: the form is **two steps** — username, Sign in, *then* password. Never
match `Continue` by substring; it also matches "Continue with phone", which
pushes the flow into signup.

Should the login go through the proxy? Usually no. The login is one event from
the human's residential IP; what matters is that the session is pinned to the
proxy for the whole of its life afterwards. Offer the alternative, do not insist.

### Verify the login, do not trust exit 0

```bash
strings /tmp/<s>-profile/Default/Cookies | grep -oE "auth_token|ct0|twid|guest_id" | sort | uniq -c
```

Only `guest_id`/`gt`/`__cf_bm` means it **failed** — that is a logged-out
browser, and the diagnostic screenshot is at `profile_dir.parent/login-state.png`
(so `/tmp/login-state.png`), usually containing X's own explanation.

## 5. Install the session

```bash
umask 077
./bin/alpha session export --profile-dir /tmp/<s>-profile -o /tmp/<s>-session.json
python3 -c "import json;d=json.load(open('/tmp/<s>-session.json'));\
print('auth_token', any(c['name']=='auth_token' for c in d['cookies']))"

scp -i ~/.ssh/alpha-lightsail.pem /tmp/<s>-session.json ubuntu@$CAPTURE_HOST:/tmp/
ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@$CAPTURE_HOST '
  sudo mv /tmp/<s>-session.json /etc/alpha/<s>-session.json
  sudo chown root:ubuntu /etc/alpha/<s>-session.json
  sudo chmod 640 /etc/alpha/<s>-session.json'
rm -f /tmp/<s>-session.json
```

`640 root:ubuntu` matches the other secrets; systemd reads `EnvironmentFile` as
root, so the service is unaffected.

## 6. Register it in the pool

`config/sessions.yaml` on the server — **gitignored, server-side only**, so this
edit does not reach the repo and a later deploy will not revert it.

```yaml
  - name: s03
    handle: "@the_handle"
    storage_state: /etc/alpha/s03-session.json
    max_accounts: 8            # FRESH account — ramp 8 -> 16 -> 30 over ~2 weeks
    max_loads_per_hour: 20     # raise together with max_accounts
    proxy: {server: "socks5://127.0.0.1:1080"}
    notes: "<region> via alpha-proxy-s03.service -> static <ip>"
```

Give each session its **own local port** if you add more than one tunnel — 1080,
1081, 1082. Two units on one port is the `ExitOnForwardFailure` case above.

Sharding is capacity-aware and **monotone**: raising `max_accounts` later only
ever moves *more* handles onto that session and never reshuffles the ones it
already has. That is what makes the ramp a non-event.

## 7. Prove it works, in this order

Each step fails differently; running them in order tells you where you are.

```bash
# a. the pool sees it
./bin/alpha sessions list          # -> "N/N usable", new row not "no-state"

# b. it authenticates FROM ITS OWN IP (not the host's)
#    ALPHA_PROXY as JSON through --setenv gets mangled by shell quoting;
#    write a small script on the box and run that instead.
export ALPHA_PROXY='{"server":"socks5://127.0.0.1:1080"}'
./bin/alpha session check --storage-state /etc/alpha/s03-session.json
#    -> "session OK — @the_handle"

# c. who would get what, without opening a browser
./bin/alpha cycle --dry-run --due-only

# d. a REAL capture on that shard, two accounts, through the tunnel
.venv/bin/python lib/timeline_capture.py --vault vault --driver playwright --headless \
  --storage-state /etc/alpha/s03-session.json \
  --shard s03 --governor-scope s03 --budget 20 --no-rotate \
  --only <handle> --only <handle> --window-hours 3 --max-minutes 4

# e. the budgets are genuinely separate
./bin/alpha governor status        # one block per scope, each with its own ceiling
```

Two things to watch on (d): the run summary must carry
`"governor_scope": "s03"`, and the capture **lock**. `timeline_capture.py` called
directly does not take `run_capture.sh`'s lock, so guard it — if
`vault/.capture.lock` holds a live pid, wait rather than running two browsers on
one host.

Playwright lives in the **repo venv** on both machines, not system python.

## 8. Turning the pool on

Only after (a)-(e) pass, and it is a separate decision the user must make:

```
USE_POOL=1        in /etc/alpha/alpha.env
cadence_h: <x>    in config/accounts.yaml defaults
```

**`cadence_h` changes meaning under the pool.** The single-session path takes a
fixed `SLICE` of the most-overdue accounts, so revisit is
`roster/(SLICE × 6)`. A cycle instead takes everything overdue against its
cadence, so **`cadence_h` becomes the revisit control and `SLICE` does nothing**.
Leaving it at the single-session `0.8` makes every session sweep its whole shard
every ten minutes.

Pick it from loads/day: `max_accounts × 24 / cadence_h` per session, against
~340/day as the reference for "looks like a person". Then check the revisit
stays inside the capture window (`WINDOW_HOURS`, **not** the inert
`defaults.window_hours` in the yaml).

Warn the user that the **first pooled cycle is a thundering herd** — everything
is due at once, so it will hit the `POOL_MAX_MINUTES` backstop and drain over
the next few cycles. It looks alarming once and is not a fault.

Then watch the Telegram card: it reports the **observed** revisit interval, and
that is the authority over any arithmetic here.

## Teardown

Removing a session is four things, and skipping any of them keeps billing:

```bash
sudo systemctl disable --now alpha-proxy-<s>          # on the capture host
sudo rm /etc/systemd/system/alpha-proxy-<s>.service /etc/alpha/<s>-session.json
aws lightsail delete-instance  --instance-name alpha-egress-<s> --profile elitra --region $REGION
aws lightsail release-static-ip --static-ip-name alpha-egress-<s>-ip --profile elitra --region $REGION
```

…and drop the block from `config/sessions.yaml`. **Release the static IP**:
AWS bills unattached static IPs, and Lightsail bills *stopped instances* too —
this account already carries an idle `hedge_ip` and a stopped box for exactly
that reason.

## Traps, each of which cost real time

- **Instance and key-pair names share a namespace.** `Some names are already in
  use` when only the key exists.
- **Bundle ids are per region** — `nano_3_0` vs `nano_3_1`. Query them.
- **The IP changes when the static IP attaches.** Anything written with the
  launch IP is already stale.
- **Push the key before locking the firewall**, or you cannot finish the setup.
- **Check the firewall from the blocked side too.**
- **The AWS token can expire mid-sequence** and leaves half-built, billable
  state. Re-check identity between steps; on resume, inspect before creating.
- **`--setenv=ALPHA_PROXY={"server":…}` is mangled by the shell.** Write a script
  file on the box.
- **`systemctl is-active` is not proof the tunnel routes.** curl through it.
- **Exit 0 is not proof the login worked.** Grep the cookie jar for `auth_token`.
- **Playwright is in the repo venv**, not system python, on both machines.
- **Never point `alpha login` at the default profile dir** — that is the live
  session.
- The handle and the egress IPs end up in committed config and docs. That is
  fine while the repo is private; **if it is ever made public, the burner handle
  publicly links that account to an automated crawl.** Templatize first.

## Why this is not in the installable plugin

It needs AWS credentials, the capture host's ssh key and a GUI. A reviewer who
installed the plugin has none of those, so shipping it would only offer them a
procedure they cannot run. `alpha-roster`, `datasette` and `post-notes` stay the
three that travel.
