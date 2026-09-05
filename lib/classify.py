#!/usr/bin/env python3
"""Deterministic classification and metadata extraction.

No model calls. Everything here is a rule you can read, test, and tune — which
is the point: classification and metadata should be reproducible, so the same
post always classifies the same way and a change in output traces to a change
in this file rather than to sampling.

The model's job is narrower and comes later: deciding whether a classified post
is *真* worth keeping, and writing why. See skills/alpha-classify/SKILL.md.

    python classify.py < candidates.jsonl > classified.jsonl
    python classify.py --explain < one_post.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys

# --------------------------------------------------------------------------
# Category rules. First match wins on ordering, but a post can hold several.
# Each rule: (category, required_any, boost_any)
# --------------------------------------------------------------------------

CATEGORY_RULES = [
    ("exploit",     [r"\bexploit(ed)?\b", r"\bdrained\b", r"\bhack(ed)?\b",
                     r"post-?mortem", r"\brug(ged|pull)?\b", r"\bstolen\b"],
                    [r"\$[\d.]+[mMkK]\b", r"0x[a-fA-F0-9]{40}"]),
    ("governance",  [r"\bproposal\b", r"\bgovernance\b", r"\bquorum\b",
                     r"\bsnapshot\b", r"\bvote[ds]?\b", r"\bDAO\b"],
                    [r"passed", r"executed", r"onchain"]),
    ("deployment",  [r"\bmainnet\b", r"\btestnet\b", r"\bdeployed?\b",
                     r"now live", r"\bmigration\b", r"\bhard fork\b", r"\bupgrade\b"],
                    [r"0x[a-fA-F0-9]{40}", r"\baudit(ed)?\b"]),
    ("funding",     [r"\braised\b", r"seed round", r"series [a-c]\b",
                     r"led the round", r"\bfunding\b", r"\bvaluation\b"],
                    [r"\$\d+(\.\d+)?\s*[mMbB]\b"]),
    ("yield",       [r"\bAPY\b", r"\bAPR\b", r"\byield(s|ing)?\b", r"\bfarm(ing|s)?\b",
                     r"\bincentives?\b", r"\bLP(ing|s)?\b", r"\bliquidity pool\b",
                     r"\bstaking rewards?\b", r"\bvault\b", r"\bbasis trade\b",
                     r"\bfunding rate\b", r"\bpoints? program\b", r"\breal yield\b"],
                    [r"\d+(\.\d+)?\s*%", r"\bTVL\b", r"dune\.com", r"defillama"]),
    ("listing",     [r"\blisting\b", r"\blisted\b", r"\bdelisted?\b",
                     r"perpetual futures", r"spot market"], []),
    ("unlock",      [r"\bunlock(s|ing)?\b", r"\bvesting\b", r"\bcliff\b",
                     r"\bemissions\b", r"\bTGE\b"],
                    [r"\bschedule\b", r"\bsnapshot\b"]),
    ("airdrop",     [r"\bairdrop\b", r"\bclaim(s|able)?\b", r"\ballocation\b",
                     r"\beligibility\b"], [r"\bsnapshot\b", r"\bclaim(ed)? live\b"]),
    ("depeg",       [r"\bdepeg(ged)?\b", r"lost (its )?peg", r"\btrading below\b"], []),
    ("flow",        [r"\bnetflow\b", r"\binflow\b", r"\boutflow\b", r"\bbridged?\b",
                     r"\bTVL\b", r"\bwhale\b", r"\breserves?\b"],
                    [r"dune\.com", r"etherscan", r"\$\d+(\.\d+)?\s*[mMbB]\b"]),
    ("regulatory",  [r"\bSEC\b", r"\bCFTC\b", r"\blawsuit\b", r"\bsubpoena\b",
                     r"\bMiCA\b", r"\bregulat", r"\benforcement\b", r"\bsanction"], []),
    ("partnership", [r"\bpartnership\b", r"\bintegrat(es|ion|ed)\b",
                     r"\bacquir(ed|ing|es)\b", r"\bmerger\b"], []),
    ("personnel",   [r"\bstepping down\b", r"\bresign(ed|ing)?\b", r"\bjoin(ing|ed) as\b",
                     r"\bnew CEO\b", r"\bappointed\b"], []),
    ("technical",   [r"\bzk\b", r"\brollup\b", r"\bsequencer\b", r"\bdata availability\b",
                     r"\boracle\b", r"\bMEV\b", r"\brestaking\b", r"\bLST\b", r"\bLRT\b",
                     r"\bintent(s|-based)?\b", r"\bsolver\b"], []),
    ("narrative",   [r"\bthesis\b", r"\bnarrative\b", r"\bmeta\b", r"\brotation\b",
                     r"\bmethodology\b"], []),
]

# --------------------------------------------------------------------------
# Entity extraction
# --------------------------------------------------------------------------

TICKER_RE   = re.compile(r"\$([A-Z]{2,10})\b")
ADDR_RE     = re.compile(r"\b(0x[a-fA-F0-9]{40})\b")
TXHASH_RE   = re.compile(r"\b(0x[a-fA-F0-9]{64})\b")
HANDLE_RE   = re.compile(r"@([A-Za-z0-9_]{1,15})\b")
USD_RE      = re.compile(r"\$(\d+(?:[.,]\d+)?)\s*([mMbBkK])?\b")

CHAINS = {
    "ethereum": "Ethereum", "eth mainnet": "Ethereum", "arbitrum": "Arbitrum",
    "optimism": "Optimism", "base": "Base", "polygon": "Polygon",
    "avalanche": "Avalanche", "avax": "Avalanche", "solana": "Solana",
    "sui": "Sui", "aptos": "Aptos", "berachain": "Berachain", "monad": "Monad",
    "blast": "Blast", "scroll": "Scroll", "linea": "Linea", "zksync": "zkSync",
    "starknet": "Starknet", "celestia": "Celestia", "cosmos": "Cosmos",
    "near": "Near", "hyperliquid": "Hyperliquid", "bnb chain": "BNB Chain",
}

EXPLORERS = {
    "etherscan.io": "Ethereum", "arbiscan.io": "Arbitrum",
    "basescan.org": "Base", "optimistic.etherscan.io": "Optimism",
    "snowtrace.io": "Avalanche", "solscan.io": "Solana",
    "polygonscan.com": "Polygon", "bscscan.com": "BNB Chain",
}

# Chain inference from an explorer link is the single highest-value derived
# field: posts routinely name a contract without ever naming its chain.
def infer_chains(text: str, links: list[str]) -> tuple[list[str], list[str]]:
    found, how = set(), []
    low = text.lower()
    for k, v in CHAINS.items():
        if re.search(rf"\b{re.escape(k)}\b", low):
            found.add(v); how.append(f"'{k}' in text -> {v}")
    for url in links or []:
        for host, chain in EXPLORERS.items():
            if host in url:
                found.add(chain); how.append(f"{host} link -> {chain}")
    return sorted(found), how


def parse_usd(text: str) -> int | None:
    """Largest dollar figure mentioned, normalized. Useful for ranking exploits
    and funding rounds, where magnitude is most of the signal."""
    best = None
    for amt, suf in USD_RE.findall(text):
        try:
            n = float(amt.replace(",", ""))
        except ValueError:
            continue
        mult = {"k": 1e3, "m": 1e6, "b": 1e9}.get((suf or "").lower(), 1)
        n *= mult
        best = n if best is None or n > best else best
    return int(best) if best is not None else None


def classify(post: dict) -> dict:
    text = post.get("text") or ""
    low = text.lower()
    links = post.get("links") or []
    reasons: list[str] = []

    cats: list[tuple[str, int]] = []
    for cat, required, boosts in CATEGORY_RULES:
        hits = [p for p in required if re.search(p, low, re.I)]
        if not hits:
            continue
        strength = len(hits) * 2 + sum(1 for b in boosts if re.search(b, text, re.I))
        cats.append((cat, strength))
        reasons.append(f"{cat}: matched {len(hits)} pattern(s), strength {strength}")
    cats.sort(key=lambda c: -c[1])

    chains, chain_how = infer_chains(text, links)
    reasons.extend(chain_how)

    tickers = sorted({f"${t}" for t in TICKER_RE.findall(text)})
    addrs = sorted(set(ADDR_RE.findall(text)))
    txs = sorted(set(TXHASH_RE.findall(text)))
    mentions = post.get("mentions") or [f"@{h}" for h in HANDLE_RE.findall(text)]
    usd = parse_usd(text)

    # Evidence tier is what the rubric actually cares about, expressed as a
    # deterministic fact rather than a judgment: can this be checked?
    if addrs or txs:
        evidence = "onchain"
    elif any(h in " ".join(links) for h in EXPLORERS) or "dune.com" in " ".join(links):
        evidence = "onchain-link"
    elif links:
        evidence = "external-link"
    else:
        evidence = "assertion"
    reasons.append(f"evidence tier: {evidence}")

    return {
        **post,
        "categories": [c for c, _ in cats[:3]],
        "category_strength": {c: s for c, s in cats},
        "evidence": evidence,
        "usd_magnitude": usd,
        "entities": {
            "tokens": tickers,
            "protocols": [],      # needs a registry or the model; left empty here
            "chains": chains,
            "orgs": [],
            "people": sorted(set(mentions))[:10],
            "contracts": addrs + txs,
        },
        "classify_reasons": reasons,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--explain", action="store_true")
    args = ap.parse_args()

    data = sys.stdin.read().strip()
    if not data:
        return 0
    if data.lstrip().startswith("["):
        posts = json.loads(data)
    elif "\n" in data and data.count("{") > 1:
        posts = [json.loads(l) for l in data.splitlines() if l.strip()]
    else:
        posts = [json.loads(data)]

    for p in posts:
        out = classify(p)
        if args.explain:
            print(f"\n{out.get('handle','?')}: {(out.get('text') or '')[:80]}")
            print(f"  categories: {out['categories']}")
            print(f"  evidence:   {out['evidence']}")
            print(f"  chains:     {out['entities']['chains']}")
            print(f"  tokens:     {out['entities']['tokens']}")
            print(f"  usd:        {out['usd_magnitude']}")
            for r in out["classify_reasons"]:
                print(f"    - {r}")
        else:
            out.pop("classify_reasons", None)
            print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
