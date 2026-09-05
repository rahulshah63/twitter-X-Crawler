#!/usr/bin/env python3
"""Round two — turn round one's entities back into queries.

The single-pass pipeline throws away its own best lead. `classify.py` already
extracts tickers, chains, handles and contracts from every captured post, and
then nothing reads them. But the first sweep surfaces *names*; the second sweep
surfaces the alpha behind them. A post saying "saturn_credit is at the centre of
the Monad + Pendle trade" is a pointer, and the thing it points at is the story.

Two modes, both deterministic — they emit query text, they do not judge:

    python expand.py discover < classified.jsonl    # what is this thing?
    python expand.py counter  < classified.jsonl    # what is wrong with it?

`counter` is the mandatory half. Searching only for confirmation of what you
just found is how a capture run talks itself into a narrative; the contradiction
is usually worth more than the original find.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter

# Handles that are noise as search subjects: the poster themselves, and the
# household names that return a million results about nothing in particular.
STOP_HANDLES = {
    "@elonmusk", "@vitalikbuterin", "@cz_binance", "@saylor", "@realdonaldtrump",
    "@coinbase", "@binance", "@x", "@grok",
}
STOP_TICKERS = {
    "$BTC", "$ETH", "$USD", "$USDT", "$USDC", "$SOL", "$BNB", "$XRP", "$DOGE",
}
# A chain is context, not a subject — "Sui" alone returns the ecosystem account.
# It earns a query only when paired with a mechanism term.
MECHANISM = "(APY OR APR OR TVL OR vault OR pool OR points OR incentives)"

ADVERSARIAL = ('(exploit OR exploited OR rug OR rugged OR scam OR "wash trade" '
               'OR insolvent OR "bad debt" OR depeg OR concerns OR warning '
               'OR "be careful" OR paused)')


# Protocol names that are ordinary English words. "Current" + APY still returns
# people saying "current APY", so a generic name needs a second anchor — the
# chain it was seen on — or the query is worthless.
GENERIC_NAMES = {
    "current", "spark", "morpho", "saturn", "pendle", "level", "resolv",
    "silo", "maker", "sky", "compound", "shadow", "feather", "gauntlet",
    "base", "arc", "echo", "usual", "beefy", "harvest", "origin", "term",
}


def harvest(rows: list[dict]) -> dict[str, Counter]:
    """Entities worth a second look, weighted by how often they appeared.

    Weighting matters: a name three different accounts mention independently is a
    better round-two subject than one mentioned three times by the same account.
    """
    out = {"tickers": Counter(), "handles": Counter(), "protocols": Counter(),
           "chains": Counter(), "contracts": Counter()}
    seen_by: dict[str, set] = {}
    # subject -> chains it was seen alongside, used to disambiguate generic names
    out["_co_chain"] = {}

    for r in rows:
        author = (r.get("handle") or "").lower()
        ent = r.get("entities") or {}
        for t in ent.get("tokens") or []:
            if t.upper() not in STOP_TICKERS:
                seen_by.setdefault(("tickers", t), set()).add(author)
        for c in ent.get("chains") or []:
            seen_by.setdefault(("chains", c), set()).add(author)
        row_chains = [c for c in (ent.get("chains") or [])]
        for p in (ent.get("protocols") or []) + (ent.get("orgs") or []):
            seen_by.setdefault(("protocols", p), set()).add(author)
            if row_chains:
                out["_co_chain"].setdefault(p, set()).update(row_chains)
        for a in ent.get("contracts") or []:
            seen_by.setdefault(("contracts", a), set()).add(author)
        for m in r.get("mentions") or []:
            ml = m.lower()
            if ml != author and ml not in STOP_HANDLES:
                seen_by.setdefault(("handles", m), set()).add(author)

    for (bucket, name), authors in seen_by.items():
        out[bucket][name] = len(authors)      # distinct-author count, not raw count
    return out


def anchor_for(name: str, h: dict) -> str:
    """A generic protocol name needs its chain attached or the query is noise."""
    if name.lower() not in GENERIC_NAMES:
        return ""
    chains = sorted(h.get("_co_chain", {}).get(name, []))
    return f' ({" OR ".join(chains)})' if chains else " (DeFi OR onchain OR protocol)"


def discover_queries(h: dict[str, Counter], *, top: int, min_authors: int) -> list[dict]:
    """Round-two queries: what is this thing, and is it paying anything."""
    qs: list[dict] = []

    for name, n in h["handles"].most_common(top):
        if n < min_authors:
            continue
        bare = name.lstrip("@")
        qs.append({"subject": name, "kind": "handle-about",
                   "q": f'({name} OR "{bare}") {MECHANISM} -filter:replies'})
        qs.append({"subject": name, "kind": "handle-firstparty",
                   "q": f'from:{bare} -filter:replies'})

    for name, n in h["protocols"].most_common(top):
        if n < min_authors:
            continue
        qs.append({"subject": name, "kind": "protocol",
                   "q": f'"{name}"{anchor_for(name, h)} {MECHANISM} -filter:replies'})

    for name, n in h["tickers"].most_common(top):
        if n < min_authors:
            continue
        qs.append({"subject": name, "kind": "ticker",
                   "q": f'{name} {MECHANISM} -filter:replies'})

    # A contract address is the highest-precision query on X: almost nobody
    # pastes one casually, so hits are people actually discussing that contract.
    for name, n in h["contracts"].most_common(top):
        qs.append({"subject": name, "kind": "contract", "q": f'"{name}"'})

    return qs


def counter_queries(h: dict[str, Counter], *, top: int, min_authors: int) -> list[dict]:
    """The mandatory adversarial sweep — search for the case against."""
    qs: list[dict] = []
    subjects: list[str] = []
    for bucket in ("protocols", "handles", "tickers"):
        for name, n in h[bucket].most_common(top):
            if n >= min_authors:
                subjects.append(name)
    for s in subjects:
        term = f'"{s.lstrip("@")}"' if not s.startswith("$") else s
        qs.append({"subject": s, "kind": "counter",
                   "q": f'{term}{anchor_for(s, h)} {ADVERSARIAL} -filter:replies'})
    return qs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["discover", "counter", "entities"])
    ap.add_argument("--top", type=int, default=8,
                    help="max subjects per bucket (keep small — every query is a page load)")
    ap.add_argument("--min-authors", type=int, default=1,
                    help="require this many DISTINCT accounts to have named the subject")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    data = sys.stdin.read().strip()
    rows = ([json.loads(l) for l in data.splitlines() if l.strip()]
            if not data.lstrip().startswith("[") else json.loads(data))
    h = harvest(rows)

    if args.mode == "entities":
        for bucket, c in h.items():
            if bucket.startswith("_") or not c:
                continue
            print(f"\n{bucket}:")
            for name, n in c.most_common(args.top):
                print(f"  {n:>2} author(s)  {name}")
        return 0

    qs = (discover_queries if args.mode == "discover" else counter_queries)(
        h, top=args.top, min_authors=args.min_authors)
    if args.json:
        print(json.dumps(qs, indent=1))
    else:
        for q in qs:
            print(f"[{q['kind']:<18}] {q['subject']:<22} {q['q']}")
        print(f"\n{len(qs)} round-two queries from {len(rows)} posts", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
