# alpha-radar

Turn X (Twitter) crypto chatter into a compounding markdown wiki. Capture from a
real logged-in browser, classify and rank deterministically, check every claimed
number against live chain data, then write per-post notes, entity pages and a
social graph that gets better at picking sources each run.

Built on the [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
pattern — the notes are an immutable sources layer, the wiki above them is
rewritten every ingest.

## Division of labour

The point of this repo's structure: **everything reproducible is a tool,
everything judgmental is a skill.**

| Stage | What | Where | Deterministic |
|---|---|---|---|
| 1 | Decide what to search, follow a lead | `skills/x-alpha-capture` | no — model |
| 2 | Search + extract + screenshot | `lib/search_capture.py`, `lib/extract.js` | yes |
| 3 | Pre-filter score | `lib/score.py` | yes |
| 4 | Categories, entities, evidence tier, USD scale | `lib/classify.py` | yes |
| 5 | Rank: evidence · yield · actionability | `lib/rank.py` | yes |
| 6 | Falsify a rate against chain data | `lib/defillama.py` | yes |
| 7 | **Is it real? Why does it matter?** | `skills/x-alpha-capture` | no — model |
| 8 | Note + entity pages + social graph | `lib/vault.py`, `lib/social.py` | yes |
| 9 | Round-two + counter queries | `lib/expand.py` | yes |

Judgment sits at exactly two points — **what to look at** and **what it means**.
Everything between them is a rule you can read, test and tune, so the same post
always classifies the same way and the graph's provenance is worth something.

## Architecture

Five steps and two loops. The loops are the part that matters — they are why the
system gets better each run instead of just producing another report.

```mermaid
flowchart TB
    A["<b>Sources</b><br/>who we read and what we search for"]
    B["<b>Capture</b><br/>read posts from a real logged-in browser"]
    C["<b>Filter</b><br/>rules only — category, evidence, ranking<br/><i>same post, same answer, every run</i>"]
    D["<b>Check</b><br/>test any claimed number against live chain data"]
    E{{"<b>Judge</b><br/>is it real? what changes because of it?"}}
    F["<b>Keep</b><br/>a note, its sources, and a confidence"]
    G["<b>Reject</b><br/>always with a reason"]
    H["<b>Vault + graph</b><br/>what we know, and who to trust"]

    A --> B --> C --> E
    D --> E
    E -->|worth it| F --> H
    E -->|not| G --> H

    H -.->|"<b>loop 1</b> — chase what we just found,<br/>and look for the case against it"| B
    H -.->|"<b>loop 2</b> — sources that keep being<br/>right get promoted"| A

    classDef judge fill:#4a2d5d,stroke:#9b6dc7,color:#fff
    classDef store fill:#0b5d3b,stroke:#0f8a58,color:#fff
    class E judge
    class H store
```

**Judgment happens at exactly two points** — choosing what to look at, and
deciding what it means. Everything in between is a rule you can read and test,
which is what makes the stored provenance worth anything.

**Loop 1 — go deeper.** The first pass surfaces *names*; the second surfaces the
thing worth knowing. Every protocol, ticker and handle a run captures becomes a
query for the next pass, plus a deliberate search for who is arguing against it.

**Loop 2 — the sources compound.** Keeping and rejecting are both recorded, so
an account's hit rate is measured rather than assumed. Consistently good sources
get promoted into the curated set; consistently bad ones get dropped. This is the
difference between a digest and a system.

Which file does what is in the table above, and `references/two-paths.md` covers
how the skill and the tools divide the work.

## Quick start

**Start with the skill.** `skills/x-alpha-capture` is the entry point for a capture
run — it drives the browser, decides what to search next, and calls the tools below
for everything reproducible. See `references/two-paths.md` for the division of work.

The tools, run directly:

```bash
python3 -m venv .venv && .venv/bin/pip install pyyaml playwright   # PEP 668: no system pip
./bin/alpha yield ceiling                    # the yield frontier — no X needed
./bin/alpha triage --tier 1                  # capture + classify + rank
./bin/alpha expand discover < vault/posts.jsonl   # round-two queries
./bin/alpha expand counter  < vault/posts.jsonl   # the adversarial sweep
./bin/alpha status
```

`triage` writes no notes. It prints a ranked shortlist; the skill judges it and
writes the vault. `bin/alpha` prefers `.venv/bin/python` when it exists.

## Layout

```
bin/alpha               single entry point; everything else is a library
config/queries.yaml     the search queries — matters more than scoring weights
config/                 (canaries live here too: queries engineered to be rejected)
lib/extract.js          shared DOM extraction, injected by every browser path
lib/score.py            cheap pre-filter
lib/classify.py         deterministic categories + entity/metadata extraction
lib/rank.py             deterministic ranking, fully explainable
lib/defillama.py        DefiLlama yields: ceiling + scan + verify a claimed APY
lib/expand.py           round-two queries + the counter-signal sweep
lib/vault.py            note writer + ledger + relations
lib/social.py           social graph map + account pages
lib/follow_graph.py     follow-list crawl + co-following analysis
skills/x-alpha-capture/ the entry point — drives a run, calls everything above
skills/alpha-capture/   collection skill
skills/alpha-classify/  judgment skill
references/two-paths.md how the skill and the tools divide the work
references/             selectors, schema, rubric, wiki layer, scheduling
vault/                  output (gitignored except notes)
```

## What live testing established

Two live runs against real x.com, logged in.

**Run 1 — 2026-09-04, selectors and the home timeline:**

- **All 11 `data-testid` selectors match.** No drift. Counts parse from
  `aria-label` (`"557 Likes. Like"` → `557`), confirmed against a screenshot.
- **`bookmark` has no count on feed view** — the label is just `"Bookmark"`, so
  bookmarks are always `null` there. Working as intended, not a bug.
- **The home timeline is the wrong source.** Five posts, scores 12-24, zero
  crypto. Every one scored only on media + velocity + verified.

**Run 2 — 2026-09-04, 9 event queries + 6 yield queries, 88 posts:**

- **Keyword queries without a crypto anchor are ~90% noise, and no scorer can
  fix it.** `incident-language` returned 12 posts and **zero** were crypto:
  "under investigation" matched a Belichick/UNC probe, a US strike in Iran and a
  murder-suicide; "is now live" matched a podcast and a mobile game. The noise is
  on-topic *for the word*. Every tier-1 query now carries a term with no meaning
  outside crypto, in a required clause rather than an OR.
- **`evidence=onchain` is gameable by a token CA.** The top-ranked post of run 2
  was a memecoin promo scoring 82 purely because it contained a contract address.
  A scanner link proves a transaction exists, not that it means anything.
- **Tier 3 (curated authors) was the only clean tier — 11/11 on-topic.** This is
  the argument for growing the author set from the follow graph rather than
  writing more keyword queries.
- **The yield tier holds up.** ~85% on-topic against ~10% for the event tier,
  because APY / TVL / defillama are crypto-only tokens.
- **Ranking separates cleanly** once evidence is modelled per domain. A `$14.2m`
  exploit post with a contract address ranked **129**; a Premier League clip with
  40× the engagement ranked **−8**.

**The identity is a bigger lever than any query.** Run 2 executed as a burner
account with 0 following and 0 followers, which means no home feed, no lists and
no bookmarks — the three highest-quality surfaces on X — and no personalisation
on search. Log in as a real account before concluding anything about ceiling.

## The social graph — how the source set compounds

The strongest finding across both live runs: **who you read beats what you
search for.** Tier 3 (curated authors) scored 11/11 on-topic while the keyword
tiers ran around 10%. So the real product of a run is not the digest — it is a
better source list for the next one.

Two independent mechanisms feed it, and they are deliberately kept separate:
one finds *candidates*, the other decides whether they *earned* a slot.

```mermaid
flowchart TB
    subgraph find["① Finding who might be worth reading"]
        direction TB
        S["accounts you already trust"] --> F["crawl who THEY follow"]
        F --> O["<b>followed by many of them</b><br/><i>a standing endorsement, not a mention</i>"]
    end

    subgraph earn["② Deciding who earned a slot"]
        direction TB
        K["posts we kept"] --> R["hit rate"]
        X["posts we rejected<br/><i>each with a reason</i>"] --> R
        R --> B{"enough<br/>samples yet?"}
        B -->|no| U["untested<br/><i>the rate is noise</i>"]
        B -->|yes| BAND["high · medium · low"]
    end

    O --> SET["<b>the curated source set</b>"]
    BAND --> SET
    SET -.->|"next run reads better sources"| K

    classDef good fill:#0b5d3b,stroke:#0f8a58,color:#fff
    classDef neutral fill:#333,stroke:#666,color:#ccc
    class SET good
    class U neutral
```

**Why co-following and not mentions.** A mention is noisy — people mention
scammers, critics and jokes. Following is a standing, deliberate endorsement, and
co-following is stronger still: an account followed by 8 of 10 trusted seeds is
almost certainly worth reading before anyone has read a single post of theirs.
Mentions still feed the *discovered* list, but weighted by the credibility of
whoever pointed, so a nod from a high-band account outweighs three from an
untested one.

**Why credibility must be earned.** Nothing here uses follower count or a
checkmark. A band comes from the keep rate against the reject log, which is the
only reason `--reject` demands a real reason: `"price/hype, no mechanism"` tunes
the ranker later, `"not relevant"` is worthless. Below four captures an account
stays `untested`, because a keep rate over two posts is noise.

**Read the graph for echo, not just for names.** A cluster that only points
inward is one source with several accounts, not independent confirmation — treat
two posts from a tight cluster as one. Thick `amplifies` edges in
`wiki/social-graph.md` are what expose that.

One result worth keeping in mind: **@hasufl and @sassal0x surfaced independently
in both an agent-driven capture-list and the `follows analyze` co-following
computation**, which share no inputs. Agreement between two methods that cannot
see each other is the strongest endorsement this project can produce.

## Yield

Yield hunting has a deterministic half that never touches X:

```bash
./bin/alpha yield scan --stable --min-tvl 10000000 --min-organic 0.6
./bin/alpha yield verify --rate 9 --venue morpho
```

`lib/defillama.py` reads DefiLlama's free, keyless yields API (~17k pools) and
exposes the one field that decides whether a rate is worth anything: `apyBase`
(organic, from fees) split from `apyReward` (emissions, which stop). Coverage is
92% on `apyBase`, 100% on `apyMean30d`.

This turns "is this real?" from a judgment call into a lookup, and it caught
three claims in run 2:

| Claim | Chain data |
|---|---|
| "Almost 10% on USDC" (Sui/Current) | 9.24% — but `apyBase` 1.85%, `apyReward` 7.39%. **80% emissions.** |
| "9% APY, 0 incentives" (Feather/MegaETH) | No indexed pool. Nearest is Aave v3 USDM at 6.36% on $0.45m TVL. |
| saturn_credit (Monad + Pendle) | **Confirmed** — 14.95% on $77.2m, 100% organic, stability 0.87 |

The Saturn case is the one worth understanding: a social claim and
`alpha yield scan`, which never saw the post, independently converged on the same
pool. The two paths share no inputs, so agreement between them is the strongest
signal this pipeline can produce.

## How a high-quality post is found

Quality is not one filter. It is six gates in a fixed order, and **the earliest
gate does the most work** — by the time a post reaches the ranker, most of the
damage is already done.

```mermaid
flowchart TB
    G1["<b>① The query</b><br/>must contain a word that only means<br/>something in crypto"]
    G2["<b>② The source</b><br/>a trusted author beats any keyword"]
    G3["<b>③ Evidence</b><br/>can someone else check this?"]
    G4["<b>④ Actionability</b><br/>could a reader act on it<br/>without opening X?"]
    G5["<b>⑤ The number</b><br/>does the chain data agree?"]
    G6["<b>⑥ The other side</b><br/>who is arguing against it?"]
    J{{"<b>Judgment</b><br/>keep it, or reject it with a reason"}}

    G1 --> G2 --> G3 --> G4 --> G5 --> G6 --> J

    classDef gate fill:#1f3a5d,stroke:#3d7ab8,color:#fff
    classDef judge fill:#4a2d5d,stroke:#9b6dc7,color:#fff
    class G1,G2,G3,G4,G5,G6 gate
    class J judge
```

**① The query is the filter.** The single most expensive lesson of the live
runs: `incident-language` returned 12 posts and *zero* were crypto, because
"under investigation" is on-topic for a college-football probe and a strike in
Iran. **No downstream scorer can fix this** — the noise is on-topic for the
word. Every query now carries a term with no meaning outside crypto (`onchain`,
`TVL`, `APY`, a scanner domain, a chain, a `$TICKER`) in a required clause, never
an OR. The yield tier runs ~85% on-topic against the event tier's ~10% purely
because `APY` and `defillama` are crypto-only tokens.

**② Source beats keyword.** Tier 3 scored 11/11. Cap `from:` at 5 per query —
a 14-account OR query returned four posts from one account — and split by signal
type so each group carries its own `min_faves`.

**③ Evidence is modelled per domain, because "checkable" differs.** For an
event it is a contract address or a scanner link. For a *yield* claim it is a
quoted rate plus a named venue, since a rate is verifiable on DefiLlama in
seconds without any address. Getting this wrong ranked a memecoin promo at 82 on
the strength of a token CA alone — a scanner link proves a transaction exists,
not that it means anything.

**④ Actionability — the bar the ranker was missing.** *Could a reader act on
this without opening X?* `rank.py` scores enumerated steps, mechanism verbs,
named tools, a stated level or fee tier, and — the strongest single marker —
**a post stating its own downside**. This is why a methodology post ranks at all:
it carries no contract address and no dollar figure, so every other signal read
it as zero. A truncated post *gains* points rather than losing them, because a
fragment is unread, not thin: open the permalink before judging it.

**⑤ Falsify the number.** Never ship an APR on a tweet's authority, and **never
quote an APY without the TVL floor it holds at** — 14.95% organic is ordinary at
≥$10m and does not exist at ≥$200m, where the ceiling is 7.04%. Two capture runs
reached opposite-sounding conclusions on the same day purely by using different
floors. Split `apyBase` from `apyReward`: "almost 10% on USDC" was 9.24% with
7.39pp of it emissions, so the organic rate was 1.85%.

**⑥ Sweep for the case against.** Searching only for confirmation is how a run
talks itself into a narrative. The highest-value find of the 2026-09-04 runs was
a counter-signal: a Uniswap hook blocking other LPs plus a wash-trading bot,
making posted "fees generated" self-paid — which invalidates every APR derived
from fee revenue on that chain.

### The ranking is explainable line by line

Rank sets reading order, not merit. `rank_reasons` shows every component:

```
+40 evidence=onchain
+35 primary category=exploit
+22 quoted rate 14.95% at saturn
+18 3 enumerated steps — a procedure, not a take
 +9 states its own downside
 -12 sentiment filler, no mechanism
```

If a rank came entirely from recency and velocity, that is a post with no
content signal — the ranker cannot tell you that, but the reasons can. Two
failure modes stay live: **high rank, no substance** (evidence fires on any
40-hex string) and **low rank, real signal** (a first-party account announcing
its own deploy reads as `evidence=assertion`). Read the reasons, then decide.

### Why the reject log is load-bearing

Rejects are not deletions, they are the calibration set. The keep rate computed
against them is the only credibility signal in the graph that is actually
earned, and a reject reason like `"promo — presale receipt; a solscan tx proves
a transfer happened, not that it means anything"` is what tunes the next run. If
a batch keeps more than about half of what ranked above threshold, the bar has
drifted — run the canary queries in `config/queries.yaml`, which are engineered
to be rejected.

## Scheduling

Only the tool path is schedulable — a skill-driven run needs a model composing
each step. See `references/scheduling.md`. Short version: schedule capture only,
drain the queue in batches, and a curated 30-account list at 4x/day beats the
home timeline every 5 minutes.

`./bin/alpha yield ceiling` and `yield scan` never touch X at all, so they are
safe to schedule at any cadence.

## Caveats

Automated collection is against X's ToS. Pacing defaults, jitter and session
caps keep this in personal-research territory; the paid X API is the supported
path for volume. Exit code 3 auto-disables on a challenge — do not retry past
it.

**Check which account you are.** An account following 0 people has no home feed,
no Lists and no bookmarks, and gets no search personalisation. A run on a burner
will look like a quiet market when it is really a blind one.

## Using this with Claude Code

Skills live in `skills/`, symlinked to `.claude/skills/` so Claude Code
auto-discovers them in this repo. **`x-alpha-capture` is the entry point** —
ask for alpha, signals, farms or yield and it drives the run.

```bash
./bin/alpha status          # confirm paths
./bin/alpha yield ceiling   # works with no browser at all
```

`skills/` is the source of truth — edit there, not in `.claude/`.

Note there is exactly **one** copy of every piece of logic. `lib/extract.js` is
the only DOM extraction in the project, injected by every browser path. If you
find a second copy of a selector anywhere, delete it: two copies drift, and a
stale selector fails silently on a schedule.
