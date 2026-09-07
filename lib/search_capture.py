#!/usr/bin/env python3
"""Search-driven capture. Runs the queries in config/queries.yaml.

Why search and not the home timeline: a live test against a real logged-in
home feed returned five posts scoring 12-24, none crypto — the algorithmic feed
optimizes for engagement, which is close to the opposite objective. Search with
`filter:links` and `min_faves` puts the filtering in the query, where it is
cheap, instead of in the scorer, where it is guesswork.

Screenshots are ELEMENT-bounded (the <article> node), not viewport grabs, so
each image is exactly one post with no neighbours bleeding in.

    python search_capture.py --config ../config/queries.yaml --tier 1
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import yaml
import hwm
import snowflake
from score import score_post

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sys.exit("playwright missing: pip install playwright && playwright install chromium")

# Shared with the browser-extension path; keep the two in sync via lib/extract.js
EXTRACT_JS = (Path(__file__).parent / "extract.js").read_text()


def build_url(q: dict, defaults: dict, since_hours: int | None) -> str:
    parts = [q["q"]]
    if q.get("min_faves", defaults.get("min_faves")) :
        parts.append(f"min_faves:{q.get('min_faves', defaults['min_faves'])}")
    if defaults.get("exclude_replies") and "-filter:replies" not in q["q"]:
        parts.append("-filter:replies")
    # Per-query override. `lang: any` drops the filter entirely — CN-side accounts
    # often carry the better farm math, and a global lang:en never sees them.
    lang = q.get("lang", defaults.get("lang"))
    if lang and lang != "any":
        parts.append(f"lang:{lang}")
    if since_hours:
        cutoff = int(time.time()) - since_hours * 3600
        parts.append(f"since_time:{cutoff}")
    return f"https://x.com/search?q={quote(' '.join(parts))}&f=live"


def human_pause(lo: float, hi: float) -> None:
    time.sleep(random.uniform(lo, hi))


def diagnose(page) -> str:
    """Classify a page that did not yield what we expected.

    This used to carry its OWN inline copy of the probe — one that had no
    rateLimited and no protected branch — which is precisely what diagnose.js's
    header warns against: "a probe that disagrees with itself between paths is
    worse than no probe, because only one of them would ever be fixed." It did
    disagree, and only the timeline copy got fixed. There is now one file.
    """
    st = page.evaluate((Path(__file__).resolve().parent / "diagnose.js").read_text())
    if st.get("challenge"):
        return "SESSION_CHALLENGED"
    if st.get("rateLimited"):
        return "RATE_LIMITED"
    if st.get("loginWall") or not st.get("loggedIn"):
        return "SESSION_EXPIRED"
    if st.get("protected"):
        return "PROTECTED"
    if st.get("empty"):
        return "NO_RESULTS"
    return "SELECTOR_DRIFT"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--profile-dir", default="./.profile")
    ap.add_argument("--out-dir", default="./vault")
    ap.add_argument("--tier", type=int, action="append",
                    help="only run queries of this tier (repeatable)")
    ap.add_argument("--only", action="append", help="query name (repeatable)")
    ap.add_argument("--since", type=int, default=None, help="max age in hours")
    ap.add_argument("--min-score", type=int, default=None,
                    help="UNSET on purpose — capture does not judge. The old "
                         "default of 25 dropped 29 of 35 real yield posts in a "
                         "live run, including every one that became a note.")
    ap.add_argument("--per-query", type=int, default=None)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--no-shots", action="store_true", help="skip screenshots (faster)")
    ap.add_argument("--dump-html", action="store_true")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text())
    defaults = cfg.get("defaults", {})
    queries = cfg.get("queries", [])
    if args.tier:
        queries = [q for q in queries if q.get("tier") in args.tier]
    if args.only:
        queries = [q for q in queries if q.get("name") in args.only]
    if not queries:
        sys.exit("no queries selected")

    out = Path(args.out_dir).expanduser()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw = out / "raw" / run_id
    shots = raw / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)

    hwm_state = hwm.load(out)
    hwm_max: dict[str, int] = {}
    seen_p = out / ".seen.json"
    seen = set(json.loads(seen_p.read_text())) if seen_p.exists() else set()
    per_q = args.per_query or defaults.get("results_per_query", 20)
    since = args.since or defaults.get("max_age_hours")

    kept, cand_p = 0, raw / "candidates.jsonl"

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(Path(args.profile_dir).expanduser()),
            headless=args.headless,
            viewport={"width": 1280, "height": 1400},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        with cand_p.open("w") as fh:
            for q in queries:
                url = build_url(q, defaults, since)
                print(f"\n── {q['name']} (tier {q.get('tier','?')})")
                page.goto(url, wait_until="domcontentloaded")
                try:
                    page.wait_for_selector('article[data-testid="tweet"]', timeout=15000)
                except Exception:
                    why = diagnose(page)
                    print(f"   {why}", file=sys.stderr)
                    if why in ("SESSION_EXPIRED", "SESSION_CHALLENGED"):
                        if why == "SESSION_CHALLENGED":
                            (out / ".capture.disabled").touch()
                        ctx.close()
                        return 3 if why == "SESSION_CHALLENGED" else 2
                    continue      # NO_RESULTS or drift on one query: move on

                got = 0
                for _ in range(8):
                    human_pause(1.0, 2.4)
                    for post in page.evaluate(EXTRACT_JS):
                        sid = post["status_id"]
                        if sid in seen:
                            continue
                        # Per-account high-water mark, shared with `alpha
                        # timeline`. Without this the two layers re-capture each
                        # other's posts: search would hand the timeline sweep
                        # nothing and every post would land twice.
                        ph = (post.get("handle") or "").lstrip("@")
                        if ph and snowflake.is_snowflake(sid):
                            if int(sid) <= hwm.get(hwm_state, ph):
                                continue
                            hwm_max[ph] = max(hwm_max.get(ph, 0), int(sid))
                        seen.add(sid)
                        post["score"], post["score_reasons"] = score_post(post, explain=True)
                        post["query"] = q["name"]
                        post["query_categories"] = q.get("categories", [])
                        post["captured_at"] = datetime.now(timezone.utc).isoformat()
                        post["run_id"] = run_id
                        if args.min_score is not None and post["score"] < args.min_score:
                            continue

                        if not args.no_shots:
                            try:
                                el = page.locator(
                                    'article[data-testid="tweet"]').nth(post["dom_index"])
                                el.scroll_into_view_if_needed(timeout=5000)
                                human_pause(0.3, 0.9)
                                # element-bounded: exactly the post, nothing else
                                el.screenshot(path=str(shots / f"{sid}.png"))
                                post["screenshot"] = f"raw/{run_id}/screenshots/{sid}.png"
                            except Exception as e:
                                post["screenshot"], post["screenshot_error"] = None, str(e)

                        if args.dump_html:
                            (raw / f"{sid}.html").write_text(page.locator(
                                'article[data-testid="tweet"]').nth(post["dom_index"]).inner_html())

                        fh.write(json.dumps(post) + "\n"); fh.flush()
                        kept += 1; got += 1
                        print(f"   [{post['score']:>3}] {post['handle']:<18} "
                              f"{post['text'][:60].replace(chr(10),' ')}")
                        if got >= per_q:
                            break
                    if got >= per_q:
                        break
                    page.mouse.wheel(0, random.randint(700, 1500))

                human_pause(2.0, 5.0)   # between queries, not just between scrolls
        ctx.close()

    seen_p.write_text(json.dumps(sorted(seen)))
    for ph, mx in hwm_max.items():
        hwm.commit(out, ph, mx, run_id, 0)
    if kept:
        with (out / "queue.jsonl").open("a") as qf:
            qf.write(cand_p.read_text())
    print(f"\n{kept} candidates -> {cand_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
