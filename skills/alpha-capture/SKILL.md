---
name: alpha-capture
description: Capture high-signal crypto posts from X (Twitter) via keyword search using a real logged-in browser, with element-bounded screenshots, deterministic classification and ranking. Use when the user wants to monitor, scrape, capture, or triage crypto/DeFi/onchain content from X, set up scheduled alpha collection, add or tune search queries, or debug why capture returns nothing. Covers the collection half of the pipeline; use alpha-classify for judging results.
---

# Alpha capture

Search-driven, not feed-driven. This matters and was established by a live test:
a logged-in home timeline returned five posts scoring 12-24, none crypto. The
algorithmic feed optimizes for engagement, which is close to the inverse of the
objective here.

**Put the filtering in the query, not the scorer.** A second live test showed
that a bare `airdrop OR mainnet` search returns people *talking about* airdrops
("there's a sweet spot for dangling an airdrop") — on-topic noise that no
downstream filter can fix. Constrain with `filter:links`, `min_faves:`, and
above all `from:`/`list:`.

## Commands

```bash
./bin/alpha login                    # one-time, interactive
./bin/alpha triage --tier 1          # capture + classify + rank, no notes written
./bin/alpha capture --only exploits
./bin/alpha status                   # queue depth, last runs, disabled state
```

`triage` is the normal entry point. It writes no notes — output is a shortlist
for the alpha-classify skill.

## Two browser paths, one extraction

`lib/extract.js` is injected by both, so a selector fix lands in both:

| | Playwright (`lib/search_capture.py`) | Claude in Chrome |
|---|---|---|
| Schedulable | **yes** | no — needs Claude driving each step |
| Session | own profile dir, survives restarts | your normal Chrome |
| Use for | production, scheduled runs | verifying selectors, one-offs |

Only the Playwright path can be scheduled. The extension is the debugging tool.

## Adding queries

Edit `config/queries.yaml`. Tier 1 is narrow and high-precision; tier 3 is
author-based and the most reliable of all. Keep the `canaries` block — those
queries exist to be rejected, and are how you detect the bar drifting.

## When it returns nothing

Exit codes distinguish causes that look identical from the outside:

- `2 SESSION_EXPIRED` — run `./bin/alpha login`
- `3 SESSION_CHALLENGED` — auto-writes `.capture.disabled`. **Do not retry on a
  schedule**; resolve it by hand or the warning becomes a ban
- `1 SELECTOR_DRIFT` — logged in but no article matched. Re-run with
  `--dump-html` and update `references/extraction.md` in the same change
- `NO_RESULTS` on one query — the query is too narrow, not a failure

## Cadence

Read `references/scheduling.md` before setting an interval. Short version: a
30-account list at 4x/day beats the home timeline every 5 minutes, and tight
intervals mostly buy account-lockout risk. If asked for under ~15 minutes, say
what it costs first.
