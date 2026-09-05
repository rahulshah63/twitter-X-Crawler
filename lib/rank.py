#!/usr/bin/env python3
"""Rank classified candidates. Deterministic, explainable, no model calls.

Scoring (lib/score.py) asks "does this look like it might matter?".
Ranking asks "of the things that passed, which should a human read first?".
They are different questions and deliberately separate files — ranking gets to
use the classifier's output, which scoring never sees.

    python rank.py < classified.jsonl                # ranked table
    python rank.py --top 10 --json < classified.jsonl
    python rank.py --explain < classified.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone

# Evidence dominates. A checkable claim from a small account beats an
# unverifiable one from a large account, and ranking should say so out loud.
EVIDENCE_WEIGHT = {
    "onchain": 40,
    "onchain-link": 30,
    "external-link": 15,
    "assertion": 0,
}

# Not all categories are equally time-critical.
CATEGORY_WEIGHT = {
    "exploit": 35, "depeg": 30, "yield": 22, "governance": 20, "deployment": 20,
    "unlock": 18, "regulatory": 18, "funding": 15, "listing": 15,
    "airdrop": 12, "flow": 12, "partnership": 10, "personnel": 8,
    "technical": 8, "narrative": 5,
}


# A yield claim is checkable without a contract address: a quoted rate plus a
# named venue can be verified on DefiLlama in seconds. The evidence model above
# only rewards 0x-strings, so yield posts all landed at evidence=assertion (0)
# in the 2026-09-04 run and ranked below promo posts carrying a token CA.
RATE_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
VENUES = {
    "aave", "morpho", "pendle", "euler", "fluid", "ethena", "spark", "sparklend",
    "curve", "convex", "aerodrome", "velodrome", "hyperliquid", "kamino",
    "marginfi", "jito", "lido", "rocket pool", "eigenlayer", "gauntlet",
    "yearn", "beefy", "gearbox", "silo", "compound", "maker", "sky", "usual",
    "resolv", "falcon", "level", "sonic", "shadow", "megaeth", "monad",
    "exponent", "boros", "variational", "defillama", "steakhouse", "re7",
}


# Actionability — "could a reader act on this without opening X?"
#
# Category and evidence together still rank a well-sourced headline above a
# post that teaches you a repeatable method, because neither measures whether
# the post contains a procedure. The reference case is the @0xKarim farms post
# already in this vault: numbered steps, named tools, and an explicit caveat
# about what will rug you. It carries no contract address and names no dollar
# figure, so every other signal in this ranker scores it near zero.
STEP_RE   = re.compile(r"(?:^|\n)\s*(?:\d{1,2}[\.\)]|[-•*])\s+\S", re.M)
LEVEL_RE  = re.compile(r"[±]\s*\d|\b\d+(?:\.\d+)?\s*(?:bps|%)\s*(?:fee|range|spread|tier|band)")
MECHANISM_VERBS = (
    "deposit into", "lp into", "loop", "borrow against", "pair with",
    "set range", "set your range", "concentrat", "rebalanc", "hedge",
    "delta neutral", "basis", "collateral", "mint against", "stake into",
    "route through", "bridge to", "supply cap", "utilization",
)
TOOL_WORDS = (
    "dune", "defillama", "revert", "etherscan", "debank", "arkham", "nansen",
    "dexscreener", "geckoterminal", "tenderly", "blockscout", "parsec",
    "hyperdash", "vfat", "merkl", "kelp", "steer",
)
CAVEAT_WORDS = (
    "what will rug you", "the risk is", "risks are", "downside is", "careful",
    "caveat", "watch out", "the catch", "you lose", "impermanent loss",
)
EMPTY_MARKERS = (
    "looking bullish", "looking bearish", "wagmi", "lfg", "thread below",
    "🧵 below", "more soon", "stay tuned", "who's ready", "gm ", "gn ",
)


def actionability(p: dict) -> tuple[float, list[str]]:
    """Reward a procedure. A method outlives the opportunity it was written about."""
    text = p.get("text") or ""
    low = text.lower()
    total, why = 0.0, []

    steps = len(STEP_RE.findall(text))
    if steps >= 3:
        total += 18; why.append(f"+18 {steps} enumerated steps — a procedure, not a take")
    elif steps == 2:
        total += 7; why.append("+7 partial enumeration")

    verbs = sorted({v for v in MECHANISM_VERBS if v in low})
    if verbs:
        n = min(len(verbs), 3)
        total += 6 * n; why.append(f"+{6*n} mechanism: {', '.join(verbs[:3])}")

    tools = sorted({t for t in TOOL_WORDS if t in low})
    if tools:
        total += 10; why.append(f"+10 names a tool: {', '.join(tools[:3])}")

    if LEVEL_RE.search(text):
        total += 8; why.append("+8 states a level, range or fee tier")

    if any(c in low for c in CAVEAT_WORDS):
        total += 9; why.append("+9 states its own downside")

    hits = [m for m in EMPTY_MARKERS if m in low]
    if hits and steps == 0 and not verbs:
        total -= 12; why.append(f"-12 sentiment filler, no mechanism ({hits[0].strip()})")

    if len(text) < 80 and steps == 0 and not verbs:
        total -= 6; why.append("-6 too short to carry a method")

    # Do not penalise a fragment for being a fragment. A truncated post is an
    # unread post; the fix is to open the permalink, not to rank it low.
    if p.get("truncated"):
        total += 5; why.append("+5 truncated — open the permalink before judging")

    return total, why


def yield_evidence(p: dict) -> tuple[float, list[str]]:
    """Rate + venue = independently checkable. Both required; either alone is talk."""
    why: list[str] = []
    total = 0.0
    text = (p.get("text") or "")
    low = text.lower()
    rates = [float(r) for r in RATE_RE.findall(text)]
    named = sorted({v for v in VENUES if v in low})
    if not rates or not named:
        return 0.0, why
    total += 22; why.append(f"+22 quoted rate {max(rates):.4g}% at {', '.join(named[:3])}")
    # An implausible headline rate is a reason to read it sooner, not to trust it.
    top = max(rates)
    if 3 <= top <= 60:
        total += 6; why.append(f"+6 rate in plausible band")
    elif top > 200:
        total -= 10; why.append(f"-10 rate {top:.4g}% implausible — likely promo")
    if len(named) >= 2:
        total += 5; why.append(f"+5 {len(named)} venues named — comparative")
    if any(k in low for k in ("0 incentives", "no incentives", "real yield",
                              "without incentives", "not incentivised",
                              "not incentivized")):
        total += 8; why.append("+8 claims yield is organic, not emissions")
    return total, why


def age_hours(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max((datetime.now(timezone.utc) - dt).total_seconds() / 3600, 0.05)


def rank_one(p: dict) -> tuple[float, list[str]]:
    why: list[str] = []
    total = 0.0

    def add(v: float, label: str) -> None:
        nonlocal total
        total += v
        why.append(f"{v:+.0f} {label}")

    ev = p.get("evidence", "assertion")
    add(EVIDENCE_WEIGHT.get(ev, 0), f"evidence={ev}")

    cats = p.get("categories") or []
    if cats:
        add(CATEGORY_WEIGHT.get(cats[0], 5), f"primary category={cats[0]}")
        for c in cats[1:]:
            add(CATEGORY_WEIGHT.get(c, 5) * 0.3, f"secondary={c}")
    else:
        add(-10, "no category matched — off-topic for this vault")

    # Decay, not a cutoff. A 20-hour-old exploit still outranks a fresh
    # narrative post, which a hard recency filter would get wrong.
    a = age_hours(p.get("posted_at"))
    if a is not None:
        if a <= 1:      add(25, "under 1h old")
        elif a <= 3:    add(18, "under 3h old")
        elif a <= 6:    add(12, "under 6h old")
        elif a <= 12:   add(6,  "under 12h old")
        elif a <= 24:   add(0,  "under 24h old")
        else:           add(-12, f"{a:.0f}h old — likely already priced in")
    else:
        add(-5, "no timestamp")

    usd = p.get("usd_magnitude")
    if usd:
        if usd >= 100_000_000:  add(20, f"${usd/1e6:.0f}m scale")
        elif usd >= 10_000_000: add(14, f"${usd/1e6:.0f}m scale")
        elif usd >= 1_000_000:  add(8,  f"${usd/1e6:.1f}m scale")

    ent = p.get("entities") or {}
    if ent.get("chains"):
        add(6, f"chain resolved: {', '.join(ent['chains'])}")
    else:
        add(-4, "no chain resolved — ambiguous scope")
    if ent.get("contracts"):
        add(8, "names a contract or tx")

    if "yield" in (p.get("categories") or []):
        yv, yw = yield_evidence(p)
        if yv:
            total += yv
            why.extend(yw)

    av, aw = actionability(p)
    if av:
        total += av
        why.extend(aw)

    # Engagement is a weak tiebreaker only. It measures reach, and this whole
    # pipeline exists because reach and signal are different things.
    m = p.get("metrics") or {}
    likes, rts = m.get("likes") or 0, m.get("reposts") or 0
    if a and a < 48:
        vel = (likes + rts * 3) / a
        if vel > 300:  add(6, f"velocity ~{vel:.0f}/hr")
        elif vel > 80: add(3, f"velocity ~{vel:.0f}/hr")

    if p.get("score") is not None:
        add(min(p["score"] * 0.15, 15), f"pre-filter score {p['score']}")

    return total, why


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", type=int, default=0, help="limit output")
    ap.add_argument("--json", action="store_true", help="emit jsonl with rank field")
    ap.add_argument("--explain", action="store_true")
    ap.add_argument("--min-rank", type=float, default=None)
    args = ap.parse_args()

    data = sys.stdin.read().strip()
    if not data:
        return 0
    posts = ([json.loads(l) for l in data.splitlines() if l.strip()]
             if not data.lstrip().startswith("[") else json.loads(data))

    ranked = []
    for p in posts:
        r, why = rank_one(p)
        ranked.append((r, why, p))
    ranked.sort(key=lambda x: -x[0])

    if args.min_rank is not None:
        ranked = [r for r in ranked if r[0] >= args.min_rank]
    if args.top:
        ranked = ranked[: args.top]

    if args.json:
        for r, why, p in ranked:
            print(json.dumps({**p, "rank": round(r, 1), "rank_reasons": why}))
        return 0

    print(f"{'rank':>6}  {'ev':<14} {'category':<12} {'handle':<18} text")
    print("-" * 100)
    for r, why, p in ranked:
        print(f"{r:>6.0f}  {p.get('evidence','?'):<14} "
              f"{(p.get('categories') or ['—'])[0]:<12} "
              f"{p.get('handle','?'):<18} "
              f"{(p.get('text') or '')[:52].replace(chr(10),' ')}")
        if args.explain:
            for w in why:
                print(f"{'':>8}{w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
