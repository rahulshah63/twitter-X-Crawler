---
name: alpha-classify
description: Judge classified-and-ranked crypto post candidates and write vault notes. Use after `alpha triage` has produced a ranked shortlist, or whenever the user asks to review the alpha queue, drain candidates, decide what to keep, or write up captured X/Twitter posts. This is the judgment stage — the deterministic tools have already assigned categories, evidence tier, entities and rank; this decides what is real and why it matters.
---

# Alpha classify

The tools have done everything reproducible. `lib/classify.py` assigned
categories, evidence tier, chains, tokens, contracts and USD magnitude.
`lib/rank.py` ordered them. **None of that decided anything** — a post can rank
120 and still be worthless, and the reject log is what keeps the ranker honest.

Your job is the part a rule cannot do: is this real, what changes because of it,
and what would prove it wrong.

## Read the ranking, then ignore it

Rank tells you reading order. It does not confer merit. Two failure modes:

- **High rank, no substance.** `evidence=onchain` fires on any 40-hex string. A
  post can name a contract and say nothing about it.
- **Low rank, real signal.** `evidence=assertion` on a first-party account
  announcing their own deploy is a keeper the ranker underrates, because it has
  no way to know who is first-party.

Check `rank_reasons` — it lists every component. If the rank came entirely from
recency and velocity, that is a post with no content signal.

## The bar

Keep it only if it does one of these. Full detail in
`references/analysis-rubric.md`:

1. **Verifiable event** — dated, with a primary source
2. **Onchain evidence** — checkable independently
3. **Falsifiable claim** from someone first-party to the subject
4. **Early narrative** with an actual mechanism, not a mood

Reject price commentary without a mechanism, threads promising threads,
screenshots of other posts, and anything already covered by a note in this run.

## Always look at the screenshot

Screenshots are element-bounded — one `<article>`, nothing bleeding in. Open it.
Text extraction misses the quoted post (often the actual news), chart values,
thread shape, and reply-context showing a post is a correction.

## Writing the note

```bash
cat analyzed.json | ./bin/alpha note
```

Merge the classified candidate with your judgment fields: `signal_type`,
`summary`, `why_it_matters`, `confidence`, `actionability`, `relations`,
`verification`, `falsifiers`. Schema in `references/output-schema.md`.

Trust the tool output for `entities` — it is deterministic and reproducible.
Correct it only where it is wrong, and add `protocols`/`orgs`, which the
classifier leaves empty because it has no registry.

`confidence` describes the claim, not your summary of it. `low` on a real rumor
beats `high` on something the note cannot support — every relation you emit
becomes a graph edge, and over-confident edges are worse than no graph.

## Rejects are data

```bash
cat post.json | ./bin/alpha note --reject   # needs reject_reason
```

Write a real reason. `"price/hype, no mechanism"` tunes the ranker later;
`"not relevant"` is worthless. The keep rate computed from this log is the only
credibility signal in the social graph that is actually earned.

## After the batch

```bash
./bin/alpha graph      # rebuild social-graph.md + account pages
```

Then update entity pages, flag contradictions rather than overwriting older
claims, and append to `vault/wiki/log.md`. See `references/wiki-layer.md`.

## Calibration

If a batch keeps more than ~half of what ranked above threshold, the bar has
drifted. Run the canary queries in `config/queries.yaml` — they are engineered
to be rejected. If canaries start passing, fix the bar before capturing more.
