# Phase 1.5 — the entity layer, as a contract for the brain engine

Phase 1.5 is post-processing between capture (Phase 1) and the **brain /
braintrench engine** (owned by someone else). Its job is to turn captured posts
into *typed, cited, embeddable, relatable* facts and hand them over in a format
the brain can sync, parse and traverse.

It is **not** a curated feed, and it does not decide what a user sees. The user
drives that, and the brain answers.

Everything measured below came from the live index on the box, 2026-09-07.

---

## 0. What changed, and what it implies

| before | now |
|---|---|
| Phase 2 produces a ranked shortlist a human reads | Phase 2 is **internal machine understanding** — "what is this post telling us" — stored, tiered, and **never shown as a feed** |
| we present a curated feed | the brain presents a **related** feed; relevance is decided at query time by the user |
| success = precision (don't waste a queue slot) | success = **recall + relatedness + citability** |
| the approval gate decides *visibility* | the gate decides *trust tier*; everything reaches the brain, labelled honestly |
| our output is a ranked slate for a skill | our output is a **markdown brain repo + typed graph + embedding chunks** |
| Graphiti: rejected outright | Graphiti: **rejected in our ingest, emitted-for on the brain side** (§4) |

Four consequences that drive every decision below.

**a. A false negative is now permanent and invisible.** In a curated feed, a
missed post costs one slot. In a demand-driven feed, if a user asks about `$PONS`
and we never resolved the entity, there is nothing to retrieve *and no way to know
we missed it*. So Phase 1.5 optimises for coverage, and **absence must be recorded
as data** (§13).

**b. Rejected posts become valuable, not discarded.** The brain's "synthesis and
gap analysis" needs counter-evidence. A post rejected with the reason *"first-party
metric, no independent source"* is exactly what makes a cited answer honest. So the
export carries **all 165 captured posts**, with their review decision attached — not
the 28 survivors. This reverses the old markdown wiki, which by design only wrote
notes for posts that passed review.

**c. Ranking stops being the delivery mechanism.** `score.py` / `rank.py` stay as
*capture triage* — they decide what to spend crawl budget on. They no longer decide
what anyone reads. Relatedness comes from typed edges + embeddings + co-occurrence,
not from a rank column.

**d. Every fact needs a citation and a tier.** The brain's terminal node is a
**Cited answer**. If a claim cannot name its `status_id`, URL and screenshot, it
cannot be cited, so it should not be exported as a fact.

---

## 1. The measured baseline

```
posts     165        entities  106 rows / 4 buckets used of 6
relations   0        follows  1934        review 142 (28 keep / 114 reject)
stories     6        opportunities 4      accounts 39
```

Six findings. Each one is a requirement later in this document, and every one of
them got *worse* under the new frame, because recall now matters more than
precision.

**a. The entity layer cannot see the entities the story layer is about.**
`classify.py` ships `"protocols": []` and `"orgs": []` — hardcoded empty, with the
comment *"needs a registry or the model"*.

| named in an approved story | rows in `entities` |
|---|---|
| Pendle (story #5 is entirely about it) | **0** |
| L-BTC (story #6) | **0** |
| Morpho, USDG | **0** |
| Aave, Uniswap | 1 each |

And **all 6 stories and all 4 opportunities carry `entities = []`.** For a brain
that traverses typed edges, this is fatal: the most valuable interpretations in the
system are attached to nothing.

**b. One bucket holds five types.** `entities.bucket='people'` currently contains
`@Uniswap`, `@aave`, `@PancakeSwap`, `@Raydium` (protocols), `@Gate` (exchange),
`@RobinhoodCrypto`, `@WisdomTreePrime` (companies), `@XLayerOfficial` (a chain),
`@vladtenev` (an actual person), `@lookonchain` (a bot feed), `@WhatsApp`.
Typed graph traversal over that produces nonsense.

**c. `tokens` mixes three asset classes.** `$BTC`, `$ETH`, `$SOL` beside `$TSLA`,
`$UBER`, `$STONK` (equities and tokenised equities) beside `$ZCAT`, `$MARSCOIN`,
`$MEME` (memecoins). `$[A-Z]{2,10}` cannot separate them.

**d. No identity, so nothing aggregates and nothing embeds stably.** `entities` is
keyed `(status_id, bucket, name)` — a per-post string bag. `$PENDLE`, `Pendle`,
`@pendle_fi` and `0x808507…` are four unrelated rows. There is no stable id to hang
an embedding or a citation on.

**e. Labels miss precisely the posts a human keeps.**

| | categorized | no category |
|---|---|---|
| **keep** (28) | 8 | **20 (71%)** |
| reject (114) | 11 | 103 |

The kept-but-unlabelled posts name the missing vocabulary exactly:

| kept post | missing concept |
|---|---|
| "SPY on Robinhood Chain: +1,314% to $17.4M", "BUIDL on Aptos +899%" (×4, @tokenterminal) | **tokenised equities / tokenised funds / RWA** — `tokenized` and `RWA` appear nowhere in `CATEGORY_RULES` |
| "Bitcoin ETFs pulled in roughly $3.54B in August" | **ETF flow** — `flow` requires *netflow/inflow/outflow/TVL/whale*; "pulled in" misses |
| "7.1M $PONS burned", "$1.2M of $PAIR burnt" (×3) | **burn / buyback** — no such category |
| "caught both $ZCAT and $STONK, making $3.78M" | **trader P&L / wallet attribution** |
| "Aave V4 active loans ATH $250M", "surpassed $80M volume" | **first-party traction metric** — context, not opportunity. Unlabelled it is indistinguishable from noise |
| "Is Loracle shorting $PONS because of Wintermute? Insider information?" | **manipulation allegation** — adjacent to `exploit`, not the same |
| @Mulight (Chinese: BSC + Robinhood memecoins) | **language** — every rule in `classify.py`/`score.py` is English-only; ≥3 roster accounts post in Chinese |

Two more from the same join: **8 of 28 kept posts have zero entity rows**, and
**23 of 28 kept posts sit at `evidence='assertion'`** — worth 0 of the ranker's
40-point evidence weight.

**f. `relations` has 0 rows and no API route.** `add_relation` is a local CLI only.
`v_graph_edges` is built entirely from `posts JOIN entities` plus quotes, so the
graph shows what accounts *talk about* and never what was *concluded*. A brain that
does "typed graph traversal" would arrive to find one untyped edge kind.

**g. The markdown layer has rotted, and it is about to matter again.** `vault/`
is already an Obsidian vault — `[[wikilinks]]`, frontmatter carrying `entities:` and
`relations:`, per-post notes, per-account notes, and a documented contract in
`references/output-schema.md`. But it holds **8 posts from 2026-09-03/04** by
accounts no longer on the roster, `social-graph.md` says `edges: 3`, and
`wiki/accounts/` is full of handles from a long-dead run. `CLAUDE.md` records that
vault notes were *"dropped by decision"* — Datasette was the better human read
surface.

That decision was right for a human reader and is **wrong for the brain**, whose
input node is literally *"Markdown brain repos → Sync and parse"*. The markdown
layer comes back — but as a **generated export, regenerated whole on every build,
covering everything captured**, never a hand-curated wiki.

---

## 2. What the brain needs from us

```mermaid
flowchart LR
    subgraph AR["alpha-radar (ours)"]
        direction TB
        CAP["Phase 1 · capture<br/>40 accounts, 10 min, no model"]
        P15["Phase 1.5 · entity layer<br/>resolve · label · relate · aggregate<br/>DETERMINISTIC"]
        P2["Phase 2 · internal interpretation<br/>what is this telling us<br/>tier=machine, never a feed"]
        EXP["alpha brain export<br/>markdown + edges + chunks + manifest"]
        CAP --> P15 --> P2 --> EXP
        P15 --> EXP
    end

    subgraph BR["brain / braintrench (theirs)"]
        direction TB
        SYNC["Sync and parse"]
        ENG{"Brain engine"}
        PGL[("PGLite")]
        PGV[("Postgres + pgvector")]
        HR["Hybrid retrieval"]
        TG["Typed graph traversal"]
        SG["Synthesis and gap analysis"]
        ANS["Cited answer"]
        SYNC --> ENG
        ENG -->|default| PGL
        ENG -->|shared or large| PGV
        PGL --> HR
        PGL --> TG
        PGV --> HR
        PGV --> TG
        HR --> SG
        TG --> SG
        SG --> ANS
    end

    USER["AI agent or operator"] --> CLI["CLI or MCP"] --> CFO["Contract-first operations"]
    CFO --> HR
    CFO --> TG
    EXP -->|"git sync · vault/brain/"| SYNC
```

Read off their diagram, the contract has six obligations. Each maps to a section
below.

| their node | what it demands of us | §|
|---|---|---|
| **Sync and parse** | stable ids, a declared schema, idempotent regeneration, content hashes so re-sync is incremental | 12 |
| **Typed graph traversal** | a closed predicate vocabulary with a validated `edge_type_map`, and canonical node ids | 7 |
| **Hybrid retrieval** | declared chunk boundaries with filter metadata — vector search *plus* structured filters | 11 |
| **Synthesis and gap analysis** | counter-evidence, and **recorded absence** — the brain can only report a gap it can see | 13 |
| **Cited answer** | `status_id` + URL + screenshot on every fact; interpretation separable from fact | 10, 14 |
| **Contract-first operations** | a versioned JSON Schema shipped *with* the data, not documented elsewhere | 12 |

---

## 3. Graphiti, revised

Previously I recommended rejecting it. With the brain's pgvector + typed-traversal
path now explicit, the recommendation splits in two.

**In our ingest: still no.** The reasons are unchanged and they are architectural,
not about scale.
- It breaks the founding invariant — `CLAUDE.md`: *"No model runs in the crawl.
  Judgement is invoked deliberately, afterwards."* Graphiti's write path is one or
  more LLM calls **per episode** for extraction, resolution and invalidation. Phase
  1.5 would stop being replayable: re-running it on the same 165 posts would not
  produce the same graph, and a diff would not trace to a code change.
- It would **re-derive what we already resolved deterministically**. We hold the
  registry, the aliases and the disambiguation rules; letting an LLM re-extract
  entities from our own episodes duplicates the work and injects variance into the
  one layer that must be stable, because embeddings and citations hang off it.
- It has no concept of an unapproved fact, and no tier below "fact".

**On the brain side: emit for it, and let its owner choose.** The right move is that
our export maps **1:1 onto Graphiti's ingest primitives**, so adopting it there is a
loader and not a re-model — and so is *not* adopting it.

| Graphiti primitive | we emit |
|---|---|
| episode (raw ground truth + provenance) | `brain/posts/<yyyy-mm-dd>/<status_id>.md` — the immutable sources layer we already have |
| entity node with attributes | `brain/entities/<type>/<slug>.md`, typed frontmatter |
| custom entity type (Pydantic model) | `brain/contract/ontology.md` + `schema.json` — mechanical to translate |
| fact / edge with `valid_at` / `invalid_at` | `brain/edges.jsonl`, bi-temporal (§7.3) |
| `edge_type_map` | ours, verbatim — the one idea taken wholesale |
| `group_id` | `alpha-radar`, so the brain namespaces our facts |
| embedding | `brain/chunks.jsonl` — our chunk boundaries, their embedder |

**One warning to hand the brain owner:** if Graphiti is pointed at our episodes with
extraction enabled, it will re-extract entities and edges from post text and produce
a *second, non-deterministic* entity set alongside ours, with different ids — which
breaks citation stability and doubles the LLM bill. Ingest our `entities/` and
`edges.jsonl` as pre-resolved nodes and facts, and use Graphiti for **embedding,
hybrid search and traversal only**. That is where it is genuinely strong: sub-second
hybrid retrieval, and bi-temporal invalidation semantics we already match.

**What we take from it regardless:** bi-temporal edges (§7.3), ontology-as-code with
an `edge_type_map` (§7.1), and lineage as a hard constraint — `source_ids` NOT NULL
on anything asserted.

---

## 4. Entities

### 4.1 Types

Nine types. `entity_id` is `type:slug`, which makes collisions structurally
impossible (`token:pair` vs `stock:pair`), gives the brain a stable citation key, and
reads legibly in a traversal.

This **extends** the six buckets already specified in `references/output-schema.md`
rather than replacing them — that file is the existing checked-in contract and its
normalization rules stay authoritative.

| type | is | subtypes | maps from `output-schema.md` |
|---|---|---|---|
| `account` | an X account | — (see `account_kind`) | split out of `people` |
| `person` | a named human | founder, dev, trader, official, journalist | `people` |
| `protocol` | Pendle, Morpho, Aave | lending, dex, perp, lst, lrt, stablecoin, bridge, launchpad, yield, rwa, infra | `protocols` (**currently always empty**) |
| `token` | $PAIR, $HYPE, $USDG | native, stable, lst, lrt, governance, meme, wrapped, pt, yt, lp | `tokens` |
| `chain` | Ethereum, Robinhood Chain | l1, l2, l3, appchain, sidechain | `chains` |
| `stock` | $TSLA, SPY, rGOOGL | equity, etf, index, adr, **tokenised_equity** | **new** — finding (c) |
| `company` | Robinhood, BlackRock, PeckShield, a16z | exchange_cex, vc, market_maker, security_firm, custodian, tradfi, media, dao, issuer | `orgs` |
| `market` | `PT-USDG-29OCT2026 on Aave X Layer` | pool, vault, perp_market, lending_market | **new** — the atom an opportunity points at |
| `wallet` | a tracked address | whale, treasury, bridge, attacker, deployer | **new** — split from `contracts` |

`market` earns its place because *"never quote an APY without its TVL floor"* needs a
poolable identity, and because a related feed about a yield opportunity is
meaningless if the thing itself has no node.

A bare `0x…` is **not** an entity — it is an *alias* of a token, market, protocol or
wallet. Until it resolves it stays an unresolved mention, which is a visible work
queue (§8) rather than a silent row.

### 4.2 Accounts — the three account types

`account_kind`, single-valued, because it changes how a claim must be read and
because no account is two of these:

| `account_kind` | example | a post from it *is* |
|---|---|---|
| `human` | @0xKarim, @cobie, @DefiIgnas | judgment. Credibility earned from keep-rate |
| `org` | @pairdotfund, @aave, @CurveFinance | a **first-party claim** — not in doubt as a statement, entirely in doubt as a fact. Must never inherit an analyst's credibility |
| `bot` | @PeckShieldAlert, @WatcherGuru, @lookonchain | a **data event** — high precision, zero interpretation, must not be scored for insight |

Orthogonal and multi-valued, because these genuinely cross:

- `roles` — `first_party` · `analyst` · `investor` · `trader` · `media` · `promo`
  (the existing `bio_tags` vocabulary in `follow_graph.py`).
- `lanes` — `yield` · `exploit` · `deployment` · `technical` · `narrative`
  (exactly today's `signal_type`, so the roster maps in with no translation).
- `languages` — **measured, not assumed**. Finding (e): English-only rules cannot
  fire on a CJK post and three roster accounts post in Chinese.
- `speaks_for` → the protocol or company an `org`/`bot` account speaks for. This is
  what lets "Aave said X" and "@aave said X" be one fact for the brain.

> **Confirm:** you said "People (3 account types)". The three above are
> `human | org | bot`. If you meant the credibility lanes
> (`first-party | analyst | investor` from `TAG_BONUS`), those are `roles` and the
> split is easy to flip — but `account_kind` has to be the single-valued one,
> because a bot feed and a human analyst need different weighting in retrieval.

### 4.3 Identity and the collision problem

One canonical registry, one alias table. `alias_norm` folds case and strips `$`/`@`,
so `$PENDLE` / `Pendle` / `pendle` collapse to one lookup key.

**Ambiguity is representable, never guessed.** `entity_id` sits *inside* the alias
primary key, so one surface form may legitimately map to several entities:

```
ticker  pair -> token:pair     ($PAIR on Robinhood Chain)
ticker  pair -> stock:pair
ticker  hood -> stock:hood     (Nasdaq)
ticker  hood -> token:hood     (a tokenised wrapper)
```

The resolver picks using in-post context and **records which rule fired**:

| `resolution` | rule |
|---|---|
| `exact` | one alias match |
| `scoped` | separated by scope — a chain named in the post, or an explorer link |
| `context` | separated by co-mentions or label (a `yield` post naming Aave → `protocol:aave`) |
| `ambiguous` | >1 candidate, no rule separated them → **left unresolved on purpose**, surfaced in `v_alias_ambiguous` |
| `unresolved` | no candidate → surfaced in `v_unresolved_mentions` |

`v_unresolved_mentions`, ranked by frequency, is the registry's work queue and the
one thing that stops silent decay: `protocols` has been empty since the first run
and nothing ever reported it.

### 4.4 The single place a model is allowed

`alpha entity propose --unresolved --top 30` reads surface forms the deterministic
resolver could not place and proposes registry rows at `tier='machine'` for
approval. Same benefit as Graphiti's extraction, roughly 1/100th the calls (dozens
of unresolved *forms*, not every post), and the resolver itself stays deterministic —
only registry *additions* are proposed.

---

## 5. Labeling

### 5.1 Two layers, kept apart

The architecture already has the seam: `posts`/`entities` are derived and wiped on
`--rebuild`; `review`/`opportunities`/`stories` are judgment and survive. Every new
label lands on one side, explicitly.

| | derived (rebuildable) | asserted (tiered) |
|---|---|---|
| written by | rules in `lib/label.py`, the resolver, DefiLlama | Phase 2's interpretation pass, the operator |
| examples | `cat:yield`, `evidence:onchain`, entity type, chain inference | `flag:manipulation-alleged`, an account's `roles`, any edge with `derivation='agent'` |
| lifecycle | dropped and recomputed every `index build` | appended to `vault/entities/*.jsonl`, replayed on build |
| tier in the export | `derived` | `machine` until approved, then `approved` |

### 5.2 Labels get a `route`, and `route` no longer means "hide"

`label.route ∈ {feed, context, suppress}`:

| route | meaning under the new frame |
|---|---|
| `feed` | high-value for a related feed; retrieve eagerly |
| `context` | true and citable but not itself interesting — first-party traction metrics, price chatter. Retrieve when *asked about the entity*, never as a lead |
| `suppress` | promo, engagement bait, off-topic. **Down-weighted, never deleted** — the brain still needs it to explain why an account's keep-rate is low |

This operationalises a rule currently living only in prose in `CLAUDE.md` —
*"Protocol traction is not an opportunity. 'We surpassed $80M volume' belongs in
the digest as context, never in the opportunities table."* With
`flag:first-party-metric → context`, it is mechanical. Note the shift: under a
curated feed the instruction was *exclude*; for a related feed it is
*retrieve only on demand*, because if a user asks about $PAIR, "they claim $80M
volume and here is why we did not treat it as independent" is a good answer.

### 5.3 New labels, from the measured gap

Added to `CATEGORY_RULES` (`kind='category'`), plus a broader `topic` layer for
things that span categories:

- **categories:** `rwa` · `tokenised_equity` · `etf_flow` · `burn_buyback` ·
  `trader_pnl` · `manipulation_alleged` · `traction_metric` · `launchpad`
- **topics:** `tokenised-equities` · `pt-looping` · `points-programs` ·
  `stablecoin-yield` · `perp-dex-wars` · `restaking` · `memecoin-rotation`
- **flags:** `first-party-metric` · `promo` · `non-english` · `machine-feed` ·
  `unverifiable`

**Every post must land somewhere.** A post with no rule match gets
`topic:unclassified` plus the reason, because for a related feed an unlabelled post
is unreachable, and an unlabelled post that is *silently* unreachable is the worst
outcome in the system.

### 5.4 It has a target, and ground truth already exists

142 review decisions with written reasons are a labelled evaluation set, so labeling
stops being taste. `alpha label eval` reports exactly this table:

| metric | now | target |
|---|---|---|
| kept posts carrying ≥1 category | **8/28 (29%)** | ≥ 85% |
| kept posts carrying ≥1 resolved entity | **20/28 (71%)** | ≥ 95% |
| **all** posts carrying ≥1 resolved entity | not measured | ≥ 90% |
| kept posts above `evidence='assertion'` | **5/28 (18%)** | ≥ 50% |
| rejected posts routed `feed` | 11/114 | ≤ 15% (the precision side) |

The evidence row is the sleeper: the ranker's 40-point evidence weight is its
strongest signal and it fires on 18% of what humans keep, so `EVIDENCE_WEIGHT` is
near-inert on the posts that matter. `rank.py` already patched around this once for
yield posts with `RATE_RE` + `VENUES`; the registry generalises that fix — a
resolved `market` or `protocol` plus a quoted rate **is** a checkable claim.

---

## 6. Relations

### 6.1 Adopt the vocabulary that already exists

`references/output-schema.md` already defines a closed predicate vocabulary. Phase
1.5 **keeps those names** and extends them — renaming a checked-in contract would be
churn for nothing.

Existing, kept verbatim: `deploys_on` · `issues_token` · `acquired` ·
`invested_in` · `integrates_with` · `exploited` · `exploited_via` · `governs` ·
`listed_on` · `competes_with` · `employs` · `founded` · `depends_on` ·
`unlocks_on` · `offers_yield` · `verified_against` · `mentions` (fallback, sparing).

Added for the new types:

| predicate | subject → object | why |
|---|---|---|
| `pool_of` | market → protocol | a pool needs a home |
| `pair_of` | market → token \| stock | what the pool is made of |
| `wraps` | token → stock \| token | tokenised equities — story #4 exactly |
| `collateral_for` | token → market \| protocol | the yield lane's core mechanic |
| `speaks_for` | account → protocol \| company | first-party attribution |
| `operates` | company → protocol \| chain | Robinhood → Robinhood Chain |
| `controls` | wallet → company \| protocol \| person | flow attribution |
| `forked_from` | protocol → protocol | lineage |
| `at_risk_from`, `benefits_from`, `causes`, `contradicts` | any → any (asserted only) | the conclusions the graph currently cannot hold |

### 6.2 `edge_type_map` — validated, not suggested

Each `(subject.type, predicate, object.type)` triple is checked at write time
against a map in `lib/ontology.py`. An unmapped triple is **refused**. This is the
one idea taken wholesale from Graphiti, and it is what stops a typed graph filling
with `mentions` mush — which the existing schema doc already warns about
(*"If a relation only fits `mentions`, it is usually not worth an edge"*).

Two classes, and the distinction is enforced:

```
derivation IN ('rule','external')  -> may be born tier='derived'   (objective)
derivation IN ('agent','human')    -> MUST be born tier='machine'  (needs approval)
```

**Stays derived, never in `entity_edge`:** `covers` and `quotes` (from
`posts JOIN post_mention`), `follows` / `co_follows` (from `follows`). The existing
decision holds — a full sweep is ~2,600 follow edges against a few dozen
post-derived ones, and adding them would swamp the graph page. But for the brain
they are exported separately as weighted relatedness edges (§9), because co-follow
overlap is one of the strongest relatedness signals we own and 1,934 rows of it are
currently unread.

### 6.3 Bi-temporal, never deleted

`valid_from` / `valid_to` (when it was true in the world) are separate from
`observed_at` (when we learned it). A contradicting edge sets
`invalidated_by` / `invalidated_at` on the old row rather than replacing it.

Three payoffs, all of which the brain needs:

1. *"What did we believe about X on 2026-08-01?"* is a `WHERE` clause — and a cited
   answer that says "as of last Tuesday" needs it.
2. **The co-follow delta** — listed as open work in `CLAUDE.md`, and the earliest
   social signal we have — becomes a diff over `follows.captured_at`:
   *"3 of your yield accounts started following @X this week."* The data has been
   accumulating daily since the sweep started and nothing reads it.
3. A wrong approved edge is retracted with an audit trail instead of a `DELETE`,
   which keeps every previously cited answer explainable.

### 6.4 Edges carry weight and recency

For a *related* feed, an edge is not binary. Every edge carries `weight`
(co-occurrence count, follow overlap, or 1.0 for structural facts) and
`last_observed_at`, so traversal can rank neighbours instead of returning a set.

### 6.5 The gate, extended

Add `POST /api/relation` behind the **propose** token, and extend `/approve` and
`/reject` to accept `table: "entity_edge"` and `table: "entity"`. This closes the
gap named in `CLAUDE.md`: *"`relations` is empty and has no API route… a remote
reviewer cannot assert one."*

---

## 7. Trust tiers — what the approval gate becomes

Under the old frame the gate was a **visibility switch**: `proposed` was invisible,
`open` was published. If the brain drives what a user sees, withholding data from the
brain until a human reviews it defeats the whole design — the user asks, and we have
nothing.

So the gate becomes a **tier that travels with every fact**, and everything is
exported:

| `tier` | written by | brain should |
|---|---|---|
| `observed` | capture — the post itself, its text, metrics, screenshot | treat as ground truth; always citable |
| `derived` | deterministic rules — entity resolution, labels, chain inference, structural edges, DefiLlama metrics | treat as fact; cite the rule |
| `machine` | Phase 2's interpretation, agent-proposed entities and edges | **retrievable, but must be attributed as machine-inferred, and must never be cited as fact** |
| `approved` | a human approved it through `/approve` | promote above `machine` in ranking and citation |
| `rejected` | a human killed it | retain, down-weight, use as counter-evidence |

Nothing is hidden; everything is labelled. That keeps the honesty the gate existed
to protect while letting the brain answer questions about things no human has
reviewed yet. `rejected` is retained deliberately — finding (b).

---

## 8. Filtering

The query surface, for the operator (`alpha filter`), for Datasette faceting, and as
the chunk filter metadata the brain's hybrid retrieval needs.

| view | answers |
|---|---|
| `v_entity` | the registry, with alias count, mention count, first/last seen, tier |
| `v_post_entity` | post × resolved entity × type — the join everything else builds on |
| `v_slate` | the filterable candidate surface: post + entities + labels + route + evidence + tier + review state |
| `v_unresolved_mentions` | surface forms that resolved to nothing, by frequency — **the registry work queue** |
| `v_alias_ambiguous` | one form → several entities; needs a scoping rule |
| `v_label_coverage` | coverage **split by review decision**, so the 20/28 hole is on screen instead of in a probe script |

```bash
alpha filter --type protocol --chain Ethereum --label cat:yield \
             --since 24h --min-accounts 2 --evidence onchain --tier derived
```

Every dimension here also becomes a filter key on the exported chunks, because
hybrid retrieval is vector search **plus** a structured filter. A chunk that does not
carry `entity_ids` and `labels` can only be found by semantic similarity, and
"the user drives what they want to see" then collapses into fuzzy matching.

---

## 9. Aggregation

Not "top N for an analyst" any more — a **per-entity dossier that is always current
for every entity**, because the user might ask about anything.

| view | answers | replaces / unlocks |
|---|---|---|
| `v_entity_pulse` | per entity per window: mentions, distinct accounts, distinct *credible* accounts, velocity (24h vs 7d mean), first_seen, best evidence tier, top labels, tier mix | the core state of an entity |
| `v_entity_consensus` | entities named by ≥2 distinct accounts, canonicalised | `v_shared_subjects`, which counts strings today — so `$PENDLE` and `Pendle` never agree |
| `v_entity_new` | entities whose `first_seen` is inside the window | first-mention signal, unbuilt |
| `v_entity_metric_conflict` | same entity, same metric, same day: `source='post'` vs `source='defillama'`, with the gap | **falsification, mechanised** — below |
| `v_entity_cooccurrence` | entity pairs co-mentioned in ≥2 posts, with counts | **relatedness edges**, and where edges get *proposed* |
| `v_entity_neighbours` | for one entity: structural edges + co-occurrence + co-follow overlap + shared-label entities, merged and weighted | **the related feed's backbone** |
| `v_cofollow_delta` | seeds gained/lost per followed handle between the two latest sweeps | the open item in `CLAUDE.md` |
| `v_account_credibility` | keep-rate per account with a `MIN_SAMPLE` gate | moves `social.py`'s grade logic into SQL, where the rest of the read surface lives |
| `v_graph_edges` v2 | canonical `entity_id` endpoints, `derivation` and `tier` exposed | the graph stops keying on `'OPP:' \|\| title` |

`v_entity_neighbours` is the view the brain's "related" question resolves to, and it
is deliberately a **union of four different kinds of relatedness** — structural,
co-mention, social, and topical — each with its own weight, so the brain can prefer
one kind over another rather than receiving a flattened blob.

### Why `v_entity_metric_conflict` matters most

All four existing opportunities carry `verdict='inflated'`, and three of the six
stories are the same shape: *a number the poster quoted does not reconcile with the
public endpoint.* Story #1 is literally *"PAIR's headline metrics do not reconcile
with PAIR's own public endpoint."*

`entity_metric` stores a **claimed** metric (`source='post'`, `source_id=status_id`)
and an **observed** one (`source='defillama'`) on the same entity in the same table.
The single most productive analytical move in this repo becomes one query that runs
on every post — and `gap_pct` ships in the export, so the brain can cite the
discrepancy without recomputing it.

---

## 10. Concise summary — two layers, and they must not be confused

The user-visible answer is composed by the brain. What we owe it is summary text that
is *embeddable, citable and honestly tiered*. That is two different artifacts.

**a. Extractive summary — `tier=derived`, no model.** One per post. First sentence
plus the extracted numbers, entities and links, truncated to ~40 words. Cheap,
deterministic, reproducible, and safe to cite because it asserts nothing the post did
not say. This is the primary embedding text for a post chunk.

**b. Interpretive summary — `tier=machine`, this is Phase 2.** "What is this post
telling us." Stored as an `interpretation` record, linked to its post(s) and
entities, and **never emitted as a feed**. Field set adapted from the contract
already in `references/output-schema.md`, which was designed for exactly this:

```yaml
summary:         one line, the claim as the poster means it
why_it_matters:  the mechanism, not the mood
confidence:      low | medium | high      # in the CLAIM, not in the summary
actionability:   archive | watch | verify | act
verification:    what was checked, against what
falsifiers:      what would prove it wrong
entities:        [entity_id, ...]         # was [] on all 10 existing rows
tier:            machine
source_ids:      [status_id, ...]
```

Stories and opportunities do not disappear — they become **cluster-level
interpretations** with the same shape and the same `tier=machine`, which is exactly
what the user described: the system understands, and it is never shown as a feed.

**The hard rule:** an interpretation is a *separate file* from its post episode, so
the brain can retrieve and cite a fact without inheriting a machine opinion, and can
choose to surface the interpretation attributed as inference. Merging the two is the
mistake that would make every cited answer unauditable.

---

## 11. The embedding contract

We declare the chunks. The brain embeds them. Chunk boundaries are ours because we
know what a semantic unit is; guessing them at parse time wastes retrieval quality.

| chunk `kind` | one per | text | why it exists |
|---|---|---|---|
| `post` | post | extractive summary + full text | "what was said about X" |
| `entity` | entity | dossier: what it is, current state, key numbers | "what is X" |
| `claim` | extracted numeric claim | "`<entity>` `<metric>` = `<value>` as of `<date>`, per `<source>`" | makes "what's the APY on X" directly retrievable |
| `interpretation` | interpretation | summary + why_it_matters + falsifiers | "what does this mean", attributed |
| `account` | account | who they are, kind, lanes, credibility, what they cover | "who should I trust on X" |

Every chunk row in `chunks.jsonl` carries:

```json
{ "chunk_id": "sha256:…",            // content-hashed → stable, incremental re-embed
  "kind": "post",
  "source_path": "brain/posts/2026-09-05/2095618811689128021.md",
  "text": "…",
  "entity_ids": ["chain:robinhood-chain", "stock:spy"],
  "labels": ["cat:rwa", "topic:tokenised-equities"],
  "tier": "observed",
  "posted_at": "2026-09-05T12:03:00Z",
  "citation": { "status_id": "2095618811689128021",
                "url": "https://x.com/…/status/…",
                "handle": "@tokenterminal",
                "account_kind": "bot",
                "shot": "/shots/<run_id>/screenshots/…png" } }
```

`chunk_id` being a content hash is what makes re-sync cheap: unchanged chunks are
not re-embedded. Text expansion beyond ~1,000 tokens (expanded threads) splits on
paragraph, and the parts share `entity_ids` and `citation`.

---

## 12. The export — layout, schema, manifest

```
vault/brain/                            # generated whole on every build; git-syncable
  MANIFEST.json                         # contract_version, generated_at, counts, per-file hashes
  contract/
    schema.json                         # JSON Schema for every frontmatter shape
    ontology.md                         # types, subtypes, predicates, edge_type_map
    labels.md                           # label vocabulary + routes + weights
  entities/<type>/<slug>.md             # dossier per entity
  accounts/<handle>.md                  # kind, roles, lanes, languages, credibility, covers
  posts/<yyyy-mm-dd>/<status_id>.md     # episode per post — ALL captured, tier + decision attached
  interpretations/<id>.md               # Phase 2's read, tier=machine
  edges.jsonl                           # bi-temporal typed edges, weighted
  relatedness.jsonl                     # co-occurrence + co-follow overlap, weighted
  chunks.jsonl                          # embedding units (§11)
  coverage.md                           # what we do NOT know (§13)
```

Four properties this layout is chosen for:

1. **Idempotent.** Regenerated whole from `index.db` on every `alpha index build`, so
   it can never drift the way `vault/wiki/` did — finding (g).
2. **Incremental to sync.** `MANIFEST.json` carries a hash per file, so
   "Sync and parse" touches only what changed, and only changed chunks get re-embedded.
3. **Contract-first.** `contract/schema.json` ships *with* the data and is versioned,
   so the brain validates on parse and fails loudly instead of guessing. A breaking
   change bumps `contract_version` and the brain can refuse the sync.
4. **Self-describing.** `ontology.md` and `labels.md` are generated from the same
   source as the validator, so the vocabulary the brain traverses can never disagree
   with the vocabulary we wrote.

```bash
alpha brain export                 # regenerate vault/brain/ from index.db
alpha brain validate               # every file against contract/schema.json
alpha brain diff                   # what changed since the last export — sync preview
```

---

## 13. Coverage and gaps — recording absence

The brain does **"Synthesis and gap analysis"**, and it can only report a gap it can
see. Absence is therefore a first-class output, emitted to `coverage.md` and as rows:

| gap | what it tells the brain |
|---|---|
| `v_unresolved_mentions` | "3 accounts mentioned `@drippyfinance` and we have no entity for it" — a *known unknown*, not silence |
| `v_alias_ambiguous` | "`$PAIR` is ambiguous here; we did not guess" |
| entities with no `entity_metric` | "we have never checked this claim against an external source" |
| entities with no edges | isolated node — nothing relatable yet |
| `v_follow_coverage` | roster accounts never swept, never-crawled first (already exists) |
| capture windows with no run | *"we were blind between 03:10 and 05:40Z"* — from `capture.log`, so a thin answer is explained rather than looking like a quiet market |
| labels with zero rules | vocabulary declared but unreachable |
| `review` reasons on rejects | why we did not treat something as signal — the counter-evidence corpus |

The last two matter most for honesty: *"I don't have data on that"* and *"I had data
and judged it weak, here is why"* are completely different answers, and only the
second one is worth anything to a user.

---

## 14. Schema

```mermaid
erDiagram
    posts ||--o{ post_mention : "mentions"
    posts ||--o{ post_label : "labelled"
    posts ||--|| review : "decided"
    posts ||--o{ interpretation : "interpreted by"
    posts ||--o{ chunk : "embedded as"

    entity ||--o{ entity_alias : "known as"
    entity ||--o{ entity_link : "external id"
    entity ||--o{ entity_metric : "observed"
    entity ||--o{ post_mention : "resolved to"
    entity ||--o| account_profile : "if account"
    entity ||--o{ entity_edge : "subject"
    entity ||--o{ entity_edge : "object"
    entity ||--o{ relatedness : "neighbour"
    entity ||--o| entity : "merged_into"
    entity }o--o{ interpretation : "about"

    entity_edge ||--o| entity_edge : "invalidated_by"
    label ||--o{ post_label : "applied"
    label ||--o| label : "parent"
    accounts ||--o{ follows : "seed"

    entity {
        TEXT entity_id PK "type:slug — the citation key"
        TEXT type "account|person|protocol|token|chain|stock|company|market|wallet"
        TEXT subtype
        TEXT canonical_name
        TEXT display_name
        TEXT summary "extractive, embeddable"
        TEXT tier "observed|derived|machine|approved|rejected"
        TEXT status "active|merged|dead"
        TEXT merged_into FK
        TEXT provenance "curated|rule|external|agent"
        TEXT source_ids "JSON status_id[]"
        TEXT first_seen
        TEXT last_seen
    }
    entity_alias {
        TEXT alias_kind PK "ticker|handle|name|address|slug|symbol"
        TEXT alias_norm PK "folded lookup key"
        TEXT scope PK "chain | exchange | null"
        TEXT entity_id PK "inside the PK: ambiguity is representable"
        TEXT alias "surface form as seen"
        INTEGER is_primary
        TEXT provenance
    }
    entity_link {
        TEXT entity_id FK
        TEXT registry "defillama|coingecko|x|website|explorer|dune"
        TEXT ext_id
        TEXT url
        TEXT checked_at
    }
    account_profile {
        TEXT entity_id PK
        TEXT account_kind "human|org|bot|unknown"
        TEXT speaks_for FK "org/bot -> protocol|company"
        TEXT roles "JSON first_party|analyst|investor|trader|media|promo"
        TEXT lanes "JSON = today's signal_type"
        TEXT languages "JSON, measured not assumed"
        INTEGER in_roster
        INTEGER tier_num
    }
    post_mention {
        TEXT status_id PK
        TEXT mention_form PK "surface string as posted"
        TEXT form_kind PK "ticker|handle|name|address|url"
        TEXT entity_id FK "NULL = unresolved, on purpose"
        TEXT resolution "exact|scoped|context|ambiguous|unresolved"
        TEXT role "subject|venue|counterparty|mentioned"
        REAL salience
        TEXT resolver "which rule fired"
    }
    entity_edge {
        INTEGER edge_id PK
        TEXT subject_id FK
        TEXT predicate "closed vocab, validated vs edge_type_map"
        TEXT object_id FK
        REAL weight
        TEXT valid_from "when TRUE in the world"
        TEXT valid_to
        TEXT observed_at "when WE learned it"
        TEXT last_observed_at
        INTEGER invalidated_by FK
        TEXT invalidated_at
        TEXT derivation "rule|external|agent|human"
        TEXT tier
        TEXT confidence
        TEXT source_ids
        TEXT source_url
        TEXT note
    }
    relatedness {
        TEXT a_id PK
        TEXT b_id PK
        TEXT kind PK "cooccurrence|cofollow|shared_label|temporal"
        REAL weight
        INTEGER observations
        TEXT last_observed_at
    }
    entity_metric {
        TEXT entity_id PK
        TEXT metric PK "tvl_usd|apy|apy_base|apy_reward|price_usd|supply|volume_24h"
        TEXT scope PK "pool id / chain"
        TEXT observed_at PK
        TEXT source PK "defillama|post|manual"
        REAL value
        TEXT unit
        TEXT source_id "status_id when source=post"
        TEXT source_url
    }
    label {
        TEXT label_id PK "cat:yield | topic:pt-looping | flag:promo"
        TEXT kind "category|topic|lane|flag"
        TEXT name
        TEXT parent_id FK
        REAL weight
        TEXT route "feed|context|suppress"
        TEXT description
    }
    post_label {
        TEXT status_id PK
        TEXT label_id PK
        TEXT source PK "rule|agent|human"
        REAL confidence
        TEXT matched_on "the pattern that fired"
    }
    interpretation {
        INTEGER id PK
        TEXT scope "post|cluster"
        TEXT summary
        TEXT why_it_matters
        TEXT confidence "in the CLAIM"
        TEXT actionability "archive|watch|verify|act"
        TEXT verification
        TEXT falsifiers
        TEXT tier "machine until approved"
        TEXT source_ids
        TEXT entity_ids
        TEXT created_at
    }
    chunk {
        TEXT chunk_id PK "sha256 of text — stable, incremental re-embed"
        TEXT kind "post|entity|claim|interpretation|account"
        TEXT source_path
        TEXT text
        TEXT entity_ids
        TEXT labels
        TEXT tier
        TEXT posted_at
        TEXT citation "status_id + url + handle + shot"
    }
    posts {
        TEXT status_id PK
        TEXT handle
        TEXT text
        TEXT posted_at
        TEXT evidence
        TEXT summary_extractive
        REAL rank "capture triage only, not delivery"
        TEXT run_id
    }
    review {
        TEXT status_id PK
        TEXT decision "keep|reject|later"
        INTEGER relevance
        TEXT reason "the counter-evidence corpus"
    }
    accounts {
        TEXT handle PK
        INTEGER tier
        TEXT signal_type
        TEXT last_ok
    }
    follows {
        TEXT seed PK
        TEXT handle PK
        TEXT kind PK
        TEXT captured_at "append-only -> the delta is a diff"
    }
```

`interpretation` replaces the `stories` / `opportunities` pair as the general shape
(scope `post` or `cluster`); the existing tables become views over it so the four
opportunities and six stories carry forward. `entity_ids` on it is the fix for
finding (a) — it was `[]` on all ten existing rows.

### Layers, and what survives `--rebuild`

```mermaid
flowchart TB
    subgraph S["SOURCE OF TRUTH — append-only flat files"]
        RAW["vault/raw/*.jsonl · captured posts"]
        FOL["vault/graph/follows.jsonl · append-only + captured_at"]
        REG["vault/entities/registry.jsonl · approved entities"]
        EDG["vault/entities/edges.jsonl · approved edges, replayable"]
        INT["vault/entities/interpretations.jsonl · Phase 2 output"]
        CFG["config/entities.yaml · hand-curated seeds"]
        LLAMA["vault/cache/llama-pools.json"]
    end

    subgraph D["DERIVED — dropped and rebuilt every index build"]
        DB[("index.db · tables + ~25 views")]
    end

    subgraph X["EXPORT — regenerated whole, never hand-edited"]
        BRAIN["vault/brain/ · markdown + edges + chunks + manifest"]
    end

    RAW --> DB
    FOL --> DB
    REG --> DB
    EDG --> DB
    INT --> DB
    CFG --> DB
    LLAMA --> DB
    DB --> BRAIN
    DB --> DS["Datasette · operator read surface"]
    BRAIN -->|git sync| BE["brain engine"]
```

**The registry is judgment but still file-sourced.** That is the important call and
it preserves the invariant exactly — *`vault/raw/*.jsonl` is the source of truth;
`index.db` is derived and safe to delete.* Approved entities, edges and
interpretations are appended to `vault/entities/*.jsonl` with provenance, and
`index build` replays them. So:

- `--rebuild` stays safe, with no growing list of tables to preserve by hand.
- Schema changes are **free** — drop, change the DDL, rebuild. Which is why the
  tables above use explicit typed columns rather than an EAV bag.
- Bi-temporal replay is literally reading `edges.jsonl` in `observed_at` order.
- `git` diffs the ontology, exactly as `CURATED` in `select_accounts.py` is the
  durable home for roster choices while `accounts.yaml` is generated.

---

## 15. Tools

```bash
# registry
alpha entity sync                  # rebuild registry: config/entities.yaml + roster
                                   # + defillama protocols/pools + v_cofollows
alpha entity resolve [--explain]   # fill post_mention. deterministic, idempotent
alpha entity show protocol:pendle  # aliases, edges, metrics, neighbours, posts
alpha entity unresolved --top 30   # the work queue
alpha entity propose --unresolved  # THE ONE model step -> tier='machine'
alpha entity merge token:pair token:pair-v2   # alias-preserving, never a delete

# labels
alpha label run [--explain]
alpha label coverage
alpha label eval                   # the §5.4 table, against the 142 review decisions

# relations
alpha relate propose --from-cooccurrence --min-posts 2
alpha relate list --subject protocol:pendle --as-of 2026-08-01
alpha relate invalidate <edge_id> --because <edge_id>
alpha relate neighbours chain:robinhood-chain --top 20   # the related feed, locally

# filtering
alpha filter --type protocol --label cat:yield --since 24h --min-accounts 2

# the handoff
alpha brain export | validate | diff
```

New API routes, all behind the **propose** token (approve stays admin-only):

```
POST /api/relation        {subject_id, predicate, object_id, source_ids, valid_from, …}
POST /api/entity          {type, canonical_name, aliases[], source_ids, …}
POST /api/label           {status_id, label_id, confidence, matched_on}
POST /api/interpretation  {scope, summary, why_it_matters, confidence, entity_ids, source_ids, …}
POST /api/approve         {table: "entity_edge"|"entity"|"interpretation", id}
```

Phase 1.5 runs **inside `alpha index build`** — the seam that already runs `classify`
and `rank` for rows that lack them. Deterministic, no network beyond the existing
DefiLlama cache, no model. The crawl stays model-free; `entity propose` and the
Phase 2 interpretation pass are separate, deliberate, invoked steps.

---

## 16. Build order

Each step is independently useful and shippable, and none of them touch the capture
path.

| # | step | unlocks | check it worked |
|---|---|---|---|
| 1 | `lib/ontology.py` + `config/entities.yaml`, seeded from `CURATED`, the roster, chains, and the ~40 protocols/companies visible in the current 165 posts. Reconcile with `references/output-schema.md` | identity + a validated vocabulary | `alpha entity show protocol:pendle` returns story #5's posts |
| 2 | `lib/entity.py` resolver → `post_mention`, `v_unresolved_mentions`, `v_alias_ambiguous` | aggregation and stable embedding keys | posts with ≥1 entity: **all posts ≥90%**, kept **71% → ≥95%** |
| 3 | `lib/label.py` + the §5.3 vocabulary + `route` + `alpha label eval` | routing, and honest coverage | kept posts with ≥1 category **29% → ≥85%**; zero posts with no label at all |
| 4 | extractive summaries + `entity_metric` (DefiLlama + post-claimed) + `v_entity_metric_conflict` | citable summary text, falsification without a human | reproduces story #1's finding from a query alone |
| 5 | `entity_edge` + `relatedness` + `v_entity_neighbours` + `v_cofollow_delta` + `/api/relation` | **the related feed**, and the graph shows conclusions | `relations` stops being 0; co-follow delta produces its first "3 seeds started following @X" |
| 6 | `alpha brain export` + `contract/schema.json` + `MANIFEST.json` + `alpha brain validate` | the handoff | brain owner syncs `vault/brain/` and parses it with no questions asked |
| 7 | `interpretation` table + Phase 2 pass writing `tier=machine`; `stories`/`opportunities` become views over it | machine understanding, attributed | an interpretation retrievable and correctly attributed as inference |

Steps 1–3 pay immediately and are prerequisites for everything else. **Step 6 is the
one to align on with the brain owner before building 1–5**, because the contract is
the interface and it is cheaper to agree on it now than to re-emit later.

---

## 17. Decisions to confirm

1. **`account_kind = human | org | bot`?** (§4.2) — or did "3 account types" mean the
   `first-party | analyst | investor` credibility lanes? Recommendation:
   `human|org|bot` single-valued, credibility lanes as multi-valued `roles`.
2. **`stock` as its own type**, not a `token` subtype. Recommended: ticker collisions
   need exchange scoping that tokens do not have, and a tokenised equity is
   genuinely both — modelled as `token:xspy --wraps--> stock:spy`, which is exactly
   story #4.
3. **Export format: markdown + JSONL, or a Postgres dump?** The diagram says
   "Markdown brain repos", and PGLite as the default implies self-contained and
   modest, so markdown is the assumption here. Worth one question to the brain
   owner — if they would rather receive Postgres COPY files, the schema in §14
   transfers unchanged and only the emitter changes.
4. **Who embeds?** Assumed: we declare chunks, they embed (their embedder, their
   pgvector). If they would rather receive vectors, we need a model choice and a
   dimension pinned in `contract_version`, because a changed embedder invalidates
   every stored vector.
5. **Does `interpretation` subsume `stories`/`opportunities`, or sit beside them?**
   Recommended: subsume, with the old tables as views — one shape for the brain, and
   the 10 existing rows carry forward.
6. **CJK rules.** Three roster accounts post in Chinese and no rule in the repo can
   fire on them. Cheapest fix is entity-first labeling (tickers, `@handles` and
   addresses are language-neutral, and the registry makes `Pendle` matchable in any
   script) plus `flag:non-english` so the miss is visible. Full CJK keyword rules are
   a bigger job.
7. **Keep `entities` as a compatibility view** over `post_mention` for one release, so
   `v_graph_edges`, `v_mentions` and `v_shared_subjects` keep working, then cut it.
