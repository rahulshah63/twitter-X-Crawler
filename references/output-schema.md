# Output schema — `post-note/v2`

One post is **one row** in `posts` plus **one markdown file** in
`vault/posts/<date>/<status_id>.md`. Both are derived from the four JSONL
ledgers, so both rebuild.

**`lib/vocab.py` is the authority, not this file.** Every closed set is enforced
by `lib/vault.py` at write time; `references/contract/` is generated from it
(`schema.json`, `ontology.md`, `prompt.md`). This document explains; the code
decides.

**Never hand-write a note.** The model emits JSON, `./bin/alpha note` renders it.
A pass that used a heredoc drifted immediately — `actionability: ignore` (not a
valid value), no ledger rows, no relations. All of it is a one-line rejection
through the writer.

```
posts query → alpha notes prep      the mechanical half, no judgement
            → the model fills _needs_judgment
            → alpha note --batch    VALIDATE ALL, then write .md + 4 ledgers
            → alpha notes index     load into index.db
```

---

## 1. The note

Frontmatter blocks, in order: **identity · provenance · metrics · labels ·
entities · quantities · relations · links · trailer**. Body sections:

| section | field | what belongs there |
|---|---|---|
| `# <title>` | `summary` | a **claim**, not a topic. ≥ 40 chars |
| `## Summary` | `abstract` | 2-4 sentences; the note compressed. ≥ 120 chars |
| `## Post` | `text` | **verbatim** |
| `## Why it matters` | `why_it_matters` | the mechanism, who bears the risk, then the discount |
| `## How to verify` | `verification` | named checkable steps, figures inline |
| `## Unspoken truth` | `unspoken_truth` | what falsifies it, and what the post is quiet about |

`summary` and `abstract` are the only fields **nothing** generates — no code
path derives them. The writer checks the two things a rule can: the length
floors above, and that neither is a substring of the post. Both were added after
`summary: "x"` rendered as `# x` and passed.

## 2. Labels

| axis | question | values |
|---|---|---|
| `signal_type` | what KIND of thing | 33, incl. `marketing` `logistics` `engagement-bait` `off-topic` |
| `confidence` | how good is the evidence | `low` `medium` `high` |
| `actionability` | what should a reader do | `archive` `watch` `verify` `act` |
| `stance` | what does the post argue | `bullish` `bearish` `neutral` `risk-warning` `defensive` |
| `horizon` | how long it stays true | `now` `hours` `days` `weeks` `structural` |
| `evidence_basis` | what the NOTE checked | `post-text` `screenshot` `explorer` `chain-data` … |
| `quality_flags` | the failure mode | 21, below |

Non-signal types are typed rather than left empty **on purpose**: noise you can
count is noise you can filter.

`archive` is not a rejection — a rejection goes to `rejected.jsonl` via
`./bin/alpha note --reject` with a reason.

### `quality_flags` — the failure modes, made countable

The reason the schema grew. Each flag is a mistake that has actually happened,
in the post or in how the pipeline handled it, so `select flag, count(*)`
answers "how often does this happen".

| group | flags |
|---|---|
| how the post frames numbers | `roe-framing` `notional-as-profit` `no-denominator` `no-tvl-floor` `emissions-unsplit` `self-reported` `unreconciled-numbers` `no-liquidation-level` `unnamed-chain` `price-target` |
| how the source behaves | `self-quote-cluster` `engagement-instruction` `paid-or-affiliated` `first-party-claim` |
| how the **pipeline** mishandled it | `first-party-as-onchain` `scale-word-dropped` `missing-parent` `thread-split` `image-only-claim` `reach-trap` `empty-categories` |

The third group is a bug tracker living in the data:

- `first-party-as-onchain` — `evidence=onchain` fires on any hex address, so a
  team publishing its own contract scores `onchain`.
- `scale-word-dropped` — `usd_magnitude` reads "$320 **million**" as `320`.
- `empty-categories` — empty on ~60% of posts, including every leverage post in
  one window.

## 3. Entities

Normalisation is the whole game: `Aave`, `aave` and `AAVE protocol` become three
unconnected nodes. Every member carries a `key` computed by the writer —
**`key` joins, `name` is display only.**

| bucket | canonical `key` | sub-fields |
|---|---|---|
| `tokens` | `$` + uppercase ticker | `symbol` `name` `kind` `chain` `contract` |
| `stocks` | `$` + uppercase ticker | `symbol` `name` `kind` `venue` `wrapper` |
| `protocols` | slug | `name` `category` `chain` |
| `chains` `orgs` `places` | slug | `name` |
| `people` | `@handle` lowercased | `handle` `name` `affiliation` |
| `contracts` | lowercase `0x…`, or `chain:0x…` | `address` `kind` `label` `chain` |

`stocks` is separate from `tokens` because SPY on Robinhood Chain wraps
something that exists off-chain — conflating them makes "money by token" wrong.
It earned a bucket on the numbers: 21 of 275 posts. `macro` did not: 1 of 275.

Every entity carries a **`role`** — `subject` `actor` `counterparty` `venue`
`collateral` `reward` `quote` `underlying` `issuer` `operator` `source`
`mentioned`. Without it every entity ranks equally and no query can tell a
subject from a passing mention.

## 4. Quantities

```yaml
- {kind: entry_price, value: 0.004608, unit: USD, of: $PUMP,
   stated: false, derived_from: 4.7e6/1.02e9}
```

| field | meaning |
|---|---|
| `kind` | 32, closed |
| `of` | joins to `entities[*].key` |
| `stated` | `true` = the post said it. `false` = **the note derived it** |
| `derived_from` | arithmetic, or where it was read from |

