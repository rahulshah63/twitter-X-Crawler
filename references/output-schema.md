# Output schema — `post-note/v2`

Every note is a markdown file whose frontmatter is machine-readable and whose
body is human-readable. The frontmatter becomes graph nodes, edges and
aggregates, so consistency there matters more than prose quality.

**`lib/vocab.py` is the authority, not this file.** Every closed set below is
enforced by `lib/vault.py` at write time. This document explains them; the code
decides. Extending a vocabulary is a deliberate edit to **both**.

**Never hand-write a note.** The model emits JSON; `./bin/alpha note` renders
it. A pass on 2026-09-07 wrote thirteen notes with a heredoc and drifted on the
first attempt — `actionability: ignore` (not a valid value), no ledger rows, no
relations. All of it is a one-line rejection through the writer.

```
posts query (JSON)
   │
   ├─ alpha notes prep ──────────► candidates: the mechanical half, no judgment
   │                                 ids, metrics, screenshot path, rejoined URLs,
   │                                 regex cashtags / 0x addresses / @handles
   │
   ├─ the model fills _needs_judgment ─► labels, typed entities, quantities,
   │                                      relations, prose
   │
   ├─ alpha note --batch ───────► VALIDATE ALL, then write:
   │                                 vault/posts/<date>/<id>.md   (human)
   │                                 posts / entities / quantities /
   │                                 relations .jsonl              (machine)
   │
   └─ alpha notes index ────────► note tables in index.db  ← filter + aggregate
                                    (same file as `posts`, so they JOIN)
```

---

## 1. The shape, in order

The frontmatter is written as a labelled menu. Section banners are emitted by
the writer; they are comments, and they are there so a human can find a block
without counting keys.

```yaml
---
# ── identity ──────────────────────────────────────────────
schema: post-note/v2
id: x-<status_id>                     # stable, globally unique, dedupes re-runs
url: https://x.com/<handle>/status/<status_id>

# ── provenance ────────────────────────────────────────────
captured_at: 2026-09-07T12:23:12+00:00
posted_at: "2026-09-07T11:32:43.000Z"  # quoted; drives every recency query
run_id: 20260907T122300Z               # which capture run; screenshots live under it
author:
  handle: @lookonchain
  display_name: Lookonchain
  verified: true
  account_type: analytics              # closed set
  first_party: false                   # is the author the subject of the claim?

# ── metrics (as captured; engagement_rate is derived) ──────
metrics:
  replies: 32
  reposts: 17
  likes: 123
  bookmarks: null                      # null means unread, not zero
  views: 47565
  engagement_rate: 0.00362             # (likes+reposts+replies)/views, computed

# ── labels (closed vocabularies — lib/vocab.py) ────────────
signal_type: [flow, position]          # what KIND of thing this is
confidence: high                       # in the CLAIM, not in your prose
actionability: verify                  # archive | watch | verify | act
stance: bullish                        # what the post argues, not whether it is right
horizon: hours                         # how long the claim stays true
evidence_basis: [screenshot, explorer, post-text]   # what the NOTE checked
quality_flags: [unreconciled-numbers, empty-categories]

# ── entities (typed; `key` is what joins) ──────────────────
entities:
  tokens:
    - {symbol: $PUMP, kind: meme, key: $PUMP, role: subject}
  protocols:
    - {name: Hyperliquid, category: perp-dex, key: hyperliquid, role: venue}
  chains: []
  orgs: []
  people:
    - {handle: @lookonchain, key: @lookonchain, role: source}
  contracts:
    - {address: 0x434b…, kind: eoa, key: 0x434b…, role: actor}
  places: []

# ── quantities (stated:false is re-derived by the writer) ──
quantities:
  - {kind: notional, value: 4700000, unit: USD, of: $PUMP, stated: true}
  - {kind: liquidation_price, value: 0.003916, unit: USD, of: $PUMP, stated: true}
  - {kind: entry_price, value: 0.004608, unit: USD, of: $PUMP, stated: false,
     derived_from: 4.7e6/1.02e9}

# ── relations (closed predicates; per-edge confidence) ─────
relations:
  - {subject: 0x434b…, predicate: long, object: $PUMP, confidence: high}

# ── note-to-note links ─────────────────────────────────────
links:
  - {kind: same_cluster, to: x-2096927934233940260}
cluster: pump-longs-2026-09-07

# ── trailer ────────────────────────────────────────────────
screenshot: shots/<run_id>/screenshots/<handle>/<status_id>.png
tags: [flow, perps, leverage, pump, hyperliquid]
---
```

