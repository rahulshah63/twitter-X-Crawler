# alpha-radar

Crawl a hand-picked set of X accounts, rank what they post by rules you can
read, and hand a human the shortlist. An analyst pass then **proposes**
opportunities and stories; nothing is published until an admin approves it.

**No model runs in the crawl.** Judgement is invoked deliberately, on data that
is already captured.

```mermaid
flowchart LR
    A["<b>20 accounts</b><br/>hand-audited whitelist"] --> B["<b>crawl</b><br/>every 10 min<br/>4 most-overdue"]
    B --> C["<b>rules</b><br/>classify · rank<br/><i>same post, same score</i>"]
    C --> D[("<b>SQLite</b><br/>posts · shots<br/>entities · graph")]
    D --> E{{"<b>note pass</b><br/>alpha-notes.path<br/><i>fires when posts land</i>"}}
    E -->|proposes| F["opportunities<br/>+ stories"]
    F --> G{"<b>admin</b><br/>approve?"}
    G -->|yes| H["live in the UI<br/>and the graph"]
    G -->|no| I["killed, with a reason"]
    D --> J["<b>Datasette</b><br/>queue · graph · shots"]

    classDef j fill:#4a2d5d,stroke:#9b6dc7,color:#fff
    classDef d fill:#0b5d3b,stroke:#0f8a58,color:#fff
    class E,G j
    class D,H d
```

## The loop

| | what | who |
|---|---|---|
| **capture** | one page load per account, element-bounded screenshot per post, folded posts expanded from their permalink | systemd, every 10 min |
| **dedupe** | per-account snowflake high-water mark — a re-run captures zero | code |
| **rank** | category · evidence · recency · $ scale · enumerated steps · named tools · stated downside | code, explainable line by line |
| **judge** | is it real, what changes, what would falsify it | you, via the skill |
| **approve** | proposals go live and enter the graph | you |

## Run it

```bash
./bin/alpha timeline --due-only --limit 4   # capture (the timer does this)
./bin/alpha index build --rebuild           # rebuild the queryable index
./bin/alpha ui                              # Datasette on :8081
./bin/alpha index approve opportunities <id> --by you
./bin/alpha notify digest                   # telegram summary
```

`bin/alpha` is the only entry point; everything else is a library.

## Where things live

```
config/accounts.yaml     the 20. Cadence and window live here.
config/sessions.yaml     session pool (gitignored — it names secrets)
lib/timeline_*.py        capture: orchestrator + Playwright driver
lib/extract.js           the ONE DOM extractor. Two copies drift; there is one.
lib/{score,classify,rank}.py   the deterministic pipeline
lib/index_db.py          SQLite index, graph views, the approval gate
lib/defillama.py         falsification: yield ceiling · verify a claimed APY
lib/notify.py            telegram monitor
skills/post-notes/            the judgement pass — one structured note per post
skills/datasette/        reading the protected index
vault/raw/*.jsonl        SOURCE OF TRUTH. index.db is derived from it.
vault/state/             hwm (dedupe) + governor (rate budget)
deploy/                  systemd units + runbook
```

## What live testing established

Every line here was measured, and several cost a rewrite.

- **A keyword query without a crypto anchor is ~90% noise, and no scorer fixes
  it.** `incident-language` returned 12 posts and *zero* were crypto: "under
  investigation" matched a college-football probe and a strike in Iran. The
  noise is on-topic *for the word*. Hence a hand-audited whitelist, not keywords.
- **Extract every scroll round, not once at the end.** X virtualises the
  timeline, so `querySelectorAll` returns only what is mounted right now.
  Scroll-then-extract returned 3-8 posts a page; extract-per-round returned 38.
- **Snowflake ids exceed `Number.MAX_SAFE_INTEGER`.** As JSON numbers they
  silently corrupt the window and dedupe boundaries. They cross into JS as strings.
- **A quote-tweet embeds the quoted post's link**, so `:has(a[href*="/status/ID"])`
  matched both articles and the quoted post got the quoter's screenshot. Identify
  a post by its own permalink — the link wrapping its `<time>`.
- **X caps a third party's view of a following list at ~107 accounts**, and its
  "Who to follow" sidebar reuses the same markup as the real list. Two of the
  first seven co-follow candidates were X's suggestions, not follows.
- **Search is a strict subset of the timeline.** Measured on a gold window:
  timeline 38 posts / 11-of-11 cited permalinks; batched `from:` search 17 / 5.
  Search belongs in the counter-signal sweep, not in capture.
- **Never quote an APY without its TVL floor.** 14.95% organic is ordinary at
  ≥$10m and does not exist at ≥$200m, where the ceiling is 7.04%.

## Volume, and why it is what it is

20 accounts × 4-per-slice × 6 runs/hour = **576 page loads/day**. Visiting all 20
every 10 minutes would be 2,880 — about six times a heavy human, and over the
governor's 90/hour ceiling. Each account is still seen roughly every 50 minutes.

A challenge stops everything on purpose: `exit 3` writes `.capture.disabled` and
every later run refuses to start. Retrying a challenge is how it becomes a ban.

## Caveats

Automated collection is against X's ToS; pacing, jitter and session caps keep
this in personal-research territory. Use a secondary account. A datacenter IP is
challenged harder than residential — that, more than anything else here,
determines how often the session needs recovering.
