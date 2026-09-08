#!/usr/bin/env python3
"""Print a classified jsonl stream as a shortlist, newest first.

    alpha classify < queue.jsonl | alpha shortlist --top 15

This replaced the `rank.py` stage on 2026-09-08. There is no score and no
`--min-rank`: ordering is recency, and the only filters are ones a reader can
state — a handle, a category, an evidence class. A queue sorted by a number
nobody can explain is worse than one sorted by time, and the old number was
demonstrably wrong (top rank in one 24h window was a 425-view promo).
"""

from __future__ import annotations

import argparse
import json
import sys


def rows(stream):
    for line in stream:
        line = line.strip()
        if line:
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--handle", action="append", help="only these (repeatable)")
    ap.add_argument("--category", action="append", help="only these (repeatable)")
    ap.add_argument("--evidence", action="append",
                    help="onchain | external-link | assertion (repeatable)")
    ap.add_argument("--json", action="store_true", help="emit jsonl, not a table")
    args = ap.parse_args()

    out = []
    for r in rows(sys.stdin):
        cats = r.get("categories") or []
        if args.handle and r.get("handle") not in args.handle:
            continue
        if args.category and not set(cats) & set(args.category):
            continue
        if args.evidence and r.get("evidence") not in args.evidence:
            continue
        out.append(r)

    out.sort(key=lambda r: r.get("posted_at") or "", reverse=True)
    out = out[:args.top]

    if args.json:
        for r in out:
            print(json.dumps(r))
        return 0

    for r in out:
        cats = ",".join(r.get("categories") or []) or "-"
        txt = (r.get("text") or "")[:66].replace("\n", " ")
        print(f"{(r.get('posted_at') or '')[:16]}  {r.get('handle', ''):<18} "
              f"{(r.get('evidence') or '-'):<14} {cats:<22} {txt}")
    if not out:
        print("nothing matched", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