Body sections, in order, omitting any with no content:

| section | field | what belongs there |
|---|---|---|
| `# <title>` | `summary` | a **claim**, not a topic. "A $43K account carries $389K of 50x notional, reported as 4x returns" — never "Trader longs BNB". Required, ≥ 40 chars |
| `## Summary` | `abstract` | two to four sentences; the whole note compressed. What a reader sees in a digest and what the `notes` table stores for search. Required, ≥ 120 chars |
| `## Post` | `text` | **verbatim**. Paraphrasing here destroys the archival value |
| `## Referenced sources` | `links_out` | the rejoined URLs |
| `## Why it matters` | `why_it_matters` | the mechanism, who bears the risk, then the discount |
| `## How to verify` | `verification` | named checkable steps, with the figures inline |
| `## Unspoken truth` | `unspoken_truth` | what falsifies it, and what the post is quiet about |
| `## Follow-ups` | `follow_ups` | checkboxes |

> The last heading was `## What would falsify this` until 2026-09-07. One
> constant, `FALSIFIER_HEADING` in `lib/vault.py`, so the vault stays internally
> consistent either way.

### The two fields no code generates

`notes prep` supplies fourteen mechanical fields. **`summary` and `abstract` are
not among them, and nothing in the pipeline derives them** — they are the
model's, end to end. The writer therefore holds them to the only two things a
rule can honestly verify:

| check | why |
|---|---|
| `summary` ≥ 40 chars, `abstract` ≥ 120 | under that it is a label, not a claim |
| neither may be a substring of `text` | a summary that restates the post costs the reader exactly as much as the post and tells them nothing |

Both were added after `summary: "x"` rendered as `# x` and passed. They caught a
real one on the way in: a note whose H1 was `"up only"` — nine characters lifted
straight from the post. It now reads *"Two words and an unlabelled chart —
whatever this asserts is entirely inside an image the index cannot read"*, which
is the same post and a different artifact.

Neither check can tell a good summary from a bad one. That part is the
`post-notes` skill's job, and it is the reason the skill exists at all.

---

## 2. Labels

Six axes. Each answers a different question, which is why one field could not
carry them.

| axis | question | values |
|---|---|---|
| `signal_type` | what KIND of thing | see below; pick one or two, not five |
| `confidence` | how good is the evidence | `low` `medium` `high` |
| `actionability` | what should a reader do | `archive` `watch` `verify` `act` |
| `stance` | what does the post argue | `bullish` `bearish` `neutral` `risk-warning` `defensive` |
| `horizon` | how long does it stay true | `now` `hours` `days` `weeks` `structural` |
| `evidence_basis` | what did the NOTE check | `post-text` `screenshot` `explorer` `chain-data` `protocol-api` `defillama` `price-feed` `third-party-post` `none` |

`signal_type`, grouped for reading — the validator takes the union:

- **events** — `flow` `position` `liquidation` `exploit` `depeg` `outage`
  `insolvency` `unlock` `airdrop` `funding` `acquisition` `listing` `delisting`
  `deployment` `launch` `integration` `partnership` `governance` `regulatory`
  `personnel`
- **conditions and analysis** — `yield` `incentive` `metric` `methodology`
  `narrative` `macro` `risk` `technical` `rumor`
- **non-signal** — `marketing` `logistics` `engagement-bait` `off-topic`.
  Typed rather than left empty **on purpose**: noise you can count is noise you
  can filter, and "how much of this roster is off-topic" becomes a query.

`actionability` is the one people get wrong. `archive` means read it, nothing to
do. It is **not** a rejection — a rejection goes to `rejected.jsonl` via
`./bin/alpha note --reject` with a reason.

### `quality_flags` — the failure modes, made countable

The highest-value field in v2, and the reason the schema grew. Each flag is a
mistake that has actually happened, in the post or in how the pipeline handled
it. Because they are labels, `select flag, count(*)` finally answers "how often
does the ranker get fooled the same way".

