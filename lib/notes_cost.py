#!/usr/bin/env python3
"""What the note pass has cost, and how well the prompt cache is working.

    ./bin/alpha notes cost
    ./bin/alpha notes cost --price-in 1.25 --price-cached 0.125 --price-out 10

Reads the `analysed …` lines `notes analyze` writes to vault/notes.log, so it
reports what actually happened rather than an estimate.

**Prices are NOT hardcoded.** Per-model rates change and a stale number in a
cost report is worse than no number — it reads as authoritative. Pass the rates
from the provider's own pricing page; without them this reports tokens only.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

# analysed 12/12 · 41234 tokens, 21096 from cache (51% cached) · provider=… model=…
LINE = re.compile(
    r"analysed (\d+)/(\d+) · (\d+) tokens(?:, (\d+) from cache)?"
    r"(?: \(\d+% cached\))? · provider=(\S+) model=(\S+)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./vault")
    ap.add_argument("--log", help="default: <vault>/notes.log")
    ap.add_argument("--price-in", type=float,
                    help="USD per 1M uncached input tokens")
    ap.add_argument("--price-cached", type=float,
                    help="USD per 1M CACHED input tokens")
    ap.add_argument("--price-out", type=float,
                    help="USD per 1M output tokens")
    ap.add_argument("--since-run", type=int, metavar="N",
                    help="only the last N runs — use this after a prompt "
                         "change, which resets the cache")
    args = ap.parse_args()

    # `notes analyze` writes its summary to STDERR, and run_notes.sh routes
    # stderr to notes.err — so the line lives there, not in notes.log. Read
    # both rather than making the caller know that.
    vault = Path(args.vault)
    logs = ([Path(args.log)] if args.log
            else [vault / "notes.log", vault / "notes.err"])
    text = ""
    found = [p for p in logs if p.exists()]
    if not found:
        print(f"none of {', '.join(str(p) for p in logs)} exist")
        return 1
    for p in found:
        text += p.read_text(errors="replace") + "\n"

    # DEDUPE by line. run_notes.sh tees analyze's stderr so the summary lands in
    # BOTH notes.log and notes.err, and reading both counted the 76-post
    # backfill twice — 773,458 tokens reported against a real 483,846. A cost
    # report that overstates by 60% is worse than none.
    runs, seen = [], set()
    for line in text.splitlines():
        m = LINE.search(line)
        if m:
            key = m.group(0)
            if key in seen:
                continue
            seen.add(key)
            ok, total, toks, cached, prov, model = m.groups()
            runs.append({"ok": int(ok), "posts": int(total), "tokens": int(toks),
                         "cached": int(cached or 0), "provider": prov,
                         "model": model})
    if not runs:
        print("no `analysed …` lines in the log yet")
        return 0

    # A prompt change invalidates the cache, so an all-time average mixes runs
    # that could never have cached with runs that do. Reporting one number
    # across that boundary understates the current rate badly — it read 6% while
    # a live probe showed 99%. `--since-run` reports only the tail.
    if args.since_run:
        runs = runs[-args.since_run:]

    posts = sum(r["ok"] for r in runs)
    attempted = sum(r["posts"] for r in runs)
    tokens = sum(r["tokens"] for r in runs)
    cached = sum(r["cached"] for r in runs)
    models = sorted({r["model"] for r in runs})

    # Where did caching START working? The first run with a hit marks the
    # prompt version currently in force.
    first_hit = next((i for i, r in enumerate(runs) if r["cached"] > 0), None)

    print(f"NOTE PASS COST — {len(runs)} run(s), {posts} of {attempted} posts "
          f"analysed")

    # A run that is KILLED never prints its summary, so its tokens are invisible
    # here. The first backfill leg was SIGTERM'd at 202/258 and 164 notes exist
    # that no `analysed` line accounts for. Reconcile against the notes actually
    # on disk rather than letting the log imply it is the whole story.
    on_disk = len(list((vault / "posts").glob("*/*.md"))) if (vault / "posts").exists() else 0
    if on_disk > posts:
        gap = on_disk - posts
        rate = tokens // posts if posts else 0
        print(f"  ⚠ {on_disk} notes on disk but only {posts} in the log — "
              f"{gap} unaccounted.")
        print(f"    A killed run never prints its summary. At the measured "
              f"{rate:,}/post that is ~{gap * rate // 1000}k more tokens,")
        print(f"    so the true total is nearer ~{(tokens + gap * rate) // 1000}k.")
    print(f"  model(s)            {', '.join(models)}")
    print(f"  tokens total        {tokens:,}")
    print(f"  from cache          {cached:,}"
          f"{f'  ({100*cached//tokens}%)' if tokens else ''}")
    print(f"  billed at full rate {tokens - cached:,}")
    if posts:
        print(f"  per post            {tokens // posts:,} tokens "
              f"({(100 * cached // tokens) if tokens else 0}% of it cached)")

    # Cache health, per run, so a regression is visible rather than averaged away
    print("\n  cache rate by run, oldest first:")
    for i, r in enumerate(runs[-12:]):
        pct = 100 * r["cached"] // r["tokens"] if r["tokens"] else 0
        bar = "█" * (pct * 20 // 100) + "·" * (20 - pct * 20 // 100)
        print(f"    {r['posts']:>4} posts  {r['tokens']:>7,} tok  {bar} {pct:>3}%")
    if first_hit is not None and first_hit > 0:
        stale = runs[:first_hit]
        st = sum(r["tokens"] for r in stale)
        print(f"\n  ⚠ the first {len(stale)} run(s) ({st:,} tokens) NEVER cached.")
        print(f"    A prompt change resets the cache, and the vocabulary block "
              f"lived in the")
        print(f"    user message until 2026-09-08 — which cannot cache at all. "
              f"The all-time")
        print(f"    average is therefore not the current rate; use --since-run.")
    live = [r for r in runs if r["cached"] > 0]
    if live:
        lt = sum(r["tokens"] for r in live); lc = sum(r["cached"] for r in live)
        print(f"\n  CURRENT rate, runs that cached at all: "
              f"{100 * lc // lt}% of {lt:,} tokens")

    if args.price_in and args.price_out:
        pc = args.price_cached if args.price_cached is not None else args.price_in
        # The log carries prompt+completion summed, so output tokens are not
        # separable. Attribute the uncached remainder to input, which is the
        # conservative direction: input is the cheaper rate, so a real bill is
        # slightly higher than this, never lower.
        full = (tokens - cached) / 1e6 * args.price_in
        chd = cached / 1e6 * pc
        print(f"\n  ESTIMATE at your rates (in ${args.price_in}/M, "
              f"cached ${pc}/M):")
        print(f"    ${full + chd:,.2f} total   ${(full + chd) / max(posts,1):.4f} per post")
        naive = tokens / 1e6 * args.price_in
        print(f"    without the cache this would be ${naive:,.2f} "
              f"— saved ${naive - (full + chd):,.2f}")
        print(f"    NOTE: the log sums prompt+completion, so output tokens are "
              f"billed here at the INPUT rate. Real bill is slightly higher.")
    else:
        print("\n  pass --price-in/--price-cached/--price-out for a dollar figure;"
              "\n  rates are deliberately not hardcoded because they change.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
