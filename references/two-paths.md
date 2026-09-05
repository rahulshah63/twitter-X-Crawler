# One loop: the skill drives, the tools do the reproducible work

`skills/x-alpha-capture` is the **entry point** for a capture run. It is not a
parallel alternative to `bin/alpha` — it *uses* it. The division is the same one
the project was built on, applied to a run instead of a file:

> everything reproducible is a tool, everything judgmental is the skill.

| Job | Who | Why |
|---|---|---|
| Decide what to search next, follow a lead, read a thread | **skill** | depends on what the last query returned; no rule covers it |
| Fetch, extract, dedupe | `lib/extract.js` | one copy of the selectors, structured output |
| Categories, entities, evidence tier, USD scale | `lib/classify.py` | same post → same classification, every run |
| Rank the shortlist | `lib/rank.py` | explainable line by line |
| Round-two + counter queries | `lib/expand.py` | mechanical: entities → query text |
| Check any rate against chain data | `lib/defillama.py` | a lookup, not an opinion |
| **Is it real? What changes because of it?** | **skill** | the one irreducibly human call |
| Notes, reject log, graph | `lib/vault.py`, `lib/social.py` | provenance is only worth something if the process is fixed |

An agent run that skips the tools produces a good digest and forgets. A tool run
that skips the agent produces a ranked list with no thesis. The 2026-09-04 runs
demonstrated both failure modes on the same day.

## What each run got that the other missed

**The agent run won on synthesis and on depth.** It produced a *thesis* with a
mechanism — Robinhood Chain tokenised equities as meme base pairs, so LP the
stock side and capture meme volume without holding the meme — and connected the
AMC/Robinhood regulatory fight to it as the volume driver. The deterministic run
produced eight correct, atomised notes and no story. It also found the single
most valuable item of the day, which no keyword query would ever surface: a hook
that blocks other LPs plus a wash-trading bot, making posted "fees generated"
self-paid and every APR derived from it meaningless.

It also got @0xKarim's **four-step methodology**; the deterministic run captured
only the one-line follow-up, because feed text truncates at "Show more" and
nothing opened the permalink. `extract.js` now flags `truncated`, and `rank.py`
adds to a truncated post rather than penalising it — a fragment is an unread
post, not a thin one.

**The deterministic run won on falsification and on memory.** Per-claim checks
caught "almost 10% on USDC" that is 9.24% with 7.39pp of it emissions — organic
1.85%. And it keeps a reject log, so credibility in `wiki/social-graph.md` is
*earned* against 32 reasoned rejects rather than asserted. The agent run's
"capture-list additions" section is a person hand-rolling what `social.py`
computes, and it is forgotten the moment the digest is filed.

## The one number both runs got right, differently

The agent run concluded *"no stablecoin pool above ~7% APY exists at meaningful
size."* `alpha yield scan` the same day showed 14.95% at 100% organic. Both were
correct — they used different TVL floors:

```
>=$200m   7.04%      >=$100m  12.05%      >=$10m  14.95%      >=$1m  100.60%
```

So neither number means anything without its floor. `alpha yield ceiling` prints
the whole curve, and the rule that came out of it is now in the skill: **never
quote an APY without the TVL floor it holds at.**