| group | flags |
|---|---|
| how the post frames numbers | `roe-framing` `notional-as-profit` `no-denominator` `no-tvl-floor` `emissions-unsplit` `self-reported` `unreconciled-numbers` `no-liquidation-level` `unnamed-chain` `price-target` |
| how the source behaves | `self-quote-cluster` `engagement-instruction` `paid-or-affiliated` `first-party-claim` |
| how the **pipeline** mishandled it | `first-party-as-onchain` `scale-word-dropped` `missing-parent` `thread-split` `image-only-claim` `reach-trap` `empty-categories` |

The third group is a bug tracker that lives in the data. Worked examples:

- `first-party-as-onchain` — the classifier scores `evidence=onchain` on any hex
  address in the text. A team publishing its own canonical contract reached rank
  93.55, above two independently verified multi-million perp positions.
- `scale-word-dropped` — `usd_magnitude` reads "4,000 Bitcoin worth $320
  **million**" as `320`, and "a $1 **trillion** market cap" as `1`. Digits
  written out (`$44,000,000,000`) parse correctly.
- `empty-categories` — every leverage and liquidation post in one window came
  back `categories=''` while a launchpad shill got `deployment,unlock,airdrop`.

---

## 3. Entities

Normalisation is the whole game: `Aave`, `aave` and `AAVE protocol` become three
unconnected nodes and the graph is then useless. Every member carries a `key`
computed by the writer — **`key` is what joins, `name` is only for display.**

| bucket | canonical `key` | sub-fields |
|---|---|---|
| `tokens` | `$` + uppercase ticker | `symbol` `name` `kind` `chain` `contract` |
| `protocols` | slug of the official name | `name` `category` `chain` |
| `chains` | slug, no "chain"/"network" suffix unless part of the name | `name` |
| `orgs` | slug of the legal or common name | `name` |
| `people` | `@handle` lowercased, else slug of the real name | `handle` `name` `affiliation` |
| `contracts` | lowercase `0x…`, or `chain:0x…` when ambiguous | `address` `kind` `label` `chain` |
| `places` | slug | `name` |

`places` is new in v2. Jurisdiction is a first-class entity once `regulatory`
and `expands_to` exist — "the Aave App is onboarding Italy and Poland" had
nowhere to go, and hiding it in a relation literal makes it unqueryable.

Sub-field vocabularies:

- `tokens.kind` — `native` `stablecoin` `governance` `meme` `lst` `lrt` `rwa`
  `equity-token` `commodity-token` `points` `nft` `unknown`
- `protocols.category` — `perp-dex` `spot-dex` `aggregator` `lending` `yield`
  `launchpad` `bridge` `stablecoin-issuer` `rwa` `oracle` `wallet` `cex`
  `analytics` `l1` `l2` `restaking` `infra` `unknown`
- `contracts.kind` — `eoa` `contract` `multisig` `treasury` `bridge` `vault`
  `pool` `token` `unknown`

### `role` — the field that makes entities rankable

Every entity carries a role. Without it every entity is equally important and no
query can tell a subject from a passing mention.

`subject` · `actor` · `counterparty` · `venue` · `collateral` · `reward` ·
`quote` · `underlying` · `issuer` · `operator` · `source` · `mentioned`

A protocol and its token are separate entities. Put `Hyperliquid` in `protocols`
and `$PUMP` in `tokens`, and let `issues_token` connect them.

---

## 4. Quantities

Every number worth aggregating, one row each. This is what turns thirteen notes
into "$13.72M of long $PUMP notional across two addresses".

```yaml
- {kind: entry_price, value: 0.004608, unit: USD, of: $PUMP,
   stated: false, derived_from: 4.7e6/1.02e9}
```

| field | meaning |
|---|---|
| `kind` | closed set, below |
| `value` `unit` | `USD` `pct` `x` `tokens` `hours` `days` `count` `bps` |
| `of` | the entity the number is about — joins to `entities[*].key` |
| `stated` | `true` = the post said it. `false` = **the note derived it** |
| `derived_from` | an arithmetic expression, or where it was read from |
| `as_of` | when the number was true, if not `posted_at` |

**`stated: false` is re-computed by the writer.** If `derived_from` parses as
pure arithmetic it is evaluated and must land within 0.5% of `value`, or the
write is rejected. This is the one place the pipeline can catch an invented
number:

```
quantities[6] (entry_price): derived_from '4.7e6/1.02e9' = 0.004607843137,
  but value = 0.0099 (>0.5% apart)
```

