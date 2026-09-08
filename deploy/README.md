# Deploying alpha-discovery to an EC2 host

Phase 1 only: capture into `queue.jsonl` + a review UI. No model runs on the
server.

## What goes where

| | path | note |
|---|---|---|
| code | `/opt/alpha-discovery` | this repo subdir |
| secrets | `/etc/alpha/` | **never** in the repo — `chmod 600` |
| logs | `/var/log/alpha/` | |
| data | `/opt/alpha-discovery/vault` | put it on its own volume if you keep screenshots |

## One-time, on a machine with a GUI

The login cannot happen on the server: there is no browser to log into. Do it
locally, then ship the session.

```bash
./bin/alpha login                                    # or --credentials for a burner
./bin/alpha session export -o /tmp/x-session.json    # 19 cookies, mode 600
scp /tmp/x-session.json ubuntu@HOST:/etc/alpha/
```

`export` refuses to write a file with no `auth_token`, so a dud session cannot
be shipped by accident.

## On the host

```bash
sudo mkdir -p /opt/alpha-discovery /etc/alpha /var/log/alpha
sudo chown -R ubuntu:ubuntu /opt/alpha-discovery /var/log/alpha
sudo chmod 750 /etc/alpha

git clone <repo> /tmp/elitra && cp -r /tmp/elitra/alpha-discovery/* /opt/alpha-discovery/
cd /opt/alpha-discovery
python3 -m venv .venv
.venv/bin/pip install playwright==1.62.0 pyyaml datasette datasette-json-html pillow
.venv/bin/playwright install --with-deps chromium     # --with-deps pulls the X libs

sudo cp deploy/alpha.env.example /etc/alpha/alpha.env   # then edit it
sudo chmod 600 /etc/alpha/alpha.env /etc/alpha/x-session.json

# .path too — the note pass is started by alpha-notes.path, not a timer, and a
# glob of only *.service *.timer silently leaves it out.
sudo cp deploy/*.service deploy/*.timer deploy/*.path /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now alpha-capture.timer alpha-ui.service
# The note pass: enable the PATH unit, never the service (enabling the service
# would run it once at boot and never again) and never a timer.
sudo systemctl enable --now alpha-notes.path
```

## Verify before trusting it

```bash
./bin/alpha session                       # must print: session OK — @handle
sudo systemctl start alpha-capture        # one cycle, watch it
tail -f /var/log/alpha/capture.err
./bin/alpha status && ./bin/alpha governor status
```

## The UI

Datasette binds to **127.0.0.1:8081 on purpose** — the DB holds captured posts
and the review decisions on them. Put a reverse proxy with auth in front:

```caddy
alpha.example.com {
    basicauth { admin <bcrypt-hash> }
    reverse_proxy 127.0.0.1:8081
}
```

Then `/v_unreviewed` is the triage queue, with an inline screenshot per row.

## Things that will bite you

**Datacenter IP.** EC2 ranges get challenged far harder than residential. This
is the single biggest factor in how often the session dies. If challenges are
frequent, a residential proxy on the session will help more than anything else
here — and note the proxy must be *pinned* to the session: an account seen from
two countries in an hour reads as a stolen credential.

**A challenge stops everything, on purpose.** `exit 3` writes
`vault/.capture.disabled` and every later run refuses to start. Retrying a
challenge is how it becomes a ban. Clear it deliberately:

```bash
./bin/alpha session          # confirm it is actually healthy first
rm vault/.capture.disabled
```

**Sessions expire.** Months, typically. With `CREDS` set, the preflight attempts
one autonomous re-login and re-exports the session; without it, you re-login by
hand. Either way `capture.log` says which happened.

**One capture path: the profile timeline.** This follows the Chrome-harness run
that produced the reference output — 1 profile navigation for all the capture,
7 permalink expansions, and 4 searches used *only* for counter-signal
("overvalued OR warning OR risk", "wash OR fake volume"). Nothing was captured
by search there, and when measured head to head over a gold window the batched
`from:` search returned 17 posts / 5-of-11 gold against the timeline's 38 / 11.
Search is a strict subset and its index lags newest-first, so it belongs in the
Phase-2 counter-signal sweep, not in capture.

**Volume.** 50 accounts x one page load each:

| cadence | loads/day | note |
|---|---|---|
| 5h | 240 | current default; very safe |
| 3h | 400 | safe |
| 2h | 600 | edge of the band |
| hourly | 850 | above what a heavy human does — expect challenges |

The governor caps a rolling hour at 200 regardless of cadence.

**Disk.** ~5.4KB per screenshot, pruned at `KEEP_DAYS`. Screenshots for posts
that became notes are kept.
