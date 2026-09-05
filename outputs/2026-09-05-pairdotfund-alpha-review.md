# PAIR capture review

- Reviewed: 2026-09-05T17:46:14Z
- Source window: 2026-09-05T14:41:52Z–16:09:30Z
- Capture: four `@pairdotfund` timeline posts
- Reference prices: not collected; the capture contains no trade setup
- Not financial advice

## Catalyst

PAIR is running a first-party metrics and product-update campaign: it claims more than 10% of
`$PAIR` has been burned, roughly $80M in cumulative trading volume, and more than $550K in
creator rewards, while teasing further v2 updates.

These are self-reported protocol statistics. The current public API does not reconcile with the
captured dashboard, so the claims are not verified.

## Opportunities

| Opportunity | Mechanics as posted | Why it is interesting | Risk | Source |
|---|---|---|---|---|
| None identified | No pool, rate, method, entry, or time-bounded program was supplied | The posts describe protocol traction, not an actionable opportunity | Promotional and self-reported | [PAIR burn/volume post](https://x.com/pairdotfund/status/2096247447618257202) |

## Spot signals

| Call | Who | Detail |
|---|---|---|
| Protocol-traction narrative | `@pairdotfund` | Claims >10% token burn, about $80M cumulative volume, and >$550K creator rewards. First-party and falsifiable, but unreconciled. |
| Product-update teaser | `@pairdotfund` | Two posts promise large updates without describing a mechanism or shipped event. Treat as sentiment, not analysis. |

## Counter-signals

- Pair's [documented platform-stats endpoint](https://pair.fund/api/stats/platform) returned
  $23.54M total volume, 1,989 launches, 165,658 trades, and $961.80 distributed fees at review
  time. The capture showed about $79.08M volume, 1.9K launches, 554K trades, and $563.53K creator
  rewards. A legacy/v5 accounting boundary could explain this, but no reconciliation was found.
- No credible, project-specific scam or exploit report surfaced in the limited counter-signal
  search. Absence from search is not safety evidence.
- The two highest-ranked records have byte-identical screenshots. The older record's screenshot
  displays the newer quote post, so screenshot-to-row provenance is broken for that pair.
- `quoted_handle` and `mentions` are self-populated on all four records even though only one is a
  quote. Do not use those fields for graph edges until extraction is fixed.

## External data

| Metric | Captured post/dashboard | Current Pair API | Result |
|---|---:|---:|---|
| Total volume | about $79.08M / claimed >$80M | $23.54M | Contradiction or scope mismatch |
| Launches | about 1.9K | 1,989 | Broadly consistent |
| Trades | 554K | 165,658 | Contradiction or scope mismatch |
| Rewards/fees distributed | about $563.53K / claimed >$550K | $961.80 | Different definition or scope; unreconciled |

## Capture-list additions

None. This batch contains only the protocol's own account and no independent analyst or verifier.

## Review decision

Do not promote any post as verified alpha. Keep the richer burn/volume post as a medium-confidence
watch item pending a version-scoped stats reconciliation; mark the $80M quote as a duplicate and
reject both update teasers as protocol marketing without a mechanism.
