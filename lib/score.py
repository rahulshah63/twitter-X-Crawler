#!/usr/bin/env python3
"""Heuristic pre-filter for crypto alpha posts.

This is a *triage* score, not a verdict. Its only job is to cut a timeline down
to a reviewable shortlist so Claude spends judgment on 30 posts instead of 500.
Precision is expected to be mediocre; recall is what matters here.

Every rule is additive and named, so `--explain` output tells you exactly why
something scored the way it did — which is what makes the weights tunable.

    python alpha_score.py --explain < post.json
    python alpha_score.py --rescore candidates.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone

# --------------------------------------------------------------------------
# Keyword classes. Weighted by how hard the claim is to fake, roughly.
# --------------------------------------------------------------------------

HARD_EVENT = {  # verifiable, dated, usually has a primary source
    "mainnet", "testnet", "audit", "exploit", "hack", "drained", "rug",
    "postmortem", "listing", "delisting", "unlock", "vesting", "tge",
    "airdrop", "snapshot", "governance", "proposal", "quorum",
    "acquisition", "acquired", "merger", "raise", "seed round", "series a",
    "series b", "funding", "partnership", "integration", "deployed",
    "upgrade", "hard fork", "migration", "sunset", "deprecat",
}

ONCHAIN_EVIDENCE = {  # claims you can independently check
    "etherscan", "arbiscan", "basescan", "snowtrace", "solscan", "dune",
    "tx hash", "contract", "multisig", "wallet", "address", "flow", "bridge",
    "tvl", "inflow", "outflow", "netflow", "cex", "whale",
}

STRUCTURAL = {  # mechanism talk rather than vibes
    "yield", "apr", "apy", "liquidity", "depeg", "collateral", "oracle",
    "liquidation", "basis", "funding rate", "perp", "amm", "lst", "lrt",
    "restaking", "rwa", "vault", "nav", "redemption", "sequencer",
    "data availability", "intent", "solver", "mev",
}

NOISE = {  # cost, not disqualification — Claude still makes the final call
    "gm", "wagmi", "lfg", "ngmi", "few understand", "this is huge",
    "thread 🧵", "a thread", "bookmark this", "like and retweet", "rt for",
    "giveaway", "follow me", "drop your", "who's buying", "wen",
    "100x", "next 1000x", "don't miss", "last chance", "not financial advice",
}

TICKER_RE = re.compile(r"\$[A-Z]{2,10}\b")
ADDR_RE = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
TXHASH_RE = re.compile(r"\b0x[a-fA-F0-9]{64}\b")


def _age_hours(posted_at: str | None) -> float | None:
    if not posted_at:
        return None
    try:
        dt = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    delta = datetime.now(timezone.utc) - dt
    return max(delta.total_seconds() / 3600.0, 0.05)


def score_post(post: dict, explain: bool = False):
    """Return (score, reasons). Score is unbounded but typically 0-100."""
    text = (post.get("text") or "")
    lower = text.lower()
    reasons: list[str] = []
    score = 0

    def add(points: int, why: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"{points:+d} {why}")

    # --- content signals -------------------------------------------------
    hard = [k for k in HARD_EVENT if k in lower]
    if hard:
        add(min(len(hard) * 12, 30), f"hard-event terms: {', '.join(hard[:4])}")

    onchain = [k for k in ONCHAIN_EVIDENCE if k in lower]
    if onchain:
        add(min(len(onchain) * 8, 20), f"onchain-evidence terms: {', '.join(onchain[:4])}")

    structural = [k for k in STRUCTURAL if k in lower]
    if structural:
        add(min(len(structural) * 5, 15), f"mechanism terms: {', '.join(structural[:4])}")

    if ADDR_RE.search(text) or TXHASH_RE.search(text):
        add(15, "contains a contract address or tx hash")

    tickers = TICKER_RE.findall(text)
    if tickers:
        add(min(len(set(tickers)) * 4, 12), f"tickers: {', '.join(sorted(set(tickers))[:5])}")

    if post.get("links"):
        add(8, "links off-platform (likely a primary source)")

    # --- shape -----------------------------------------------------------
    if len(text) > 400:
        add(6, "long-form (thread head or writeup)")
    elif len(text) < 60:
        add(-8, "very short — usually a reaction, not information")

    if post.get("is_repost"):
        add(-10, "repost rather than original")
    if post.get("is_quote") and len(text) < 120:
        add(-6, "quote with little added commentary")
    if post.get("has_media"):
        add(4, "has media (chart or screenshot evidence)")

    # --- engagement velocity, not raw engagement -------------------------
    # Raw likes just measure account size. Likes-per-hour on a young post is
    # closer to "the timeline noticed this", which is the actual signal.
    m = post.get("metrics") or {}
    likes = m.get("likes") or 0
    reposts = m.get("reposts") or 0
    age = _age_hours(post.get("posted_at"))
    if age and age < 48:
        velocity = (likes + reposts * 3) / age
        if velocity > 500:
            add(18, f"very high velocity (~{velocity:.0f} weighted eng/hr)")
        elif velocity > 150:
            add(12, f"high velocity (~{velocity:.0f} weighted eng/hr)")
        elif velocity > 40:
            add(6, f"moderate velocity (~{velocity:.0f} weighted eng/hr)")
        if age < 3 and velocity > 40:
            add(6, "early — still inside the useful window")

    if reposts and likes and reposts > likes * 0.5:
        add(6, "repost-heavy relative to likes (informational, not affective)")

    if post.get("verified"):
        add(2, "verified account")  # weak: verification is purchasable

    # --- penalties -------------------------------------------------------
    hits = [k for k in NOISE if k in lower]
    if hits:
        add(-min(len(hits) * 9, 30), f"engagement-bait markers: {', '.join(hits[:4])}")

    if lower.count("🚀") + lower.count("🔥") > 3:
        add(-8, "emoji spam")

    return (score, reasons) if explain else (score, [])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--explain", action="store_true", help="print per-rule breakdown")
    ap.add_argument("--rescore", metavar="JSONL",
                    help="re-score an existing candidates.jsonl and print a ranked table")
    args = ap.parse_args()

    if args.rescore:
        rows = []
        with open(args.rescore) as fh:
            for line in fh:
                if line.strip():
                    post = json.loads(line)
                    s, why = score_post(post, explain=True)
                    rows.append((s, post, why))
        rows.sort(key=lambda r: -r[0])
        for s, post, why in rows:
            print(f"{s:>4}  {post.get('handle', '?'):<18} "
                  f"{(post.get('text') or '')[:70].replace(chr(10), ' ')}")
            if args.explain:
                for w in why:
                    print(f"        {w}")
        return 0

    post = json.load(sys.stdin)
    s, why = score_post(post, explain=True)
    print(f"score: {s}")
    if args.explain:
        for w in why:
            print(f"  {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
