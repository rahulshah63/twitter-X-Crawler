#!/usr/bin/env python3
"""Score a capture arm against a hand-built gold set.

Answers one question: which way of reading X actually returns the posts?
Guessing at this is expensive — the first live timeline arm scored 4/11 purely
because a scroll-round cap ended the account early, which no amount of reasoning
about selectors would have surfaced.

    # build a gold set from a digest that cites permalinks
    python eval_capture.py gold --from-md ~/Downloads/digest.md --handle blknoiz06 \
        --window 2026-09-03T06:21Z 2026-09-04T03:08Z -o evals/blknoiz06.json

    # score a candidates.jsonl (or any jsonl carrying status_id) against it
    python eval_capture.py score --gold evals/blknoiz06.json \
        --arm timeline=vault/raw/<run>/candidates.jsonl

**The gold set has two tiers and they must never be conflated.** A digest that
cites 11 permalinks while claiming 38 posts gives 11 hard must-recalls and a soft
count target of 38. Reporting 11/11 as "38/38" would be a lie, so `score` prints
both and labels which is which.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import snowflake  # noqa: E402


def build_gold(md: Path, handle: str, window: tuple[str, str] | None,
               claimed: int | None) -> dict:
    text = md.read_text()
    h = handle.lstrip("@")
    ids = sorted(set(re.findall(rf"x\.com/{re.escape(h)}/status/(\d+)", text)))
    return {
        "handle": "@" + h,
        "source_doc": md.name,
        "window": {"start": window[0], "end": window[1]} if window else None,
        "hard_permalinks": ids,
        "claimed_total": claimed,
        "note": ("hard_permalinks are must-recall. claimed_total is a COUNT "
                 "target only — the doc cites fewer permalinks than it claims "
                 "posts, so recall against the permalinks is the pass/fail "
                 "metric and the count is context."),
    }


FIELDS = ("url", "posted_at", "text", "verified", "quoted_handle",
          "is_quote", "is_repost", "is_pinned", "truncated")
METRICS = ("replies", "reposts", "likes", "views")


def load_arm(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        # accept either a bare post row or a worker `post` event
        rows.append(o.get("post", o) if isinstance(o, dict) else {})
    return [r for r in rows if r.get("status_id")]


def score_arm(rows: list[dict], gold: dict) -> dict:
    hard = set(gold["hard_permalinks"])
    got = {str(r["status_id"]) for r in rows}
    win = gold.get("window") or {}
    lo = hi = None
    if win.get("start") and win.get("end"):
        lo = datetime.fromisoformat(win["start"].replace("Z", "+00:00"))
        hi = datetime.fromisoformat(win["end"].replace("Z", "+00:00"))

    in_window = [r for r in rows
                 if lo is None or lo <= snowflake.to_dt(r["status_id"]) <= hi]

    filled = {f: 0 for f in FIELDS}
    mfilled = {m: 0 for m in METRICS}
    trunc = 0
    for r in rows:
        for f in FIELDS:
            if r.get(f) not in (None, "", []):
                filled[f] += 1
        m = r.get("metrics") or {}
        for k in METRICS:
            if m.get(k) is not None:
                mfilled[k] += 1
        if r.get("truncated"):
            trunc += 1

    n = max(len(rows), 1)
    return {
        "captured": len(rows),
        "in_window": len(in_window),
        "hard_recall": f"{len(hard & got)}/{len(hard)}",
        "hard_missing": sorted(hard - got),
        "count_vs_claimed": (f"{len(in_window)}/{gold['claimed_total']}"
                             if gold.get("claimed_total") else None),
        "truncated": trunc,
        "field_completeness": {f: round(filled[f] / n, 2) for f in FIELDS},
        "metric_completeness": {k: round(mfilled[k] / n, 2) for k in METRICS},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gold")
    g.add_argument("--from-md", required=True)
    g.add_argument("--handle", required=True)
    g.add_argument("--window", nargs=2, metavar=("START", "END"))
    g.add_argument("--claimed", type=int)
    g.add_argument("-o", "--out", required=True)

    s = sub.add_parser("score")
    s.add_argument("--gold", required=True)
    s.add_argument("--arm", action="append", required=True,
                   metavar="NAME=PATH", help="repeatable")
    s.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.cmd == "gold":
        gold = build_gold(Path(a.from_md).expanduser(), a.handle,
                          tuple(a.window) if a.window else None, a.claimed)
        out = Path(a.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(gold, indent=1))
        print(f"{len(gold['hard_permalinks'])} hard permalinks -> {out}")
        return 0

    gold = json.loads(Path(a.gold).expanduser().read_text())
    results = {}
    for spec in a.arm:
        name, _, path = spec.partition("=")
        results[name] = score_arm(load_arm(Path(path).expanduser()), gold)

    if a.json:
        json.dump(results, sys.stdout, indent=1)
        return 0

    print(f"gold: {gold['handle']}  hard={len(gold['hard_permalinks'])}"
          + (f"  claimed={gold['claimed_total']}" if gold.get("claimed_total") else ""))
    if gold.get("window"):
        print(f"window: {gold['window']['start']} -> {gold['window']['end']}")
    print()
    print(f"{'arm':<14} {'hard recall':>12} {'captured':>9} {'in-window':>10} "
          f"{'count':>9} {'trunc':>6}")
    print("-" * 68)
    for name, r in results.items():
        print(f"{name:<14} {r['hard_recall']:>12} {r['captured']:>9} "
              f"{r['in_window']:>10} {str(r['count_vs_claimed'] or '-'):>9} "
              f"{r['truncated']:>6}")
    for name, r in results.items():
        if r["hard_missing"]:
            print(f"\n{name} missed {len(r['hard_missing'])}:")
            for m in r["hard_missing"]:
                print(f"  {m}  {snowflake.to_dt(m).isoformat()}")
    print("\nhard recall is pass/fail; count is context only "
          "(the doc cites fewer permalinks than it claims posts).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
