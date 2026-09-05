# Output schema

Every note is a markdown file whose frontmatter is machine-readable and whose
body is human-readable. The frontmatter is the part that becomes graph nodes and
edges later, so consistency there matters more than prose quality.

## Frontmatter fields

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | string | yes | `x-<status_id>`. Stable, globally unique, dedupes re-runs |
| `url` | string | yes | Canonical `https://x.com/<handle>/status/<id>` |
| `captured_at` | ISO 8601 | yes | When this pipeline saw it |
| `posted_at` | ISO 8601 | yes | From `time[datetime]`. Drives recency queries |
| `author.handle` | string | yes | With the `@` |
| `author.display_name` | string | no | |
| `author.verified` | bool | yes | |
| `metrics.*` | int \| null | yes | `null` means unread, not zero |
| `alpha_score` | int | yes | Heuristic score at capture time. Kept for tuning, not authority |
| `signal_type` | list | yes | From the taxonomy below |
| `confidence` | enum | yes | `low` \| `medium` \| `high` — in the *claim*, not in your summary |
| `actionability` | enum | yes | `archive` \| `watch` \| `verify` \| `act` |
| `entities.*` | lists | yes | Six typed buckets, below. Empty lists are fine |
| `relations` | list | yes | Triples, below. May be empty |
| `screenshot` | string \| null | yes | Filename relative to the note |
| `tags` | list | no | Free-form, for the user's own filing |

## signal_type taxonomy

Closed set. Pick one or two, not five.

`funding` · `listing` · `exploit` · `governance` · `deployment` · `unlock` ·
`airdrop` · `partnership` · `regulatory` · `depeg` · `flow` · `narrative` ·
`technical` · `personnel` · `rumor`

## Entity buckets and normalization

Normalization is the whole game — `Aave`, `aave`, and `AAVE protocol` become
three unconnected nodes in a graph, and the graph is then useless.

| Bucket | Canonical form | Example |
|---|---|---|
| `tokens` | `$` + uppercase ticker | `$ETH`, `$AAVE` |
| `protocols` | Official name, original casing, no suffix | `Aave`, `Uniswap`, `Lagoon Finance` |
| `chains` | Common name, no "chain"/"network" suffix unless part of the name | `Ethereum`, `Avalanche`, `Base`, `Arbitrum` |
| `orgs` | Legal or common name | `Coinbase`, `Paradigm`, `SEC` |
| `people` | Real name if known, else `@handle` | `Vitalik Buterin`, `@0xexample` |
| `contracts` | Lowercase `0x` address, prefixed with chain if ambiguous | `ethereum:0xabc...` |

A protocol and its token are separate entities. Put `Aave` in `protocols` and
`$AAVE` in `tokens`, and let the `issues_token` relation connect them.

## Relations

Subject/predicate/object triples. The predicate vocabulary is closed on purpose:

| Predicate | Subject → Object |
|---|---|
| `deploys_on` | protocol → chain |
| `issues_token` | protocol/org → token |
| `acquired` | org → org/protocol |
| `invested_in` | org/people → protocol/org |
| `integrates_with` | protocol → protocol |
| `exploited` | people/org → protocol |
| `exploited_via` | protocol → technical (vector) |
| `governs` | token → protocol |
| `listed_on` | token → org (venue) |
| `competes_with` | protocol → protocol |
| `employs` | org → people |
| `founded` | people → org/protocol |
| `depends_on` | protocol → protocol (oracle, bridge, sequencer) |
| `unlocks_on` | token → date |
| `offers_yield` | protocol → token/pool (added 2026-09-04 for the yield tier) |
| `verified_against` | post/claim → external source (added 2026-09-04; DefiLlama, a scanner) |
| `mentions` | anything → anything (fallback; use sparingly) |

Extending the vocabulary is allowed but should be a deliberate edit to this
table, not an inline invention. If a relation only fits `mentions`, it is
usually not worth an edge.

Each triple appends to `relations.jsonl` with its provenance:

```json
{"subject":"Aave","predicate":"deploys_on","object":"Avalanche",
 "source_id":"x-1965432100987654321","source_url":"https://x.com/...",
 "confidence":"high","observed_at":"2026-09-04T06:10:00.000Z"}
```

Provenance on every edge is what makes the graph auditable — when a claim turns
out to be wrong, every edge derived from it can be found and dropped.

## Yield claims

A yield post carries a number, and a number is checkable. Before writing a note
for anything in the `yield` category, run the claim against chain data:

```bash
./bin/alpha yield verify --rate 9 --venue morpho
```

Record the outcome in the note body under `## How to verify`, and emit a
`verified_against` relation naming the source. Three outcomes, all worth a note:

- **Confirmed** — the pool exists at roughly the claimed rate. `confidence: high`.
- **Inflated** — the pool exists but pays less than claimed. Write the real
  number in the summary. This is the common case and the most useful one.
- **Unverified** — no matching pool. Not the same as false; it may be new or
  unindexed. `confidence: low`, and say which it is.

Never copy a claimed APY into `summary` as though it were established. The
claimed rate belongs in `## Post` (verbatim); the measured rate belongs in the
summary.

## Body sections

In order, omitting any that have no content: `# <summary>`, screenshot embed,
`## Post` (verbatim quote plus attribution link), `## Referenced sources`,
`## Why it matters`, `## How to verify`, `## What would falsify this`,
`## Follow-ups` (checkboxes).

Quote the post text verbatim. Paraphrasing inside the `## Post` block destroys
the archival value — the analysis goes in `## Why it matters`, where it belongs.
