#!/usr/bin/env python3
"""The closed vocabularies. ONE definition, imported by the writer, the indexer
and anything that validates a note.

Every set here is closed on purpose. A typo'd label is worse than a missing one,
because it silently creates a second vocabulary nobody queries — the same reason
`PREDICATES` has always been closed. Extending any of these is a deliberate edit
to *this file* and to `references/output-schema.md`, never an inline invention.

Nothing here imports anything. It is data.
"""

from __future__ import annotations

SCHEMA_VERSION = "post-note/v2"

# ── Labels ────────────────────────────────────────────────────────────────
# What KIND of thing the post is. Grouped for reading; the validator takes the
# union. Pick one or two, not five.
SIGNAL_TYPE = {
    # observable events
    "flow", "position", "liquidation", "exploit", "depeg", "outage",
    "insolvency", "unlock", "airdrop", "funding", "acquisition", "listing",
    "delisting", "deployment", "launch", "integration", "partnership",
    "governance", "regulatory", "personnel",
    # standing conditions and analysis
    "yield", "incentive", "metric", "methodology", "narrative", "macro",
    "risk", "technical", "rumor",
    # non-signal, still worth typing so it can be counted and filtered out
    "marketing", "logistics", "engagement-bait", "off-topic",
}

CONFIDENCE = {"low", "medium", "high"}

# archive = read it, nothing to do. watch = real, no action yet.
# verify   = there is a checkable number. act = actionable as posted.
ACTIONABILITY = {"archive", "watch", "verify", "act"}

# Direction the post argues, which is NOT the same as whether it is true.
# `defensive` is a team answering an accusation about itself.
STANCE = {"bullish", "bearish", "neutral", "risk-warning", "defensive"}

# How long the claim stays true. Drives decay in any ranking built on notes.
HORIZON = {"now", "hours", "days", "weeks", "structural"}

# What the NOTE was checked against — the note's evidence, not the post's.
EVIDENCE_BASIS = {
    "post-text", "screenshot", "explorer", "chain-data", "protocol-api",
    "defillama", "price-feed", "third-party-post", "none",
}

# Recurring failure modes, in the post OR in how the pipeline handled it.
# These are the ones that have actually bitten; each is countable, so
# "how often does the ranker get fooled by first-party-as-onchain" is a query.
# The three groups below were already a comment; they are named sets now
# because v_account_value has to tell them apart. Judging an ACCOUNT on
# FLAG_PIPELINE would be blaming it for our own gaps — `empty-categories` alone
# fires on 297 of 411 notes, so a blended count is 72% noise and ranks nobody.
#
# How the post frames its NUMBERS. This is the accuracy signal.
FLAG_NUMBERS = {
    "roe-framing", "notional-as-profit", "no-denominator", "no-tvl-floor",
    "emissions-unsplit", "self-reported", "unreconciled-numbers",
    "no-liquidation-level", "unnamed-chain", "price-target",
}
# How the SOURCE behaves. Conflict of interest and engagement bait — not
# inaccuracy, which is why it is counted separately rather than added in.
FLAG_SOURCE = {
    "self-quote-cluster", "engagement-instruction", "paid-or-affiliated",
    "first-party-claim",
}
# How the PIPELINE mishandled it. Our fault, never the account's.
FLAG_PIPELINE = {
    "first-party-as-onchain", "scale-word-dropped", "missing-parent",
    "thread-split", "image-only-claim", "reach-trap", "empty-categories",
}

QUALITY_FLAG = FLAG_NUMBERS | FLAG_SOURCE | FLAG_PIPELINE

ACCOUNT_TYPE = {
    "protocol", "founder", "analytics", "news-wire", "analyst", "trader",
    "educator", "aggregator", "promoter", "unknown",
}

# ── Entities ──────────────────────────────────────────────────────────────
# The six buckets are unchanged from v1. v2 lets each member be an object with
# sub-fields instead of a bare string; both shapes still parse.
# v2 adds `places`: jurisdiction is a first-class entity once `regulatory` and
# `expands_to` exist — "the Aave App is onboarding Italy and Poland" has nowhere
# else to go, and quoting it as a relation literal makes it unqueryable.
# `stocks` earns a bucket on the numbers: equity tickers and tokenised equities
# appear in 21 of 275 captured posts, and they are NOT tokens — SPY on Robinhood
# Chain is a wrapper around a thing that exists off-chain, and conflating the two
# makes "money by token" wrong.
#
# `macro` was asked for and deliberately NOT added: rates, tariffs and CPI appear
# in 1 of 275 posts. `signal_type: macro` already labels such a post, and its
# subject fits `orgs` (the Fed, the SEC) or `places`. A bucket used once in 275
# is a vocabulary the model cannot learn to reach for.
#
# `accounts` was asked for and is already `people`: an @handle we crawl is a
# people row with role=source, and the graph types it 'author'. A second bucket
# would split one entity across two.
ENTITY_BUCKETS = ("tokens", "stocks", "protocols", "chains", "orgs", "people",
                  "contracts", "places")

