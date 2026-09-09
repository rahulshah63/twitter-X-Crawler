# alpha-radar

Crawl a hand-picked set of X accounts, label them by rules you can read, then
write one structured note per post — a claim, typed entities, quantities,
relations, and what the post is quiet about.

**No model runs in the crawl.** Capture is deterministic; judgement runs after,
triggered by the capture that produced the post.

```mermaid
flowchart LR
    A["<b>~40 accounts</b><br/>whitelist"] --> B["<b>capture</b><br/>10 min · 4 overdue"]
    B --> C["<b>classify</b><br/><i>rules, no model</i>"]
    C --> D[("<b>index.db</b><br/>one row per post")]
    D -->|"state/notes-trigger"| E{{"<b>note pass</b><br/>alpha-notes.path"}}
    E -->|LLM| F["labels · entities<br/>quantities · relations"]
    F --> G["vault/posts/*.md"]
    F --> D
    D --> H["<b>Datasette</b><br/>v_post · /graph"]
    classDef j fill:#4a2d5d,stroke:#9b6dc7,color:#fff
    classDef d fill:#0b5d3b,stroke:#0f8a58,color:#fff
    class E j
    class D,G d
```

**No score, no rank** — removed 2026-09-08. The number had never read the post
and readers treated it as a verdict. Ordering is recency.

## Run it

```bash
./bin/alpha timeline --due-only --limit 4      # capture (the timer does this)
./bin/alpha index build                        # rebuild index + note tables
./bin/alpha ui                                 # Datasette on :8081

# the note pass by hand; alpha-notes.path does this on every capture
./bin/alpha notes prep --db --window "3 hours" --new-only \
  | ./bin/alpha notes analyze --write
./bin/alpha notes audit                        # is the shape being filled?
./bin/alpha notes cost                         # tokens + cache rate
```

`bin/alpha` is the only entry point; everything else is a library.

## Layout

```
lib/vocab.py             ONE definition of every closed vocabulary
lib/note_analyze.py      the note prompt — THIS is what the server sends
lib/vault.py             renders a note, validates, appends the ledgers
lib/llm.py               provider-agnostic (openai · anthropic · fixture)
lib/index_db.py          schema, graph views, rebuild
lib/notes_index.py       note tables + views, inside index.db
lib/classify.py          the deterministic labels — no ordering
lib/extract.js           the ONE DOM extractor. Two copies drift.
references/output-schema.md   field contract + DB diagram
references/contract/     GENERATED from vocab.py — schema.json, ontology.md, prompt.md
skills/post-notes/       a by-hand note pass. The server never reads it.
vault/raw/*.jsonl        SOURCE OF TRUTH. Everything else is derived.
deploy/                  systemd units, Caddyfile, runbook
```

`vault/` is runtime data and is **not tracked** — it rebuilds from
`vault/raw/*.jsonl` plus the four ledgers.

## Sessions, egress, and where the data lands

One X login doing the whole roster is the real ceiling, and it is a **detection**
ceiling rather than a capacity one — 24 visits/hour is 576 page loads/day on one
account, well past the ~340/day that reads as a person. More sessions is how
that gets divided.

**A session is an X account plus one permanent egress IP.** Nothing else about
the pipeline is duplicated: every worker runs on the same host and writes into
the same vault and the same database.

```mermaid
flowchart TB
    R["<b>config/accounts.yaml</b><br/>the roster"] --> SH{{"<b>shard</b><br/>stable · capacity-aware<br/><i>lib/sessions.py</i>"}}

    subgraph HOST["<b>alpha-discovery</b> · one host · one database"]
        direction TB
        SH --> W1["worker <b>s01</b><br/>@pocp_protocol"]
        SH --> W2["worker <b>s02</b><br/>@story_pjm<br/><i>max_accounts 8, ramping</i>"]
        W1 --> V[("<b>vault/raw/*.jsonl</b><br/>SOURCE OF TRUTH")]
        W2 --> V
        V --> DB[("<b>index.db</b><br/>derived, rebuildable")]
        DB -. "state/notes-trigger" .-> N{{"<b>note pass</b><br/>alpha-notes.path"}}
        N -->|LLM| DB
        DB --> DS["<b>Datasette</b><br/>v_post · /graph"]
    end

    W1 ==> E1(["<b>44.219.48.165</b><br/>us-east-1 · direct"])
    W2 ==> TUN["<b>alpha-proxy-s02.service</b><br/><i>socks5 127.0.0.1:1080</i>"]
    TUN ==> E2(["<b>3.7.92.71</b><br/>ap-south-1 · static"])
    E1 ==> XC(("x.com"))
    E2 ==> XC

    classDef j fill:#4a2d5d,stroke:#9b6dc7,color:#fff
    classDef d fill:#0b5d3b,stroke:#0f8a58,color:#fff
    classDef net fill:#1e3a5f,stroke:#4a90d9,color:#fff
    class SH,N j
    class V,DB d
    class E1,E2,TUN net
```

