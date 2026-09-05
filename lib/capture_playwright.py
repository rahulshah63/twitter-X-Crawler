#!/usr/bin/env python3
"""Collect candidate posts + screenshots from an X (Twitter) feed.

Stage 1 of the x-alpha-capture pipeline. Deliberately dumb: it scrolls, it
extracts, it screenshots anything over a heuristic threshold. All judgment
happens later, in Claude, over candidates.jsonl.

One-time setup:
    python capture_feed.py --login --profile-dir ~/.x-alpha-profile

Normal run:
    python capture_feed.py --source list:123... --out-dir ./alpha-vault
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from score import score_post

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sys.exit("playwright not installed. pip install playwright && playwright install chromium")


# --------------------------------------------------------------------------
# DOM extraction. See references/extraction.md before changing any selector.
# --------------------------------------------------------------------------

EXTRACT_JS = r"""
() => {
  const parseCount = (el) => {
    if (!el) return null;
    // aria-label is the reliable source: "1,234 Likes. Like"
    const label = el.getAttribute('aria-label') || '';
    const m = label.replace(/,/g, '').match(/([\d.]+)\s*([KMB])?/i);
    if (m) {
      let n = parseFloat(m[1]);
      const suffix = (m[2] || '').toUpperCase();
      if (suffix === 'K') n *= 1e3;
      if (suffix === 'M') n *= 1e6;
      if (suffix === 'B') n *= 1e9;
      return Math.round(n);
    }
    return null;
  };

  const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));

  return articles.map((art, idx) => {
    const timeEl = art.querySelector('time[datetime]');
    const permalinkEl = timeEl ? timeEl.closest('a[href*="/status/"]') : null;
    const href = permalinkEl ? permalinkEl.getAttribute('href') : null;
    const idMatch = href ? href.match(/\/status\/(\d+)/) : null;
    if (!idMatch) return null;                       // ad, placeholder, or shell

    const nameBlock = art.querySelector('[data-testid="User-Name"]');
    const nameText = nameBlock ? nameBlock.innerText.split('\n').filter(Boolean) : [];
    const handle = (nameText.find(t => t.startsWith('@')) || '').trim();

    const textEl = art.querySelector('[data-testid="tweetText"]');
    const text = textEl ? textEl.innerText : '';

    const links = Array.from(art.querySelectorAll('a[href^="http"]'))
      .map(a => a.href)
      .filter(h => !h.includes('x.com/') && !h.includes('twitter.com/'));

    const quoted = art.querySelectorAll('[data-testid="tweetText"]').length > 1;

    // social-graph material: who this post points at
    const mentions = Array.from(art.querySelectorAll('a[href^="/"]'))
      .map(a => a.getAttribute('href'))
      .filter(h => /^\/[A-Za-z0-9_]{1,15}$/.test(h))
      .map(h => '@' + h.slice(1));
    const quotedLinks = Array.from(art.querySelectorAll('a[href*="/status/"]'))
      .map(a => a.getAttribute('href'))
      .filter(h => h && h !== href);
    const quotedHandle = quotedLinks.length
      ? '@' + quotedLinks[0].split('/')[1] : null;
    const reposterEl = art.querySelector('[data-testid="socialContext"]');
    const hasMedia = !!art.querySelector('[data-testid="tweetPhoto"], video');
    const isRepost = !!art.querySelector('[data-testid="socialContext"]');
    const verified = !!art.querySelector('[data-testid="icon-verified"]');

    const viewsEl = art.querySelector('a[href$="/analytics"]');

    return {
      status_id: idMatch[1],
      url: 'https://x.com' + href,
      handle: handle,
      display_name: nameText.length ? nameText[0] : null,
      verified: verified,
      posted_at: timeEl ? timeEl.getAttribute('datetime') : null,
      text: text,
      links: links,
      has_media: hasMedia,
      is_repost: isRepost,
      is_quote: quoted,
      mentions: Array.from(new Set(mentions)),
      quoted_handle: quotedHandle,
      social_context: reposterEl ? reposterEl.innerText : null,
      metrics: {
        replies:  parseCount(art.querySelector('[data-testid="reply"]')),
        reposts:  parseCount(art.querySelector('[data-testid="retweet"]')),
        likes:    parseCount(art.querySelector('[data-testid="like"]')),
        bookmarks: parseCount(art.querySelector('[data-testid="bookmark"]')),
        views:    parseCount(viewsEl),
      },
      dom_index: idx,
    };
  }).filter(Boolean);
}
"""


def source_to_url(source: str) -> str:
    if source == "home":
        return "https://x.com/home"
    kind, _, value = source.partition(":")
    if kind == "list":
        return f"https://x.com/i/lists/{value}"
    if kind == "user":
        return f"https://x.com/{value.lstrip('@')}"
    if kind == "search":
        from urllib.parse import quote
        return f"https://x.com/search?q={quote(value)}&f=live"
    raise SystemExit(f"unknown --source '{source}' (use home | list:ID | user:HANDLE | search:QUERY)")


def human_pause(lo: float, hi: float) -> None:
    """Dwell like someone reading, not like a loop. Also keeps request rate low
    enough that a personal research session stays a personal research session."""
    time.sleep(random.uniform(lo, hi))


def run_login(profile_dir: Path) -> None:
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile_dir), headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://x.com/login")
        print("Log in in the browser window, then press Enter here.")
        input()
        ctx.close()
    print(f"Session stored in {profile_dir}")


def capture(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).expanduser()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    raw_dir = out_dir / "raw" / run_id
    shots_dir = raw_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    seen_path = out_dir / ".seen.json"
    seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()

    candidates_path = raw_dir / "candidates.jsonl"
    kept = 0
    scanned = 0

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(Path(args.profile_dir).expanduser()),
            headless=args.headless,
            viewport={"width": 1280, "height": 1400},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(source_to_url(args.source), wait_until="domcontentloaded")

        try:
            page.wait_for_selector('article[data-testid="tweet"]', timeout=20000)
        except Exception:
            # Two very different failures look identical from here, so name which.
            state = page.evaluate(r"""() => ({
                url: location.href,
                loggedIn: !!document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]'),
                loginWall: !!document.querySelector('[data-testid="loginButton"], [data-testid="login"]')
                           || /\/(login|i\/flow|i\/jf)/.test(location.pathname),
                challenge: /arkose|denied|suspended|locked/i.test(document.body.innerText.slice(0, 3000)),
            })""")
            if state["challenge"]:
                print("SESSION_CHALLENGED: X is showing a challenge or lockout. Do NOT "
                      "retry on a schedule — open the profile by hand and resolve it.",
                      file=sys.stderr)
                (Path(args.out_dir).expanduser() / ".capture.disabled").touch()
                rc = 3
            elif state["loginWall"] or not state["loggedIn"]:
                print(f"SESSION_EXPIRED: logged out (at {state['url']}). Re-run with "
                      "--login to refresh the stored session.", file=sys.stderr)
                rc = 2
            else:
                print("SELECTOR_DRIFT: logged in, but no article matched "
                      "article[data-testid=\"tweet\"]. Re-run with --dump-html and "
                      "update references/extraction.md.", file=sys.stderr)
                rc = 1
            ctx.close()
            return rc

        with candidates_path.open("w") as fh:
            for round_no in range(args.scroll_rounds):
                human_pause(1.2, 3.0)
                posts = page.evaluate(EXTRACT_JS)
                scanned += len(posts)

                for post in posts:
                    sid = post["status_id"]
                    if sid in seen:
                        continue
                    seen.add(sid)

                    post["score"], post["score_reasons"] = score_post(post, explain=True)
                    post["captured_at"] = datetime.now(timezone.utc).isoformat()
                    post["run_id"] = run_id

                    if post["score"] < args.min_score:
                        continue

                    shot = shots_dir / f"{sid}.png"
                    try:
                        el = page.locator(f'article[data-testid="tweet"]').nth(post["dom_index"])
                        el.scroll_into_view_if_needed(timeout=5000)
                        human_pause(0.4, 1.1)          # dwell before the shot
                        el.screenshot(path=str(shot))
                        post["screenshot"] = str(shot.relative_to(out_dir))
                    except Exception as e:
                        post["screenshot"] = None
                        post["screenshot_error"] = str(e)

                    if args.dump_html:
                        html = page.locator('article[data-testid="tweet"]').nth(
                            post["dom_index"]).inner_html()
                        (raw_dir / f"{sid}.html").write_text(html)

                    fh.write(json.dumps(post) + "\n")
                    fh.flush()
                    kept += 1
                    print(f"[{kept:>3}] {post['score']:>3}  {post['handle']:<18} "
                          f"{post['text'][:70].replace(chr(10), ' ')}")

                    if kept >= args.max_posts:
                        break
                if kept >= args.max_posts:
                    break

                # variable scroll distance; a fixed delta is the most obvious
                # bot tell there is, and it also skips posts on tall cards
                page.mouse.wheel(0, random.randint(600, 1500))
                if random.random() < 0.15:
                    human_pause(3.0, 7.0)              # occasional longer read

        ctx.close()

    seen_path.parent.mkdir(parents=True, exist_ok=True)
    seen_path.write_text(json.dumps(sorted(seen)))

    print(f"\nscanned {scanned} article nodes, kept {kept} candidates")
    print(f"candidates: {candidates_path}")
    print(f"screenshots: {shots_dir}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--login", action="store_true", help="one-time interactive login")
    ap.add_argument("--source", default="home",
                    help="home | list:ID | user:HANDLE | search:QUERY")
    ap.add_argument("--profile-dir", default="~/.x-alpha-profile")
    ap.add_argument("--out-dir", default="./alpha-vault")
    ap.add_argument("--max-posts", type=int, default=40)
    ap.add_argument("--min-score", type=int, default=25)
    ap.add_argument("--scroll-rounds", type=int, default=15)
    ap.add_argument("--headless", action="store_true",
                    help="not recommended: headless sessions get challenged more")
    ap.add_argument("--dump-html", action="store_true",
                    help="save each captured article's HTML, for fixing selectors")
    args = ap.parse_args()

    if args.login:
        run_login(Path(args.profile_dir).expanduser())
        return 0
    return capture(args)


if __name__ == "__main__":
    raise SystemExit(main())
