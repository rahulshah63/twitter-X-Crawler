# Using alpha-radar as a reviewer

No checkout needed — the skills read the Datasette instance over HTTP.

## Install

```
/plugin marketplace add elitraOS/alpha-radar
/plugin install alpha-radar@alpha-radar
```

Private repo, so GitHub access first (`gh auth login`).

## Point it at the data

```
Use these credentials:
  username: alpha
  password: <ask>
against the Datasette instance at https://<host>
```

The skills load from that phrasing. `/post-notes` runs a note pass by hand.

## Read-only, by design

You can read every table and view, run SQL, and fetch screenshots and the
markdown notes. You cannot write: Datasette is read-only and the note writer
runs on the server.

## Where to look

| | what |
|---|---|
| `/index/v_post` | **one post, everything** — identity, provenance, metrics, labels, entities (nested by type), quantities, relations, narrative |
| `/index/v_notes` | scan the analysed posts — claim, actionability, confidence, flags |
| `/index/v_note_backlog` | captured but not yet analysed |
| `/index/v_quality_flags` | how often the classifier got it wrong |
| `/index/v_entity_cooccurrence` | which entities travel together — `distinct_sources ≥ 2` is corroboration, 1 is an echo |
| `/index/v_flow_by_token` | money by token, `stated=1` only |
| `/graph` | the entity graph; toggle co-occurrence |
| `/notes/<date>/<id>.md` | the note as markdown |

Canned queries are on the database page.

## Two traps

- **`posted_at` is not sortable** (`…T13:27:20.000Z` vs `datetime('now')`).
  Use `posted_sortable` — but it is NULL until a post is noted, so ordering by
  it hides the backlog. `note_summary IS NULL` is the has-no-note test.
- **`evidence`, `categories` and `usd_magnitude` are the classifier's and they
  lie.** The note's own view is in `labels`; the classifier's mistake is in
  `quality_flags`.

---

# Operators: which machine crawls which X account

Everything above is the reviewer path and needs **none** of this — a reviewer
gets a Datasette URL and a token, never a server. This section is for whoever
has to log into the machines.

## The shape

One capture host does all the work. The other boxes are **network hops only** —
no Python, no vault, no database, no Datasette. They exist so each X account
leaves from its own IP.

```
alpha-discovery  44.219.48.165  us-east-1   <- everything runs here
  ├─ s01 @pocp_protocol  --------------------> direct, 44.219.48.165
  ├─ s02 @story_pjm      -- socks5 :1080 ----> alpha-egress-s02  3.7.92.71     ap-south-1
  ├─ s03 @elitrasw       -- socks5 :1081 ----> alpha-egress-s03  56.10.56.90   ap-southeast-1
  └─ vault/ · index.db · Datasette · API · Telegram
```

| session | X account | egress IP | region | tunnel | session file |
|---|---|---|---|---|---|
| s01 | `@pocp_protocol` | 44.219.48.165 | us-east-1 | none (direct) | `/etc/alpha/x-session.json` |
| s02 | `@story_pjm` | 3.7.92.71 | ap-south-1 | `127.0.0.1:1080` | `/etc/alpha/s02-session.json` |
| s03 | `@elitrasw` | 56.10.56.90 | ap-southeast-1 | `127.0.0.1:1081` | `/etc/alpha/s03-session.json` |

The live mapping is `config/sessions.yaml` **on the server** — gitignored, and
the server's copy is authoritative. Read it there, not from a checkout.

## Getting in

```bash
# the capture host — this is the one you normally want
ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@44.219.48.165
```

**You cannot ssh to an egress box from your laptop.** Each accepts port 22 from
`44.219.48.165/32` and nothing else, so hop through the capture host, where the
keys already live at `~/.ssh/alpha-proxy-s0N.pem` (mode 600):

```bash
ssh -i ~/.ssh/alpha-lightsail.pem ubuntu@44.219.48.165
  ssh -i ~/.ssh/alpha-proxy-s02.pem ubuntu@3.7.92.71     # Mumbai
  ssh -i ~/.ssh/alpha-proxy-s03.pem ubuntu@56.10.56.90   # Singapore
```

A timeout from your own machine is the firewall working, not an outage.

## AWS

Every call needs `--profile elitra`, and **the region differs per box** — a
Lightsail query in the wrong region silently returns nothing rather than an
error:

```bash
aws lightsail get-instances --profile elitra --region us-east-1       # alpha-discovery
aws lightsail get-instances --profile elitra --region ap-south-1      # alpha-egress-s02
aws lightsail get-instances --profile elitra --region ap-southeast-1  # alpha-egress-s03
```

The profile uses browser login. `The provided authorization grant is invalid,
expired, revoked` means the token lapsed — `aws login --profile elitra`, which a
human has to run.

## Which box is the problem?

Start on the capture host; almost nothing requires touching an egress box.

```bash
cd /opt/alpha-discovery
./bin/alpha sessions list        # who is usable, from which IP, who is quarantined
./bin/alpha governor status      # each session's own rolling-hour budget
systemctl is-active alpha-proxy-s02 alpha-proxy-s03
curl -s --socks5-hostname 127.0.0.1:1080 https://api.ipify.org   # must print 3.7.92.71
curl -s --socks5-hostname 127.0.0.1:1081 https://api.ipify.org   # must print 56.10.56.90
```

If a tunnel's curl prints the *host's* IP instead of the egress one, that
session is leaving from the wrong address — stop it rather than let two accounts
share an IP.

A quarantined session is not an emergency: it is probed again at 30m, 2h, 6h and
24h and returns on its own if the challenge has cleared. Only after the last
rung does it need a person.

## Adding another one

`skills/alpha-session/SKILL.md` is the whole procedure — provisioning, the
firewall order that avoids locking yourself out, the tunnel, the browser login a
human has to do, and the checks. **Give the new tunnel its own port** (1080,
1081, 1082 …); two on one port is a silent misroute.

Operational detail — cadence, capacity, the ramp, per-session load — is in
`CLAUDE.md`, not here.