STOCK_KIND = {"equity", "etf", "index", "adr", "tokenized-equity", "unknown"}

TOKEN_KIND = {
    "native", "stablecoin", "governance", "meme", "lst", "lrt", "rwa",
    "equity-token", "commodity-token", "points", "nft", "unknown",
}

PROTOCOL_CATEGORY = {
    "perp-dex", "spot-dex", "aggregator", "lending", "yield", "launchpad",
    "bridge", "stablecoin-issuer", "rwa", "oracle", "wallet", "cex",
    "analytics", "l1", "l2", "restaking", "infra", "unknown",
}

CONTRACT_KIND = {"eoa", "contract", "multisig", "treasury", "bridge",
                 "vault", "pool", "token", "unknown"}

# What part the entity plays in THIS post. Without it every entity is equally
# important and the graph cannot tell a subject from a passing mention.
ENTITY_ROLE = {
    "subject",       # the post is about this
    "actor",         # did the thing
    "counterparty",  # had it done to them
    "venue",         # where it happened
    "collateral", "reward", "quote", "underlying",
    "issuer", "operator", "source",   # who reported it
    "mentioned",     # named, no part in the claim
}

# ── Quantities ────────────────────────────────────────────────────────────
# Every number worth aggregating. `stated` distinguishes what the post said
# from what the note derived — the derived ones are re-computed by the writer.
QUANTITY_KIND = {
    # positions and flow
    "notional", "margin", "deposit", "withdrawal", "size_tokens", "leverage",
    "entry_price", "mark_price", "liquidation_price", "headroom_pct",
    "pnl_realized", "pnl_unrealized", "open_interest", "hold_duration_h",
    # protocol scale
    "tvl", "volume", "market_cap", "fees", "revenue", "supply", "holders",
    # yield
    "apy_total", "apy_base", "apy_reward", "ltv", "utilization",
    # corporate
    "raise", "valuation", "unlock_value", "airdrop_value",
    # generic escape hatch — prefer a specific kind
    "count", "percent", "usd",
}

UNIT = {"USD", "pct", "x", "tokens", "hours", "days", "count", "bps"}

# ── Relations ─────────────────────────────────────────────────────────────
# v1's seventeen, plus the market/position and epistemic edges the flow posts
# needed. Still closed. Still a deliberate edit to add one.
PREDICATES = (
    # structural — who is built on / owns / depends on whom
    "deploys_on", "issues_token", "acquired", "invested_in", "integrates_with",
    "governs", "competes_with", "employs", "founded", "depends_on",
    "forks", "curates", "audits", "oracle_for", "custodies", "bridges_to",
    "expands_to",
    # market — what an address or actor did
    "long", "short", "holds", "bought", "sold", "deposited_into",
    "withdrew_from", "trades_on", "provides_liquidity_to", "borrowed_from",
    "collateralized_by", "liquidated_on", "funded_via",
    # events
    "exploited", "exploited_via", "listed_on", "delisted_from",
    "partnered_with", "unlocks_on", "airdrops_to", "offers_yield",
    "paused", "depegged_from", "ranks", "targets", "canonical_contract",
    # epistemic — what the note concluded ABOUT a claim. This is how the graph
    # carries disagreement instead of flattening it.
    "claims", "disputes", "corroborates", "contradicts", "verified_against",
    # fallback. If a relation only fits this, it is usually not worth an edge.
    "mentions",
)

# ── Note-to-note links ────────────────────────────────────────────────────
LINK_KIND = {"thread_head", "thread_body", "quotes", "same_cluster",
             "follows_up", "contradicts", "corroborates"}


def enum_error(field: str, bad, valid) -> str:
    return (f"{field}: unknown value(s) {sorted(bad)}\n"
            f"  valid: {', '.join(sorted(valid))}\n"
            f"  To add one, edit lib/vocab.py AND references/output-schema.md.")
