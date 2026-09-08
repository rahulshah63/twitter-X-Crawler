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