If `derived_from` is prose ("screenshot: hypurrscan account value") it is kept
as provenance and not evaluated. Aggregates filter on `stated=1` — **never sum a
number the note derived**, or an entry price computed from a notional gets added
to the notional.

`kind` — positions and flow: `notional` `margin` `deposit` `withdrawal`
`size_tokens` `leverage` `entry_price` `mark_price` `liquidation_price`
`headroom_pct` `pnl_realized` `pnl_unrealized` `open_interest`
`hold_duration_h` · protocol scale: `tvl` `volume` `market_cap` `fees` `revenue`
`supply` `holders` · yield: `apy_total` `apy_base` `apy_reward` `ltv`
`utilization` · corporate: `raise` `valuation` `unlock_value` `airdrop_value` ·
escape hatch, prefer something specific: `count` `percent` `usd`

**Never record `apy_total` alone.** Split `apyBase` from `apyReward`: "almost
10% on USDC" was 9.24% with 7.39pp of emissions — organic 1.85%. And never quote
an APY without its TVL floor: 14.95% organic is ordinary at ≥$10m and does not
exist at ≥$200m, where the ceiling is 7.04%.

---

## 5. Relations

Subject/predicate/object triples with per-edge confidence. The predicate
vocabulary is closed on purpose: a typo'd predicate is worse than a missing
edge, because it silently creates a second vocabulary nobody queries.

| group | predicates |
|---|---|
| structural | `deploys_on` `issues_token` `acquired` `invested_in` `integrates_with` `governs` `competes_with` `employs` `founded` `depends_on` `forks` `curates` `audits` `oracle_for` `custodies` `bridges_to` `expands_to` |
| market | `long` `short` `holds` `bought` `sold` `deposited_into` `withdrew_from` `trades_on` `provides_liquidity_to` `borrowed_from` `collateralized_by` `liquidated_on` `funded_via` |
| events | `exploited` `exploited_via` `listed_on` `delisted_from` `partnered_with` `unlocks_on` `airdrops_to` `offers_yield` `paused` `depegged_from` `ranks` `targets` `canonical_contract` |
| **epistemic** | `claims` `disputes` `corroborates` `contradicts` `verified_against` |
| fallback | `mentions` — if a relation only fits this, it is usually not worth an edge |

The epistemic group is new and is how the graph carries **disagreement** instead
of flattening it. When one account reports large leveraged longs and another
describes thin liquidity against unrealised PnL on the same asset in the same
day, both edges exist and a query on `note_relations.predicate` shows them side
by side. Previously
the graph could only record what accounts talked about.

**Referential integrity is enforced.** `subject` and `object` must match an
entity's `key` or its display form, or be an obvious literal (a number, a date,
a quoted phrase). An edge pointing at an undeclared entity is how a graph fills
with orphan nodes no filter reaches:

```
relations.object '$DOGE' is not in entities — declare it, or make it a literal
```

`qualifier` takes a JSON object for anything that would otherwise be lost:

```yaml
- {subject: $PAIR, predicate: canonical_contract, object: 0x6b1d…,
   confidence: medium, qualifier: {"asserted_by": "the issuer, not read from a chain"}}
```

Every edge appends to `relations.jsonl` with provenance, so when a claim turns
out to be wrong every edge derived from it can be found and dropped.

`links` connects notes to each other: `thread_head` `thread_body` `quotes`
`same_cluster` `follows_up` `contradicts` `corroborates`.

---

## 6. The database

The note tables live **inside `vault/index.db`**, beside `posts` — Datasette
serves exactly one database and cannot join across two, and `posts LEFT JOIN
notes` is the coverage view. They are **derived and safe to drop**, rebuilt from
the four ledgers by `./bin/alpha notes index --rebuild`. It exists so a harness
agent filters and aggregates with SQL instead of parsing frontmatter.

### The four layers

Every table belongs to exactly one, and the layer decides who writes it and what
a rebuild does to it. This is the part a diagram alone will not tell you.

