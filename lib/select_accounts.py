#!/usr/bin/env python3
"""Turn the follow graph into config/accounts.yaml — the capture roster.

Ranking, in priority order:

  1. **Curated** — handles a human or a prior successful run named. These are
     tier 1 and are never dropped by a score.
  2. **Co-following** — how many trusted seeds follow them. A standing
     endorsement from several trusted accounts, which is a far stronger signal
     than a mention: people mention scammers, critics and jokes.
  3. **Bio tags** — `first-party` / `analyst` / `investor` up, `promo` out.

    python select_accounts.py --vault ../vault --top 300 -o ../config/accounts.yaml
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from follow_graph import bio_tags

# Tier 1 seeds and handles the Chrome-harness runs surfaced as producing signal.
# Grouped by what they actually produce, because the capture roster carries the
# same signal_type labels the query tiers do.
# THE WHITELIST. 20 accounts, hand-picked, and the only accounts captured.
#
# Deliberately not derived from the follow graph. X caps a third party's view of
# a following list at ~107 accounts (measured), and its "Who to follow" sidebar
# uses the same UserCell markup as the real list — two of the first seven
# co-follow candidates turned out to be X's localized suggestions rather than
# follows. A short hand-audited list beats a long inferred one, and 20 accounts
# at ~11s each is a 4-minute cycle.
#
# Provenance: every name below produced signal in a capture run that was read
# end to end, not a name someone guessed at.
# THE WHITELIST — 50 accounts, and the only accounts captured.
#
# Deliberately hand-audited rather than derived. Two measured reasons: X caps a
# third party's view of a following list at ~107 accounts, and its "Who to
# follow" sidebar reuses the same UserCell markup as the real list — two of the
# first seven co-follow candidates turned out to be X's localized suggestions
# (the mayor of Kathmandu among them) rather than anyone's follows. A short
# audited list beats a long inferred one.
#
# Provenance is one of two things for every name: it produced signal in a
# capture run that was read end to end, or it is followed by a trusted seed AND
# has a bio that says what it does. Nothing here is a guess.
#
# 50 accounts x ~11s = a ~9 minute cycle, ~240 profile loads/day at 5h cadence.
# THE WHITELIST — 20 accounts, and the only accounts captured.
#
# Every name here produced signal in a capture run that was read end to end.
# Nothing is inferred: X caps a third party's view of a following list at ~107
# accounts, and its "Who to follow" sidebar reuses the same UserCell markup as
# the real list, so two of the first seven co-follow candidates turned out to be
# X's localized suggestions rather than anyone's follows. A short audited list
# beats a long inferred one.
#
# Every handle here was checked against a live X profile before
# being added — a dead or renamed handle would hold a rotation slot forever and,
# now that an empty visit stamps last_ok, would be indistinguishable from a
# merely quiet account. @ethena_labs is deliberately absent: it resolves to
# nothing under any spelling tried.
#
# Roster size does not change hourly load — that is
# accounts-per-run x runs-per-hour (4 x 6 = 24 visits/hour) either way. Growing
# the list spends overlap that was being wasted: revisit went ~50min (20) ->
# ~1h40 (40) -> ~2h30 (60). Each step has to stay inside the capture window,
# which is why 60 required WINDOW_HOURS 3 -> 6 rather than being free.
#
# What DOES rise with the list is per-session load: 24 visits/hour is 576 page
# loads/day on ONE login, already past the ~340/day that lib/sessions.py calls
# the shape of a person. That is the constraint a session pool exists to fix,
# and the reason 60 is a ceiling on one session rather than a waypoint.
CURATED: dict[str, list[str]] = {
    # LP / farm methodology — the highest-value lane, and the reference for the
    # quality bar ("names a tool, a pool, a weighting, a mechanism"). Weighted
    # hardest because yield is half the brief and the lane that survives
    # falsification most often.
    "yield": ["0xKarim", "richardnhsu", "revertfinance", "Mulight", "econoar",
              "DefiIgnas",
              # data first, so a claimed APY has something to be checked against
              "DefiLlama", "0xngmi", "TheDeFiEdge", "DeFi_Made_Here",
              # venues that publish an actual rate or mechanism, not just news
              "pendle_fi", "MorphoLabs", "eulerfinance", "SkyEcosystem",
              "sparkprotocol", "CurveFinance"],
    # Contract-level diligence and exploit forensics. The wash-traded-fee scheme
    # that invalidated a protocol's headline revenue came from this lane, and it
    # is where the mandatory counter-sweep gets its evidence.
    "exploit": ["iammenthor", "ProMint_X", "LibertySwapFi", "rektmando",
                "PeckShieldAlert", "BlockSecTeam", "zachxbt", "DeFiHackLabs"],
    # Protocol first-party. The claim is not in doubt, only whether it holds —
    # kept separate so self-reports never inherit an analyst's credibility.
    "deployment": ["rialto_xyz", "pairdotfund", "ponsdotfamily", "hyperliquidx"],
    # Structural / infra, plus metrics used for falsification.
    "technical": ["sassal0x", "hasufl", "StaniKulechov", "tokenterminal"],
    # Flow, valuation, and the skeptics. blknoiz06 is sentiment rather than
    # analysis — kept because the counter-signal sweep needs the narrative it
    # argues against. The onchain-flow accounts are here rather than in `yield`
    # because a wallet movement is a lead, never itself an opportunity.
    # @spotonchain removed 2026-09-07: the only account in the roster that
    # failed outright, reporting SELECTOR_DRIFT on every visit (fail_streak 3,
    # 6 of 284 runs) while all 39 others captured cleanly. Since SELECTOR_DRIFT
    # is the probe's catch-all verdict the real cause was never established —
    # the account looks dormant — and it cost a rotation slot on every cycle.
    "narrative": ["Diamond_Cruiser", "cobie", "blknoiz06", "amitisinvesting",
                  "Tree_of_Alpha", "lookonchain", "WatcherGuru"],
}

# Was written four times over by a botched edit (`TAG_BONUS =TAG_BONUS =...`).
# Chained assignment made it valid Python, so it never surfaced as an error.
TAG_BONUS = {"first-party": 3, "analyst": 3, "investor": 1, "promo": -100}


def build(vault: Path, top: int, whitelist_only: bool = True) -> list[dict]:
    rows = []
    graph = vault / "graph" / "follows.jsonl"
    if graph.exists():
        rows = [json.loads(l) for l in graph.read_text().splitlines() if l.strip()]

    seeds_by: dict[str, set] = defaultdict(set)
    bios: dict[str, str] = {}
    for r in rows:
        h = r["handle"].lstrip("@")
        seeds_by[h].add(r["seed"])
        if r.get("bio"):
            bios.setdefault(h, r["bio"])

    curated: dict[str, str] = {}
    for sig, handles in CURATED.items():
        for h in handles:
            curated.setdefault(h.lstrip("@"), sig)

    scored: list[tuple[float, str, dict]] = []
    seen: set[str] = set()

    for h, sig in curated.items():
        seen.add(h.lower())
        scored.append((1e6, h, {"handle": h, "tier": 1, "signal_type": [sig]}))

    for h, seeds in seeds_by.items():
        if h.lower() in seen:
            continue
        tags = bio_tags(bios.get(h, ""))
        if "promo" in tags:
            continue
        score = len(seeds) * 10 + sum(TAG_BONUS.get(t, 0) for t in tags)
        tier = 2 if len(seeds) >= 2 else 3
        scored.append((score, h, {"handle": h, "tier": tier,
                                  "signal_type": tags or []}))

    scored.sort(key=lambda x: (-x[0], x[1].lower()))
    if whitelist_only:
        # The roster IS the whitelist. Everything the follow crawl surfaced is
        # a candidate for a human to promote into CURATED, never an account we
        # start capturing on its own.
        return [r for sc, _, r in scored if sc >= 1e6]
    return [r for _, _, r in scored[:top]]


def render(accounts: list[dict]) -> str:
    n1 = sum(1 for a in accounts if a["tier"] == 1)
    out = [
        "# Capture roster for `alpha timeline`. Generated by `alpha follows select`;",
        "# hand edits survive regeneration only if you re-add them to CURATED in",
        "# lib/select_accounts.py, so put durable choices there, not here.",
        "#",
        "# Tier 1 = the whitelist. These are the ONLY accounts captured.",
        "# Tier 2 = followed by 2+ trusted seeds. Tier 3 = followed by 1.",
        "#",
        "# `scroll_rounds` must never be what ends an account — the window",
        "# boundary should be. Measured: 8 rounds -> 4/11 gold recall (stop=rounds);",
        "# 40 rounds -> 11/11 (stop=window). budget_s is the real backstop.",
        "",
        "defaults:",
        "  window_hours: 3          # NOTHING READS THIS KEY. The effective window is",
        "                         # WINDOW_HOURS in /etc/alpha/alpha.env, which",
        "                         # run_capture.sh passes as --window-hours; the argparse",
        "                         # default (10) applies only to a hand-run command. It is",
        "                         # mirrored here so the roster and its window cannot be",
        "                         # read apart — change BOTH or neither.",
        "                         # It must exceed the revisit interval or posts fall out",
        "                         # of the window before we look. 40 accounts revisit",
        "                         # every ~1h40, leaving ~1h20 of margin so a few",
        "                         # failed runs still cannot punch a hole; hwm dedupes",
        "                         # the overlap. `alpha notify run` reports the OBSERVED",
        "                         # revisit every cycle — trust that over this arithmetic,",
        "                         # and raise WINDOW_HOURS when it approaches the window.",
        "  cadence_h: 1.5        # UNDER THE POOL THIS IS THE REVISIT CONTROL. A cycle",
        "                      # takes everything overdue against cadence_h rather than a",
        "                      # fixed SLICE, so this — not SLICE — decides how often an",
        "                      # account is visited, and `max_accounts x 24 / cadence_h`",
        "                      # is that session's page loads per day.",
        "                      #",
        "                      # 2.0 -> 1.5 on 2026-09-09. Splitting the roster across",
        "                      # sessions does NOT by itself visit anything more often —",
        "                      # it buys the HEADROOM to choose. At 1.5 with the 17/11/12",
        "                      # split: 272/176/192 loads a day, against 576/day for the",
        "                      # one session that carried everything before the pool, and",
        "                      # a 1h30 revisit that is faster than the 1h40 it managed.",
        "                      # 1.0h (1h revisit, 408/264/288) is the target once s02 and",
        "                      # s03 have some age on them; they were created 2026-09 and",
        "                      # tripling a new login's activity overnight is the one",
        "                      # thing the ramp exists to avoid.",
        "                      #",
        "                      # Revisit must stay inside WINDOW_HOURS (3h) — 1h30 leaves",
        "                      # 1h30 of margin.",
        "                      #",
        "                      # It is ALSO overridden per account below — the per-account",
        "                      # key wins in both cycle.py and timeline_capture.py, so",
        "                      # changing only this line is a silent no-op.",
        "  max_posts: 60",
        "  scroll_rounds: 60",
        "  stall_limit: 4",
        "  budget_s: 120",
        "  scroll_px: 700        # < viewport, so consecutive rounds overlap",
        "  drop_reposts: true",
        "",
        f"# {len(accounts)} accounts ({n1} curated)",
        "accounts:",
    ]
    # Cadence by tier, not one global interval. Measured: an already-caught-up
    # account costs ~6s (the high-water mark stops it on the first round), so
    # hourly on the curated set is ~8 min of an hour. The long tail at 12h keeps
    # total load ~6x below polling everything hourly.
    #
    # Tier 1 went 0.8 -> 2.0 when the pool was turned on, then -> 1.5 once
    # three sessions made a faster loop affordable (both 2026-09-09). Under the
    # pool a cycle takes everything overdue against THIS number rather than a
    # fixed SLICE, so it is the revisit control and it sets each session's
    # loads/day. The per-account key wins over `defaults`, so this table is what
    # actually governs — changing only the defaults block does nothing.
    CADENCE = {1: 1.5, 2: 4, 3: 12}
    for a in accounts:
        sig = ", ".join(a["signal_type"])
        out.append(f"  - handle: {a['handle']}")
        out.append(f"    tier: {a['tier']}")
        out.append(f"    cadence_h: {CADENCE.get(a['tier'], 12)}")
        if sig:
            out.append(f"    signal_type: [{sig}]")
    return "\n".join(out) + "\n"


def emit_queries(accounts: list[dict], per_query: int = 4) -> str:
    """Batched `from:` queries for the tier-1 set — the cheap hourly layer.

    One page load per query instead of one per account: 25 accounts become 6-7
    queries. Generated from the same roster the timeline sweep walks, because a
    hand-written query block and a generated roster drift apart within a week and
    then nobody can say which accounts are actually being watched.

    HARD CAP of 4-5 handles per query, measured the hard way: a 14-account OR
    query came back with four posts, all from one account.
    """
    tier1 = [a for a in accounts if a["tier"] == 1]
    groups: dict[str, list[str]] = {}
    for a in tier1:
        sig = (a["signal_type"] or ["general"])[0]
        groups.setdefault(sig, []).append(a["handle"])

    out = ["  # AUTOGENERATED by `alpha follows select --emit-queries`.",
           "  # The cheap hourly layer: batched from: queries over the tier-1 roster.",
           "  # Search is a strict SUBSET of the timeline sweep (measured 5/11 vs",
           "  # 11/11 on a gold window) and its index lags newest-first, so treat",
           "  # this as a fast tripwire and keep the periodic timeline sweep as the",
           "  # authoritative pass. Both share vault/state/hwm.json, so a post found",
           "  # here is not re-captured there."]
    for sig, handles in sorted(groups.items()):
        for i in range(0, len(handles), per_query):
            chunk = handles[i:i + per_query]
            name = f"authors-{sig}" + (f"-{i//per_query + 1}" if len(handles) > per_query else "")
            out += [f"  - name: {name}",
                    "    tier: 3",
                    "    q: '(" + " OR ".join(f"from:{h}" for h in chunk) + ") -filter:replies'",
                    "    min_faves: 0           # trust the author set, not the crowd",
                    f"    categories: [{sig}]" if sig != "general" else "    categories: []"]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./vault")
    ap.add_argument("--top", type=int, default=300)
    ap.add_argument("--include-discovered", action="store_true",
                    help="also include follow-graph candidates (default: the "
                         "hand-audited whitelist only)")
    ap.add_argument("-o", "--out")
    ap.add_argument("--emit-queries", action="store_true",
                    help="print batched from: query blocks for config/queries.yaml")
    a = ap.parse_args()
    accounts = build(Path(a.vault).expanduser(), a.top,
                     whitelist_only=not a.include_discovered)
    if a.emit_queries:
        print(emit_queries(accounts))
        return 0
    text = render(accounts)
    if a.out:
        Path(a.out).expanduser().write_text(text)
        tiers = Counter(x["tier"] for x in accounts)
        print(f"wrote {a.out}: {len(accounts)} accounts "
              f"(tier1={tiers[1]} tier2={tiers[2]} tier3={tiers[3]})")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
