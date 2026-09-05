#!/usr/bin/env python3
"""DefiLlama yields — the deterministic half of yield hunting.

X tells you a rate was *claimed*. This tells you what the pool actually pays.
That turns "is this real?" from a judgment call into a lookup, which is the
whole point of the tools/skill split in this repo.

The API is free, keyless, and returns ~17k pools with the one field that
matters most for quality: `apyBase` (organic, from fees/interest) split from
`apyReward` (emissions, which stop). A 40% pool that is 38% emissions is a
different asset from a 40% pool that is 38% base.

    python defillama.py fetch                       # cache pools.json
    python defillama.py scan --min-tvl 5000000      # find opportunities
    python defillama.py ceiling                     # the yield frontier by size
    python defillama.py verify --rate 9 --venue morpho
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

API = "https://yields.llama.fi/pools"
CACHE = Path(__file__).resolve().parent.parent / "vault" / "cache" / "llama-pools.json"
MAX_AGE_S = 3600


def fetch(force: bool = False) -> list[dict]:
    if not force and CACHE.exists() and time.time() - CACHE.stat().st_mtime < MAX_AGE_S:
        return json.loads(CACHE.read_text())["data"]
    req = urllib.request.Request(API, headers={"User-Agent": "alpha-radar/1.0"})
    with urllib.request.urlopen(req, timeout=45) as r:
        payload = json.loads(r.read())
    if payload.get("status") != "success":
        sys.exit(f"defillama returned status={payload.get('status')}")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(payload))
    return payload["data"]


def organic_ratio(p: dict) -> float | None:
    """Share of APY that survives emissions ending. None when unreported."""
    apy = p.get("apy")
    if not apy:
        return None
    base = p.get("apyBase")
    if base is None:
        return None
    return max(0.0, min(1.0, base / apy)) if apy else None


def stability(p: dict) -> float | None:
    """Current APY over its own 30d mean. ~1.0 is steady; 3.0 is a spike."""
    apy, mean = p.get("apy"), p.get("apyMean30d")
    if not apy or not mean:
        return None
    return apy / mean


def scan(pools: list[dict], *, min_tvl: float, min_apy: float, max_apy: float,
         stablecoin: bool | None, min_organic: float, chains: set[str] | None,
         top: int) -> list[dict]:
    """Opportunities, filtered on the things that make a rate trustworthy.

    The default bar is deliberately conservative: a rate you can still earn next
    month beats a higher one that is three days of emissions.
    """
    out = []
    for p in pools:
        apy, tvl = p.get("apy"), p.get("tvlUsd")
        if not apy or not tvl or tvl < min_tvl:
            continue
        if not (min_apy <= apy <= max_apy):
            continue
        if p.get("outlier"):
            continue
        if stablecoin is not None and bool(p.get("stablecoin")) is not stablecoin:
            continue
        if chains and p.get("chain", "").lower() not in chains:
            continue
        org = organic_ratio(p)
        if min_organic and (org is None or org < min_organic):
            continue
        st = stability(p)
        p = dict(p)
        p["_organic"] = org
        p["_stability"] = st
        # Rank: pay for durability, not headline. TVL is a floor, not a goal.
        score = apy * (org if org is not None else 0.5)
        if st is not None and st > 2.0:
            score *= 0.5                     # a spike is not an opportunity yet
        if p.get("ilRisk") == "yes":
            score *= 0.7
        p["_score"] = score
        out.append(p)
    return sorted(out, key=lambda x: -x["_score"])[:top]


DEFAULT_FLOORS = (1e6, 5e6, 1e7, 5e7, 1e8, 2e8, 5e8)


def ceiling(pools: list[dict], *, floors=DEFAULT_FLOORS, stablecoin: bool | None = True,
            organic_min: float = 0.9) -> list[dict]:
    """The yield frontier: the best rate actually available at each size.

    This is the most reusable artifact the data produces, and it is what makes a
    single quoted APY judgeable. "15% on a stablecoin" is not high or low on its
    own — it is unremarkable at $10m and does not exist at $200m.

    It also dissolves an argument. A capture run on 2026-09-04 concluded "no
    stablecoin pool above ~7% APY exists at meaningful size"; `scan` the same day
    showed 14.95% at 100% organic. Both were right: 7.04% is the ceiling at
    >=$200m, 14.95% at >=$10m. Neither number means anything without its floor,
    so report the curve, never a point.
    """
    rows = []
    pool_set = [p for p in pools
                if p.get("apy") and p.get("tvlUsd") and not p.get("outlier")
                and (stablecoin is None or bool(p.get("stablecoin")) is stablecoin)]
    for floor in floors:
        sub = [p for p in pool_set if p["tvlUsd"] >= floor]
        if not sub:
            continue
        top = max(sub, key=lambda p: p["apy"])
        org = [p for p in sub
               if (r := organic_ratio(p)) is not None and r >= organic_min]
        top_org = max(org, key=lambda p: p["apy"]) if org else None
        rows.append({
            "tvl_floor": floor, "pools": len(sub),
            "max_apy": top["apy"], "max_apy_pool": f"{top['project']} {top['symbol']}",
            "max_organic_apy": top_org["apy"] if top_org else None,
            "max_organic_pool": (f"{top_org['project']} {top_org['symbol']} "
                                 f"${top_org['tvlUsd']/1e6:.0f}m") if top_org else None,
        })
    return rows


def verify(pools: list[dict], *, rate: float, venue: str, tol: float) -> list[dict]:
    """Find pools matching a claimed rate at a named venue.

    A claim that matches nothing is not automatically false — it may be a new
    pool, or a venue DefiLlama does not index — but it does mean the claim is
    unverified, and the note should say so.
    """
    v = venue.lower()
    hits = []
    for p in pools:
        if v not in (p.get("project", "") + " " + p.get("symbol", "")
                     + " " + (p.get("poolMeta") or "")).lower():
            continue
        apy = p.get("apy")
        if apy is None:
            continue
        if abs(apy - rate) <= tol:
            hits.append(p)
    return sorted(hits, key=lambda x: -(x.get("tvlUsd") or 0))


def fmt(p: dict) -> str:
    org = p.get("_organic")
    st = p.get("_stability")
    return (f"{p['apy']:7.2f}%  {(p.get('tvlUsd') or 0)/1e6:8.1f}m  "
            f"{p['chain'][:10]:<10} {p['project'][:20]:<20} {p['symbol'][:24]:<24} "
            f"org={'—' if org is None else f'{org:.0%}':>4}  "
            f"stab={'—' if st is None else f'{st:.2f}':>5}  "
            f"{'STABLE' if p.get('stablecoin') else ''}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch").add_argument("--force", action="store_true")
    s = sub.add_parser("scan")
    s.add_argument("--min-tvl", type=float, default=3_000_000)
    s.add_argument("--min-apy", type=float, default=5)
    s.add_argument("--max-apy", type=float, default=200)
    s.add_argument("--min-organic", type=float, default=0.0)
    s.add_argument("--stable", dest="stablecoin", action="store_true", default=None)
    s.add_argument("--no-stable", dest="stablecoin", action="store_false")
    s.add_argument("--chains", default="")
    s.add_argument("--top", type=int, default=25)
    s.add_argument("--json", action="store_true")
    c = sub.add_parser("ceiling")
    c.add_argument("--stable", dest="stablecoin", action="store_true", default=True)
    c.add_argument("--all", dest="stablecoin", action="store_const", const=None)
    c.add_argument("--organic-min", type=float, default=0.9)
    c.add_argument("--json", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("--rate", type=float, required=True)
    v.add_argument("--venue", required=True)
    v.add_argument("--tol", type=float, default=2.0)
    args = ap.parse_args()

    pools = fetch(force=getattr(args, "force", False))

    if args.cmd == "fetch":
        print(f"{len(pools)} pools -> {CACHE}")
        return 0

    if args.cmd == "scan":
        chains = {c.strip().lower() for c in args.chains.split(",") if c.strip()}
        rows = scan(pools, min_tvl=args.min_tvl, min_apy=args.min_apy,
                    max_apy=args.max_apy, stablecoin=args.stablecoin,
                    min_organic=args.min_organic, chains=chains or None, top=args.top)
        if args.json:
            print(json.dumps(rows, indent=1))
            return 0
        print(f"{'APY':>7}  {'TVL':>10}  {'chain':<10} {'project':<20} {'symbol':<24} "
              f"organic stability")
        print("-" * 118)
        for p in rows:
            print(fmt(p))
        print(f"\n{len(rows)} pools. organic = share of APY from fees, not emissions; "
              f"stability = APY / its own 30d mean.")
        return 0

    if args.cmd == "ceiling":
        rows = ceiling(pools, stablecoin=args.stablecoin, organic_min=args.organic_min)
        if args.json:
            print(json.dumps(rows, indent=1))
            return 0
        label = "stablecoin" if args.stablecoin else "all"
        print(f"Yield frontier — {label} pools, organic = >={args.organic_min:.0%} apyBase\n")
        print(f"{'TVL floor':>11} {'pools':>6} {'max APY':>9} {'max ORGANIC':>12}  best organic pool")
        print("-" * 84)
        for r in rows:
            mo = f"{r['max_organic_apy']:.2f}%" if r["max_organic_apy"] else "—"
            print(f"{r['tvl_floor']/1e6:>9.0f}m {r['pools']:>6} {r['max_apy']:>8.2f}% "
                  f"{mo:>12}  {r['max_organic_pool'] or '—'}")
        print("\nA rate is only judgeable against its floor. Quote both, never one.")
        return 0

    hits = verify(pools, rate=args.rate, venue=args.venue, tol=args.tol)
    if not hits:
        print(f"UNVERIFIED — no pool at {args.venue} within ±{args.tol} of {args.rate}%")
        return 1
    print(f"{len(hits)} matching pool(s) — claim of {args.rate}% at {args.venue}:")
    for p in hits[:10]:
        print("  " + fmt(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