```mermaid
flowchart TB
    subgraph CAP["① CAPTURE · no model · rebuilt from vault/raw/*.jsonl"]
        posts["posts<br/><i>264 rows</i>"]
        entities["entities<br/><i>regex, 4 buckets</i>"]
        accounts["accounts"]
        follows["follows"]
    end
    subgraph NOTE["② NOTE · LLM · rebuilt from vault/*.jsonl ledgers"]
        notes["notes<br/><i>1 per analysed post</i>"]
        ne["note_entities<br/><i>typed + role</i>"]
        nq["note_quantities"]
        nr["note_relations"]
    end
    subgraph KEEP["③ KEPT · human · NOT derived, survives every rebuild"]
        review["review"]
        opportunities["opportunities"]
        stories["stories"]
    end
    subgraph READ["④ READ · 17 views · v_full is the one to open"]
        vfull["v_full<br/><b>one row per post</b>"]
    end
    posts -->|"'x-' || status_id"| notes
    notes --> ne & nq & nr
    posts --> vfull
    notes --> vfull
    ne & nq & nr --> vfull
    posts -.-> review
```

**Layer ③ is the reason a rebuild is safe.** `alpha index build --rebuild` drops
and reloads ① and ②, because both are derived from JSONL on disk. It explicitly
carries ③ across, because nothing else holds those rows.

### Tables

```mermaid
erDiagram
    posts     ||--o| notes           : "n.id = 'x-' || p.status_id"
    posts     ||--o{ entities        : status_id
    posts     ||--o| review          : status_id
    accounts  ||--o{ posts           : "'@'||lower(handle) = lower(p.handle)"
    accounts  ||--o{ follows         : seed
    notes     ||--o{ note_entities   : "1-12 per note"
    notes     ||--o{ note_quantities : "0-9 per note"
    notes     ||--o{ note_relations  : "0-5 per note"
    note_entities ||--o{ note_quantities : "of_entity = key"

    posts {
        TEXT status_id PK
        TEXT handle "HAS an @"
        TEXT posted_at "ISO - NOT sortable as-is"
        TEXT run_id "screenshots live under it"
        TEXT text
        TEXT evidence "classify.py - unreliable"
        TEXT categories "classify.py - often empty"
        INT  usd_magnitude "drops the scale word"
        TEXT screenshot
        INT  replies_reposts_likes_views
    }
    notes {
        TEXT id PK "x-<status_id>"
        TEXT handle
        TEXT posted_at "SORTABLE"
        TEXT summary "the claim - the H1"
        TEXT abstract
        TEXT why_it_matters
        TEXT verification "JSON array"
        TEXT falsifiers "JSON array"
        TEXT post_text "verbatim"
        TEXT signal_type "JSON array - use json_each"
        TEXT evidence_basis "JSON array"
        TEXT quality_flags "JSON array"
        TEXT tags "JSON array"
        TEXT links "JSON - note to note"
        TEXT confidence
        TEXT actionability
        TEXT stance
        TEXT horizon
        TEXT account_type
        INT  first_party
        TEXT cluster
        REAL engagement_rate
    }
    note_entities {
        TEXT note_id FK
        TEXT type "tokens|protocols|chains|orgs|people|contracts|places"
        TEXT key "CANONICAL - join on this"
        TEXT display "for reading only"
        TEXT role "subject|actor|venue|source|..."
        TEXT attrs "JSON sub-fields"
    }
    note_quantities {
        TEXT note_id FK
        TEXT kind
        REAL value
        TEXT unit
        TEXT of_entity "= note_entities.key"
        INT  stated "1=post said it, 0=note derived it"
        TEXT derived_from "re-evaluated by the writer"
    }
    note_relations {
        TEXT note_id FK
        TEXT subject
        TEXT predicate "closed vocabulary"
        TEXT object
        TEXT confidence "per-edge"
        TEXT source_url
    }
    entities {
        TEXT status_id FK
        TEXT bucket "tokens|people|chains|contracts"
        TEXT name "NOT canonicalised"
    }
    accounts {
        TEXT handle PK "NO @ - posts.handle HAS one"
        INT  tier
        REAL cadence_h
        TEXT last_ok
    }
    follows {
        TEXT seed
        TEXT handle
        TEXT captured_at
    }
    review {
        TEXT status_id PK
        TEXT decision
        INT  relevance
        TEXT reason
    }
```

### Why label lists are JSON but entities are a table

Both fan out per note, so the question is whether a child table earns the join.