**`stated: false` is re-computed by the writer.** If `derived_from` parses as
arithmetic it must land within 0.5% of `value` or the write is rejected — the
one place the pipeline can catch an invented number:

```
quantities[6] (entry_price): derived_from '4.7e6/1.02e9' = 0.004607843137,
  but value = 0.0099 (>0.5% apart)
```

Aggregates filter on `stated=1`. **Never sum across both** — an entry price
derived from a notional would be added to that notional.

Never record `apy_total` alone: split `apy_base` from `apy_reward`, and never
quote an APY without its TVL floor.

## 5. Relations

Subject/predicate/object with per-edge confidence. **49 closed predicates** —
structural, market, events, and the epistemic four (`claims` `disputes`
`corroborates` `contradicts`) that let the graph hold a disagreement instead of
picking a side. Full list with the `edge_type_map` in
`references/contract/ontology.md`.

**Referential integrity is enforced.** `subject` and `object` must match a
declared entity's `key` or display form, or be an obvious literal:

```
relations.object '$DOGE' is not in entities — declare it, or make it a literal
```

## 6. The database

`vault/index.db` — **6 tables, 19 views.** Regenerated by
`alpha index build --rebuild`, which drops the derived objects **in place** and
never unlinks the file (unlinking left Datasette serving a deleted inode: 0 rows
over HTTP before a restart, 3 after, no error anywhere).

```mermaid
erDiagram
    posts ||--o{ note_entities   : "VIEW · json_each"
    posts ||--o{ note_quantities : "VIEW · json_each"
    posts ||--o{ note_relations  : "VIEW · json_each"
    posts ||--o| review          : status_id
    accounts ||--o{ posts        : "'@'||lower(handle) = lower(p.handle)"
    accounts ||--o{ follows      : seed

    posts {
        TEXT status_id PK
        TEXT handle "HAS an @"
        TEXT posted_at "NOT sortable as-is"
        TEXT posted_sortable "NULL until noted"
        TEXT text
        TEXT evidence "classifier - unreliable"
        TEXT categories "classifier - often empty"
        INT  usd_magnitude "drops the scale word"
        TEXT shot "markdown img"
        TEXT note "markdown link to the .md"
        TEXT note_meta "JSON block"
        TEXT note_labels "JSON block"
        TEXT note_summary "JSON block - NULL = not analysed"
        TEXT note_narrative "JSON block"
        TEXT note_entities "JSON array"
        TEXT note_quantities "JSON array"
        TEXT note_relations "JSON array"
    }
    accounts {
        TEXT handle PK "NO @ - posts.handle HAS one"
    }
    follows {
        TEXT seed
        TEXT handle
    }
    review {
        TEXT status_id PK
        TEXT decision
    }
```

**One table for the post.** The note is four JSON blocks mirroring the
frontmatter, not 23 flat columns — 23 made `posts` unreadable and none is
queried alone. `posted_sortable` stays flat because it is the ORDER BY on every
query.

**`note_entities`, `note_quantities` and `note_relations` are VIEWS** that
`json_each` three JSON arrays on the row, so storage is one table while every
aggregation query is still written against rows.

> **Tripwire:** a `json_each` unnest cannot be indexed. Measured — 1k posts:
> 15ms; 10k: 150ms; 50k: 770ms, against Datasette's 8s limit. Linear, so about a
> year of capture. Materialise them back into tables near ~300k rows.

`review`, `opportunities` and `stories` are **kept but unused** — the
propose/approve flow was retired 2026-09-08. They hold real decisions and are
not in the drop list, so a rebuild preserves them.

> Removing a table from `SCHEMA` is **not** enough to delete it: it then sits in
> neither the create nor the drop list and survives every rebuild as an orphan.
> `entities` sat at 203 stale rows against the live 221, and `relations` held 5
> byte-identical to `note_relations`. Retired tables are dropped explicitly.

## 7. Filtering and aggregation

```bash
# read one post, everything
alpha notes sql -q "select * from v_post limit 1"

# the queue
alpha notes sql -q "select posted_at, handle, actionability, claim from v_notes"

# a label — JSON, so json_each
alpha notes sql -q "select je.value, count(*) from posts,
                    json_each(json_extract(note_labels,'\$.quality_flags')) je
                    group by 1"

# an entity — join on key, never display
alpha notes sql -q "select n.claim from note_entities e
                    join v_notes n using (status_id)
                    where e.key='\$PUMP' and e.role in ('subject','actor')"
```

| view | for |
|---|---|
| `v_post` | one post, the markdown's shape |
| `v_notes` · `v_note_backlog` | scan analysed / what is left |
| `v_entity_freq` · `v_entity_cooccurrence` | what the vault is about; `distinct_sources ≥ 2` is corroboration |
| `v_flow_by_token` | money by token, `stated=1` only |
| `v_source_quality` · `v_quality_flags` | per-handle hit rate; the classifier's error rate |
| `v_note_edges` · `v_graph_edges` · `v_graph_nodes` · `v_graph_cooccurrence` | the graph |

A view earns its place by encoding a join or a rule that is easy to get wrong —
the `'@'` in the accounts join, `stated=1`, `distinct_sources`. Anything one
`WHERE` from another view is a query, not a view.

## 8. Housekeeping

```bash
alpha notes audit     # is the shape being filled? also checks every canned query
alpha notes doctor    # notes on disk vs ledger rows
alpha notes compact   # drop duplicate ledger rows after a re-write
alpha notes cost      # tokens + cache rate
alpha notes contract  # regenerate references/contract/ from vocab.py
```

`compact` matters: the ledgers are append-only, so re-writing one flow note
appends its quantities again and **doubles its notional**. `doctor` exists
because a hand-written note is invisible to every aggregate — it found thirteen
on its first run.
