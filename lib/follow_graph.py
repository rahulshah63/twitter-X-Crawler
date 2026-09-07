#!/usr/bin/env python3
"""Build a source list from the follow graph — the strongest discovery signal here.

Mention-based discovery (who your accounts talk about) is noisy: people mention
scammers, critics and jokes. Following is a deliberate, standing endorsement,
and **co-following** is stronger still: an account followed by 8 of your 10
trusted seeds is almost certainly worth reading, without anyone reading a single
post.

Selectors verified against live x.com on 2026-09-04 (x.com/<handle>/following):
  [data-testid="UserCell"]           one per account, ~26 rendered at a time
  a[href^="/"] inside the cell       -> /handle
  innerText lines                    -> [display_name, @handle, "Follow", bio]
  [data-testid="icon-verified"]      -> verified

    python follow_graph.py capture --seeds 0xKarim,econoar --profile-dir ../.profile
    python follow_graph.py analyze --vault ../vault --min-seeds 2
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

EXTRACT_USERS_JS = r"""
// SCOPED to primaryColumn on purpose. X renders a "Who to follow" module in
// the sidebar using the SAME [data-testid="UserCell"], so an unscoped query
// harvests X's recommendations as if they were the seed's follows. Verified on
// /econoar/following: 48 cells total, 45 real, 3 sidebar (Cristiano, joerogan,
// ethereum). Worse than the 6% noise implies — the suggestions are the same on
// every seed's page, so they look like accounts followed by ALL the seeds and
// rank top of the co-following list. Two of our first seven candidates were
// X's suggestions localized to the viewer, not follows at all.
() => Array.from(document.querySelectorAll(
    '[data-testid="primaryColumn"] [data-testid="UserCell"]')).map(c => {
  const a = c.querySelector('a[href^="/"]');
  const href = a ? a.getAttribute('href') : null;
  if (!href || !/^\/[A-Za-z0-9_]{1,15}$/.test(href)) return null;
  const lines = c.innerText.split('\n').filter(Boolean);
  // The Follow/Following button sits between the handle and the bio, so the bio
  // is whatever follows it rather than a fixed index.
  const btn = lines.findIndex(l => /^(Follow|Following|Pending)$/.test(l));
  return {
    handle: '@' + href.slice(1),
    display_name: lines[0] || null,
    bio: (btn >= 0 ? lines.slice(btn + 1).join(' ') : lines.slice(2).join(' ')).slice(0, 280),
    verified: !!c.querySelector('[data-testid="icon-verified"]'),
  };
}).filter(Boolean)
"""

# Bio keywords that mark an account as first-party to something — the kind of
# account whose unverifiable claims are still worth a note.
FIRST_PARTY = [
    "founder", "co-founder", "cofounder", "ceo", "cto", "core dev",
    "core contributor", "building", "eng at", "engineer at", "researcher",
    "protocol", "labs", "foundation", "dao", "contributor",
]
INVESTOR = ["partner", "investor", "vc", "angel", "capital", "ventures", "fund"]
ANALYST = ["analyst", "research", "onchain", "data", "dune", "quant"]
NOISE_BIO = ["signals", "calls", "gems", "100x", "pump", "shill", "promo",
             "dm for", "paid group", "vip", "telegram"]


def human_pause(lo: float, hi: float) -> None:
    time.sleep(random.uniform(lo, hi))


EXIT_OK, EXIT_ERR, EXIT_SESSION, EXIT_CHALLENGED, EXIT_RATELIMIT = 0, 1, 2, 3, 4

LIB = Path(__file__).resolve().parent
DIAGNOSE_JS = (LIB / "diagnose.js").read_text()
sys.path.insert(0, str(LIB))
import browser as browser_id                                     # noqa: E402


def _state_file(out: Path) -> Path:
    return out / "graph" / "follows_state.json"


def _load_state(out: Path) -> dict:
    f = _state_file(out)
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return {}


def _stamp(out: Path, seed: str, n: int) -> None:
    """Record the visit immediately, per seed.

    Flushed after every seed rather than at the end of the run, so a crash
    costs one account instead of the whole rotation — and, as with the capture
    high-water mark, a visit that found NOTHING is still recorded. Stamping
    only on success is what let a handful of accounts monopolise every slot
    forever.
    """
    st = _load_state(out)
    st[seed.lower()] = {"last_ok": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "count": n}
    _state_file(out).write_text(json.dumps(st, indent=1, sort_keys=True))


def _due_seeds(out: Path, roster: Path, limit: int) -> list[str]:
    """The `limit` least-recently-crawled handles from the roster.

    Follows change slowly, so there is no cadence to respect — staleness order
    is the whole policy. Never-crawled sorts first.
    """
    import yaml
    accounts = yaml.safe_load(roster.read_text()).get("accounts") or []
    handles = [str(a["handle"]).lstrip("@") for a in accounts]
    st = _load_state(out)
    handles.sort(key=lambda h: (st.get(h.lower(), {}).get("last_ok") or "", h.lower()))
    return handles[:limit]


def capture(args: argparse.Namespace) -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("playwright missing")

    out = Path(args.vault).expanduser()
    (out / "graph").mkdir(parents=True, exist_ok=True)
    path = out / "graph" / "follows.jsonl"

    if args.roster:
        seeds = _due_seeds(out, Path(args.roster).expanduser(), args.limit)
        if not seeds:
            print("no seeds in roster")
            return EXIT_OK
        print(f"rotation: {len(seeds)} stalest of the roster -> "
              + ", ".join("@" + s for s in seeds))
    else:
        seeds = [s.strip().lstrip("@") for s in (args.seeds or "").split(",") if s.strip()]
    if not seeds:
        sys.exit("give --seeds or --roster")

    edge_kind = "follows" if args.direction == "following" else "followed_by"
    total = 0

    # Share capture's page-load budget. This crawler had NO governor at all: a
    # 40-account sweep spent ~40 unbudgeted profile loads with heavy scrolling
    # while capture was carefully staying under 90/hour, and an HTTP 429
    # mid-sweep would have gone unnoticed. The budget lives in
    # vault/state/governor.json and is a ROLLING hour shared by both jobs, so
    # a sweep now competes with capture for the same allowance rather than
    # running beside it invisibly.
    sys.path.insert(0, str(LIB))
    import governor as gov
    budget = gov.Governor(out, args.budget)
    rl_hits = 0

    with sync_playwright() as p:
        # A server has no authenticated `.profile` — it authenticates from an
        # exported storage_state. Without this branch a scheduled crawl ran
        # against a logged-out browser and wrote zero follows while exiting 0.
        browser = None
        ident = browser_id.context_args(p, viewport={"width": 1280, "height": 1400})
        if args.storage_state:
            browser = p.chromium.launch(headless=args.headless,
                                        args=browser_id.LAUNCH_ARGS)
            ctx = browser.new_context(storage_state=args.storage_state, **ident)
        else:
            ctx = p.chromium.launch_persistent_context(
                str(Path(args.profile_dir).expanduser()),
                headless=args.headless, args=browser_id.LAUNCH_ARGS, **ident)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        with path.open("a") as fh:
            for seed in seeds:
                ok, why = budget.allow()
                if not ok:
                    print(f"  stopping early: {why}", file=sys.stderr)
                    break
                budget.charge(1)
                page.goto(f"https://x.com/{seed}/{args.direction}",
                          wait_until="domcontentloaded")
                try:
                    page.wait_for_selector('[data-testid="UserCell"]', timeout=15000)
                except Exception:
                    # Use the SAME probe the capture path uses, so a throttle is
                    # named a throttle. Lumping "protected, rate-limited, or
                    # logged out" together hid a whole-run failure inside a
                    # per-account one: a logged-out session yields no UserCell
                    # on EVERY seed, so the run reported "0 follows" and exited
                    # 0 — indistinguishable from a roster of private accounts.
                    st = {}
                    try:
                        st = page.evaluate(DIAGNOSE_JS) or {}
                    except Exception:
                        pass

                    if st.get("challenge"):
                        print(f"  CHALLENGED at @{seed} — stopping. Retrying a "
                              f"challenge is how it becomes a ban.", file=sys.stderr)
                        ctx.close()
                        if browser:
                            browser.close()
                        return EXIT_CHALLENGED

                    if st.get("rateLimited"):
                        rl_hits += 1
                        sleep_s, abort = budget.rate_limited()
                        print(f"  rate limited at @{seed} (hit {rl_hits}) — "
                              f"backing off {sleep_s:.0f}s", file=sys.stderr)
                        if abort:
                            print("  aborting: X is actively pushing back",
                                  file=sys.stderr)
                            ctx.close()
                            if browser:
                                browser.close()
                            return EXIT_RATELIMIT
                        time.sleep(sleep_s)
                        _stamp(out, seed, 0)
                        continue

                    if st.get("loginWall") or not st.get("loggedIn"):
                        print(f"  SESSION DEAD at @{seed} — refusing to crawl "
                              f"the rest and report zeros as a result.",
                              file=sys.stderr)
                        ctx.close()
                        if browser:
                            browser.close()
                        return EXIT_SESSION

                    why = "protected" if st.get("protected") else "no UserCell"
                    print(f"  {seed}: {why}", file=sys.stderr)
                    _stamp(out, seed, 0)     # a refusal is still a visit
                    continue

                # Stated following count, so truncation is visible rather than
                # silent. Every seed previously stopped at ~73 and nobody could
                # tell whether that was the real list or the crawler giving up.
                try:
                    stated = page.evaluate(r"""() => {
                        const a = document.querySelector('a[href$="/following"]');
                        const m = a && a.innerText.match(/([\d,.]+)\s*([KM])?/i);
                        if (!m) return null;
                        let n = parseFloat(m[1].replace(/,/g, ''));
                        const s = (m[2] || '').toUpperCase();
                        if (s === 'K') n *= 1e3;
                        if (s === 'M') n *= 1e6;
                        return Math.round(n);
                    }""")
                except Exception:
                    stated = None

                seen: set[str] = set()
                stalls = 0
                # End of list = no new accounts AND the page has stopped growing.
                # New accounts alone is not enough (X paginates in bursts) and a
                # frozen scroll alone is not enough (a slow fetch looks identical).
                # Measured on /econoar/following: 107 accounts, then scrollY and
                # scrollHeight both freeze and nothing more ever loads —
                # **X caps a third party's view of a following list at ~107**,
                # so a seed returning ~107 is complete, not truncated.
                stall_limit = 6
                last_h = -1
                while len(seen) < args.max_per_seed and stalls < stall_limit:
                    human_pause(1.4, 2.8)
                    batch = page.evaluate(EXTRACT_USERS_JS)
                    new = 0
                    for u in batch:
                        if u["handle"] in seen:
                            continue
                        seen.add(u["handle"])
                        new += 1
                        fh.write(json.dumps({
                            "seed": f"@{seed}", "kind": edge_kind,
                            "captured_at": datetime.now(timezone.utc).isoformat(),
                            **u}) + "\n")
                    fh.flush()
                    h = page.evaluate("() => document.documentElement.scrollHeight")
                    stalls = (stalls + 1) if (new == 0 and h == last_h) else 0
                    last_h = h
                    page.mouse.wheel(0, random.randint(900, 1600))

                total += len(seen)
                note = ""
                if stated and len(seen) < stated * 0.9:
                    note = (f"  [X shows only {len(seen)} of ~{stated} to a "
                            f"third party]")
                elif stalls >= stall_limit and len(seen) >= 100:
                    note = "  [hit X's ~107 third-party ceiling]"
                print(f"  @{seed}: {len(seen)} {edge_kind}"
                      + (f" (stated ~{stated})" if stated else "") + note)
                _stamp(out, seed, len(seen))
                human_pause(3.0, 7.0)   # follow pages rate-limit harder than search
        ctx.close()
        if browser:
            browser.close()

    print(f"\n{total} edges -> {path}  "
          f"[budget {budget.spent()}/{args.budget} per rolling hour"
          + (f", {rl_hits} rate-limit hits" if rl_hits else "") + "]")
    return EXIT_OK


def bio_tags(bio: str) -> list[str]:
    low = (bio or "").lower()
    tags = []
    if any(k in low for k in FIRST_PARTY): tags.append("first-party")
    if any(k in low for k in INVESTOR):    tags.append("investor")
    if any(k in low for k in ANALYST):     tags.append("analyst")
    if any(k in low for k in NOISE_BIO):   tags.append("promo")
    return tags


def analyze(args: argparse.Namespace) -> int:
    out = Path(args.vault).expanduser()
    path = out / "graph" / "follows.jsonl"
    if not path.exists():
        sys.exit(f"no {path} — run `capture` first")

    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    seeds = sorted({r["seed"] for r in rows})

    followed_by: dict[str, set] = defaultdict(set)
    meta: dict[str, dict] = {}
    for r in rows:
        if r["kind"] != "follows":
            continue
        followed_by[r["handle"]].add(r["seed"])
        meta.setdefault(r["handle"], r)

    # Co-following count is the ranking signal. Drop anything only one seed
    # follows — that is a personal follow, not a consensus source.
    ranked = sorted(
        ((h, s) for h, s in followed_by.items() if len(s) >= args.min_seeds),
        key=lambda kv: -len(kv[1]))

    already = set()
    lp = out / "graph" / "sourced.txt"
    if lp.exists():
        already = {l.strip() for l in lp.read_text().splitlines() if l.strip()}

    lines = ["---", "type: map", "title: Follow graph",
             f"seeds: {len(seeds)}", f"candidates: {len(ranked)}",
             f"updated: {datetime.now(timezone.utc).date().isoformat()}", "---", "",
             "# Follow graph", "",
             f"Co-following overlap across {len(seeds)} seed accounts: "
             f"{', '.join(seeds)}.", "",
             "Following is a standing endorsement, so overlap is a much cleaner",
             "discovery signal than mentions. An account followed by many seeds is",
             "worth adding to the source list before anyone reads a single post.",
             "",
             "`promo` tags are bio-based and mean *exclude* — signal-seller",
             "language. They are flagged, not filtered, because the bio heuristic",
             "is crude and you should eyeball it.", "",
             "```mermaid", "graph LR"]

    for s in seeds:
        lines.append(f'    {s.lstrip("@").replace("-","_")}(["{s}"]):::seed')
    for h, ss in ranked[: args.top]:
        node = "c_" + h.lstrip("@").replace("-", "_")
        tags = bio_tags(meta[h].get("bio", ""))
        cls = "promo" if "promo" in tags else ("firstparty" if "first-party" in tags else "cand")
        lines.append(f'    {node}["{h}<br/>{len(ss)}/{len(seeds)}"]:::{cls}')
        for s in sorted(ss):
            lines.append(f'    {s.lstrip("@").replace("-","_")} --> {node}')
    lines += [
        "    classDef seed fill:#1f3a5d,stroke:#3d7ab8,color:#fff",
        "    classDef firstparty fill:#0b5d3b,stroke:#0f8a58,color:#fff",
        "    classDef cand fill:#333,stroke:#666,color:#ccc",
        "    classDef promo fill:#5d1f1f,stroke:#a33,color:#fff",
        "```", "",
        "## Candidates by overlap", "",
        "| Account | Seeds | Tags | Bio | New? |", "|---|---|---|---|---|"]
    for h, ss in ranked[: args.top]:
        m = meta[h]
        tags = bio_tags(m.get("bio", "")) or ["—"]
        lines.append(f"| {h} | {len(ss)}/{len(seeds)} | {', '.join(tags)} | "
                     f"{(m.get('bio') or '')[:70].replace('|','/')} | "
                     f"{'' if h in already else 'new'} |")

    lines += ["", "## Suggested query block", "",
              "Paste into `config/queries.yaml` as a tier-3 query. Author sets",
              "outperform every keyword list in this pipeline.", "", "```yaml",
              "  - name: cofollowed-core", "    tier: 3", "    min_faves: 0",
              "    q: '(" + " OR ".join(
                  f"from:{h.lstrip('@')}" for h, _ in ranked[:12]
                  if "promo" not in bio_tags(meta[h].get("bio", ""))
              ) + ") -filter:replies'", "```", ""]

    dest = out / "wiki" / "follow-graph.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines))
    print(f"wrote {dest}  ({len(ranked)} candidates >= {args.min_seeds} seeds)")
    for h, ss in ranked[:15]:
        print(f"  {len(ss)}/{len(seeds)}  {h:<20} {', '.join(bio_tags(meta[h].get('bio','')))}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("capture")
    c.add_argument("--seeds", help="comma-separated handles (or use --roster)")
    c.add_argument("--roster", help="accounts.yaml — crawl the stalest --limit of it")
    c.add_argument("--limit", type=int, default=8,
                   help="with --roster: how many accounts this run (default 8)")
    c.add_argument("--budget", type=int, default=90,
                   help="max page loads per ROLLING hour, SHARED with capture "
                        "via vault/state/governor.json")
    c.add_argument("--storage-state",
                   default=os.environ.get("ALPHA_X_STORAGE_STATE") or None,
                   help="exported session JSON; required on a server, which has "
                        "no authenticated browser profile. Defaults to "
                        "$ALPHA_X_STORAGE_STATE.")
    c.add_argument("--direction", choices=["following", "followers"], default="following")
    c.add_argument("--profile-dir", default="./.profile")
    c.add_argument("--vault", default="./vault")
    c.add_argument("--max-per-seed", type=int, default=400)
    c.add_argument("--headless", action="store_true")

    a = sub.add_parser("analyze")
    a.add_argument("--vault", default="./vault")
    a.add_argument("--min-seeds", type=int, default=2)
    a.add_argument("--top", type=int, default=40)

    args = ap.parse_args()
    return capture(args) if args.cmd == "capture" else analyze(args)


if __name__ == "__main__":
    raise SystemExit(main())