| | fan-out | cross-note queries | where it lives |
|---|---|---|---|
| `signal_type`, `quality_flags`, `evidence_basis`, `tags`, `links` | ≤ 11 | one, via `json_each` | **JSON on `notes`** |
| entities | ≤ 12 | many — frequency, co-occurrence, "every note about `$PUMP`", the graph | **`note_entities`** |
| quantities | ≤ 9 | many — sums by token, derived-number audit | **`note_quantities`** |
| relations | ≤ 5 | many — the whole graph | **`note_relations`** |

`note_labels` and `note_links` were separate tables until 2026-09-08 and bought
nothing: every question about them is still one line.

```sql
-- was: select value, count(*) from note_labels where kind='quality_flag' group by 1
select je.value, count(*) from notes, json_each(quality_flags) je group by 1;
```

The three that stayed are the ones a JSON column cannot serve, because their
queries **cross notes**: `select of_entity, sum(value) … group by 1` over every
note at once is an index scan against a column, and a full table scan plus a
JSON parse against a document.

### Two joins that are traps

- **`accounts.handle` has no `@`; `posts.handle` does.** Any join needs
  `'@' || lower(a.handle) = lower(p.handle)`. A missing `@` here is what made
  `posts_captured` read 0 for every account.
- **`posts.posted_at` is not sortable as stored.** It is `…T13:27:20.000Z`, so
  comparing it against `datetime('now', …)` pits `'T'` against `' '` and matches
  every post from today. `notes.posted_at` is already normalised; on `posts`, use
  `substr(replace(posted_at,'T',' '),1,19)`.

`entities` (capture-side, one row per raw regex hit, 4 buckets, no roles) and
`note_entities` (canonicalised, 7 types, with a role and sub-fields) are
**different tables on purpose**: the first is what a regex saw, the second is
what the model resolved. Only the second has a `key` you can join on.

Two joins are traps and are worth memorising:

- **`accounts.handle` has no `@`; `posts.handle` does.** Any join needs
  `'@' || lower(a.handle) = lower(p.handle)`. A missing `@` here is what made
  `posts_captured` read 0 for every account.
- **`posts.posted_at` is not sortable as stored.** It is `…T13:27:20.000Z`, so
  comparing it against `datetime('now', …)` pits `'T'` against `' '` and matches
  every post from today. `notes.posted_at` is already normalised; on `posts`,
  use `substr(replace(posted_at,'T',' '),1,19)`.

`entities` (capture-side, one row per raw name) and `note_entities`
(canonicalised, typed, with a role) are **different tables on purpose**: the
first is what a regex saw, the second is what the model resolved. Only the
second has a `key` you can join on.

**No `score`, no `rank`.** A note carries no number from the capture ranker.
That ranker is a reading order that has never read the post — a 425-view promo
held the top rank of a 24h window, and a first-party PR statement reached 93.55
because a hex address in its text read as onchain evidence. Carried into a note
it would be treated as a verdict, and `v_source_quality` would rank sources by
it instead of by what the notes concluded. `engagement_rate` is the one derived
metric, and it is a single ratio with a stated formula rather than a weighted
opinion. Ranking and scoring stay in the capture pipeline, where they are
deterministic, cheap and clearly labelled as triage.

**A note may cite the ranker only when the ranker's behaviour is the finding** —
that is, when a `quality_flag` records it. Two of the thirteen notes in the
2026-09-07 window do: one flags `first-party-as-onchain` and cites the 93.55 it
produced, the other flags `reach-trap` and cites the 7.9 it correctly held down.
Everywhere else the number was removed, because a note that quotes a figure its
own schema no longer carries cannot be checked against itself.

**Why long tables instead of list columns.** `signal_type` as a comma string
makes `count(*) GROUP BY signal_type` impossible without string surgery. One row
per value means every question about labels, entities and numbers is an ordinary
`GROUP BY`. `v_notes` re-packs them for eyeballing; aggregate on the long
tables, filter on the view.

---

## 7. Filtering

`WHERE` on `v_notes`, which carries the labels re-packed as strings.

```bash
alpha notes sql -q "select posted_at, handle, summary from v_notes
                    where actionability in ('verify','act') order by posted_at desc"

# by label — the long table, because a note can carry several
alpha notes sql -q "select n.handle, n.summary from notes n
                    join note_labels l on l.note_id=n.id
                    where l.kind='signal_type' and l.value='flow'"

# by entity — join on key, never on display text
alpha notes sql -q "select n.posted_at, n.handle, n.summary
                    from note_entities e join notes n on n.id=e.note_id
                    where e.key='\$PUMP' and e.role in ('subject','actor')"

# a time window. notes.posted_at is ALREADY sortable — the 'T'/' '
# comparison trap is normalised away on ingest, once, in lib/notes_index.sortable
alpha notes sql -q "select * from v_notes where posted_at >= datetime('now','-24 hours')"
```

