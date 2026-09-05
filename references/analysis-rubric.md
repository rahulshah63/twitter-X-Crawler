# Analysis rubric

The heuristic score gets a post onto the shortlist. This decides whether it
becomes a note. Roughly a third to a half of high-scoring candidates should be
rejected — if almost everything is passing, the bar has drifted and the vault is
turning back into a timeline.

## The bar

A post earns a note if it clears **at least one**:

1. **Verifiable event** — something happened, it is dated, and a primary source
   exists or is named. Deploys, exploits, listings, governance outcomes, funding,
   unlocks, mainnet dates.
2. **Onchain evidence** — a contract, wallet, tx, or flow anyone can check.
   Independently checkable beats well-argued.
3. **Falsifiable claim from someone with standing** — a specific prediction or
   mechanism claim from a person whose track record in that domain is legible.
   "Standing" is domain-specific: a protocol engineer on their own contract, not
   a large account on everything.
4. **Early narrative** — a framing that will still be worth having read in a
   month. This is the loosest criterion and the easiest to abuse. Require an
   actual mechanism, not a mood.

## Automatic rejects

- Price commentary with no mechanism. "$X looking strong here" is not alpha at
  any follower count.
- A thread announcing a thread, or a hook with the substance behind a link farm.
- A screenshot of another post with no added analysis — capture the original.
- Duplicate news already covered by a note in this run. Add the second source as
  a line under `## Referenced sources` in the existing note instead.
- Anything whose entire content is engagement mechanics: giveaways, follow-for-
  follow, "like if you agree".
- Sponsored or undisclosed-promotion posts. If it reads like paid placement,
  reject it and say so in the reason.

Write the reason plainly in `rejected.jsonl`. "engagement bait" and "price
commentary, no mechanism" are useful; "not relevant" is not, because it can't be
turned into a scoring change later.

## Setting confidence

`confidence` describes the **claim**, not your summary of it.

- `high` — primary source linked or onchain data cited, and the author is
  first-party to the event
- `medium` — credible secondary reporting, or first-party but unverified
- `low` — rumor, anonymous source, or a claim with an obvious incentive behind it

A low-confidence note is still worth writing when the claim is consequential.
Mark it `low`, set `actionability: verify`, and put the specific check in
`## How to verify`. The failure mode to avoid is inflating confidence because
the post sounded assured.

## Setting actionability

- `archive` — context worth having, nothing to do
- `watch` — set a mental tripwire; the follow-up field says what
- `verify` — there is a specific check that would resolve this
- `act` — time-bounded and the window is open

## Worked example — keeper

> Aave governance proposal passed to deploy v4 on Avalanche. Contract
> 0x1234…5678 is live, TVL migration starts Monday. [forum link]

Keeper: criterion 1 and 2. Dated event, primary source, checkable contract.

```
signal_type: [governance, deployment]
confidence: high
actionability: verify
entities: protocols[Aave] chains[Avalanche] tokens[$AAVE] contracts[0x1234…5678]
relations: Aave --deploys_on--> Avalanche
why_it_matters: Governance passage moves this from proposal to scheduled, which
  changes the timeline for anything depending on v4 liquidity on Avalanche.
verification: confirm the contract is verified on Snowtrace; watch TVL Monday
falsifiers: migration slips past Monday with no new forum post
```

## Worked example — reject

> Nobody is talking about this. $XYZ has the strongest fundamentals in the
> space and the chart is coiling. 🚀🚀 Thread below 🧵

Reject. Scores moderately on ticker presence and velocity, clears nothing on the
bar: no event, no evidence, no falsifiable claim, no mechanism. Reason:
`"price/hype, no mechanism or source"`.

## Reading the screenshot

Always look at it, not just the extracted text. It carries things extraction
misses:

- charts and dashboards where the numbers are the claim
- the quoted post in a quote-tweet, which is often the actual news
- thread shape — a numbered "1/" head means the substance is in replies, so
  either open the thread or mark the note `actionability: verify` and note that
  the thread was not read
- visible reply-context showing the post is a correction or a walk-back

## Threads

A thread head alone is usually not enough for a `high` confidence note. Either
open the permalink and read the thread, or write the note against what the head
actually supports and say in `## Follow-ups` that the thread is unread. Don't
summarize a thread you only saw the first post of.