The split is narrow on purpose:

| per session | shared by every session |
|---|---|
| the X account | `vault/raw/*.jsonl` — the source of truth |
| the egress IP | `index.db` — one row per post |
| its own browser process | Datasette, the write API, `/graph` |
| its own governor bucket (`max_loads_per_hour`) | the roster |
| its shard of the roster (`max_accounts`) | the note pass and its ledgers |
| its own health + quarantine state | Telegram |

**So adding a session does not add a database, a Datasette, or a dataset.** It
adds a login and a route to the internet. Both workers append to the same
`vault/raw/*.jsonl`, and `hwm.json` dedupes across them, so a post is captured
once no matter which session saw it.

### Two rules the pool exists to enforce

**One session, one IP, permanently.** An account seen from two countries in an
hour reads as a stolen credential, and X challenges that far faster than it
challenges scraping. The proxy is therefore a property of the *session*, never
of the run, and the remote box carries a **static** IP — a dynamic one silently
changes on stop/start and would move the account to a new country mid-life. If
s02's tunnel is down its shard fails and quarantines; it never falls back to the
host IP, because that would put both accounts on one address.

**Loads per day is the number that matters**, not the account count:
`max_accounts × 24 / cadence_h`. A bigger shard at a slower cadence is *safer*
than a small shard at a fast one — 30 accounts every 2h is 360 loads/day, while
20 accounts hourly is 480.

### Ramping a fresh account

Sharding is **monotone**: raising a session's `max_accounts` only ever moves
*more* handles onto it and never reshuffles the ones it already has. That is
what makes `8 → 16 → 30` over a fortnight a non-event. A brand-new login handed
a full shard on day one is the classic way to get challenged.

### Current state

**The pool is on** (2026-09-09). Two sessions: s01 `@pocp_protocol` direct from
`44.219.48.165` (us-east-1), s02 `@story_pjm` through an SSH tunnel to a static
`3.7.92.71` (ap-south-1). `cadence_h` is **2.0**, which under the pool is the
revisit control — s02 is capped at 8 accounts while it ramps, so s01 carries 32:

| | before the pool | now |
|---|---|---|
| s01 | 576 loads/day | **384** |
| s02 | — | 96 |
| revisit | 1h40 | 2h (3h window, 1h margin) |

s02's `max_accounts` goes 8 → 16 → 30 over roughly a fortnight; sharding is
monotone, so each step only moves more handles onto it. Watch the observed
revisit on the Telegram card rather than the arithmetic above.

```bash
./bin/alpha sessions list           # who is usable, and from which IP
./bin/alpha cycle --dry-run --due-only   # who would get what — no browser
./bin/alpha governor status         # each session's own rolling hour
```

## Five things that will bite you

- **`posted_at` is not sortable.** It is `…T13:27:20.000Z`, so comparing it to
  `datetime('now',…)` pits `'T'` against `' '` and matches every post from
  today — 67 reported where the answer was 1. `posted_sortable` is the fixed
  form, but it is NULL until a post is noted, so ordering by *it* hides the
  whole backlog.
- **`accounts.handle` has no `@`; `posts.handle` does.** Any join needs
  `'@' || lower(a.handle) = lower(p.handle)`.
- **The classifier's labels are unreliable, and the notes say so.**
  `usd_magnitude` drops the scale word ("$320 million" → `320`),
  `evidence=onchain` fires on any hex address, `categories` is empty on ~60% of
  posts. Each has a `quality_flag`, so the error rate is a query.
- **The prompt cache needs the stable text to be its own message.** Vocabulary
  at the head of the user message: 0% cached. Inside the system message: 99% of
  the prompt. `prompt_cache_key` alone does nothing.
- **A challenge stops everything on purpose.** `exit 3` writes
  `.capture.disabled` and every later run refuses to start. Retrying a challenge
  is how it becomes a ban.

More, with the measurements behind them, in `CLAUDE.md`.

## Kept but unused

`review`, `opportunities` and `stories` still exist and still hold rows, but
**nothing writes to them.** The propose/approve flow and the
`alpha-opportunities` skill were retired 2026-09-08. The tables stay because
they hold real decisions and survive every rebuild, so restoring the flow means
adding routes back, not recovering data.

## Caveats

Automated collection is against X's ToS; pacing, jitter and session caps keep
this in personal-research territory. Use a secondary account.