Ready-made:

| view | for |
|---|---|
| `v_notes` | flat, one row per note, labels re-packed. Start here |
| `v_post_notes` | coverage: every captured post with its note, or NULL |
| `v_note_backlog` | captured but not yet noted |

Views that were only a `WHERE` on `v_notes` were dropped on 2026-09-08 —
`v_open_verifications`, `v_derived_numbers`, `v_quantity_rollup`, `v_signal_mix`
and `v_disagreements`. Thirty-one views is not a read surface, it is a haystack.
Each is one clause:

```sql
select * from v_notes where actionability in ('verify','act');   -- was v_open_verifications
select * from note_quantities where stated = 0;                  -- was v_derived_numbers
select kind, unit, count(*), sum(value) from note_quantities
  where stated = 1 group by 1, 2;                                -- was v_quantity_rollup
select value, count(*) from note_labels
  where kind = 'signal_type' group by 1;                         -- was v_signal_mix
select * from note_relations
  where predicate in ('disputes','contradicts','corroborates');  -- was v_disagreements
```

**The trap that is normalised away, and why.** `posted_at` arrives as
`2026-09-07T13:27:20.000Z` while `datetime('now','-1 hours')` renders
`2026-09-07 13:08:31`. Comparing them pits `'T'` (0x54) against `' '` (0x20), so
**every post from today sorts above the bound** — a naive query reported 67 posts
when the true answer was 1. The `notes` table stores the sortable form in `posted_at`
and the original in `posted_raw`, so the trap cannot be re-entered downstream.
Against the *capture* database, normalise inline:
`substr(replace(posted_at,'T',' '),1,19)`.

## 8. Aggregation

| view | answers |
|---|---|
| `v_entity_freq` | what the vault is about — notes, distinct sources, `as_subject`, first/last seen |
| `v_entity_cooccurrence` | which pairs travel together, **with `distinct_sources`** |
| `v_flow_by_token` | money by token and kind, `stated=1` and `unit='USD'` only |
| `v_source_quality` | per handle: notes, actionable, archived, `hit_rate`, avg engagement |
| `v_quality_flags` | the pipeline's own error rate, with example ids |
| `v_note_edges` | the graph, with provenance and per-edge confidence |

**`distinct_sources` is the only column that separates a cluster from an echo.**
Two posts naming the same pair are corroboration *only* if two different handles
wrote them. On the 2026-09-07 window every `$PUMP`/`Hyperliquid` pair scores
`notes=2, distinct_sources=1` — one account, quoting itself. The aggregate says
what the prose said, and says it without being asked.

```bash
alpha notes sql -q "select a, b, notes, distinct_sources from v_entity_cooccurrence
                    where distinct_sources >= 2 order by distinct_sources desc"

alpha notes sql -q "select token, kind, n, total from v_flow_by_token
                    where kind='notional' order by total desc"

alpha notes sql -q "select flag, notes, example_ids from v_quality_flags"
```

**Sixteen views total, across both halves.** A view earns its place by encoding
a join or a rule that is easy to get wrong — the `'@'` in the accounts join,
`stated=1` in `v_flow_by_token`, `distinct_sources` in the co-occurrence view.
A view that is one `WHERE` away from another view does not.

## 9. Housekeeping

```bash
alpha notes doctor    # notes on disk vs ledger rows — catches hand-written notes
alpha notes compact   # drop exact-duplicate ledger rows after a re-write
alpha notes index --rebuild
```

The ledgers are append-only, so re-writing a note appends its rows a second
time. `posts.jsonl` survives that (keyed by `id`, last wins); quantities and
relations have no natural key, and without dedupe on load one re-written flow
note **doubles its notional** in `v_flow_by_token`. `read_jsonl` drops
byte-identical repeats and `compact` rewrites the files; both are needed because
only the second one fixes edits that changed a row's content.

`doctor` exists because a hand-written note is invisible to every aggregate on
this page. It found thirteen on its first run.
