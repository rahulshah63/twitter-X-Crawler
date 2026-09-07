#!/usr/bin/env python3
"""Playwright driver for timeline capture — the deterministic path.

A capture run is only ever five kinds of action: navigate, scroll, evaluate JS,
wait, screenshot. Playwright does all five directly, which buys three things the
ego-browser driver cannot:

  * **Element screenshots that are correct by construction.** `locator.screenshot()`
    handles scroll position and device pixel ratio itself. Doing the same over raw
    CDP means clipping in DOCUMENT coordinates from a VIEWPORT-relative
    `getBoundingClientRect()`, and getting that wrong yields 2-7KB flat fills that
    look like successful captures and contain nothing.
  * **No dependency on a third-party GUI app** being installed and running.
  * **A headless option** (`--headless`), though X serves reduced content to
    obvious headless browsers, so headful on an unlocked session is the default.

Emits the same event dicts as the ego worker, so `timeline_capture.py` consumes
either driver unchanged and `eval_capture.py` can score them against each other.
"""

from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path

LIB = Path(__file__).resolve().parent

EXTRACT_JS = (LIB / "extract.js").read_text()
DIAGNOSE_JS = (LIB / "diagnose.js").read_text()

import sys as _sys
_sys.path.insert(0, str(LIB))
import browser as browser_id                                     # noqa: E402
EXPAND_JS = (LIB / "expand_post.js").read_text()

ARTICLE = 'article[data-testid="tweet"]'

# X answers a soft limit two different ways and both have to be caught: an HTTP
# 429 on the GraphQL calls the timeline makes, and a plain-language page with no
# status code at all (handled by diagnose.js).
RL_STATUSES = (429, 420)


def _pause(lo: float, hi: float) -> None:
    time.sleep(random.uniform(lo, hi))


def _verdict(st: dict | None) -> str:
    if not st:
        return "SELECTOR_DRIFT"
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


def run(batch, *, shot_dir: Path, shot_rel: str, shots: bool, expand: bool,
        profile_dir: Path, headless: bool = False,
        storage_state: str | None = None, proxy: dict | None = None,
        governor=None):
    """Capture one batch of accounts. Yields the same events as the ego worker.

    Two ways to be logged in, because a laptop and a server are different:

      * **profile dir** — the local path. `alpha login` writes it, it persists.
      * **storage_state** — a JSON blob of the authenticated session, for a
        headless server that has no GUI to log in with. Set
        `ALPHA_X_STORAGE_STATE` to a file path. Produce it with
        `alpha session export`; it is a secret, so keep it outside the repo.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        yield {"ev": "abort", "why": "PLAYWRIGHT_MISSING"}
        return

    state = storage_state or os.environ.get("ALPHA_X_STORAGE_STATE")
    # Validate BEFORE opening the browser. Aborting from inside the
    # `sync_playwright()` context tears the driver down mid-generator and the
    # caller sees a TargetClosedError instead of the reason it stopped.
    if state and not Path(state).exists():
        yield {"ev": "abort", "why": "STORAGE_STATE_MISSING", "detail": state}
        return

    with sync_playwright() as pw:
        args = ["--disable-blink-features=AutomationControlled"]
        # The proxy belongs to the SESSION, not the run: the same account must
        # always egress from the same IP or it looks like a stolen credential.
        launch_kw = {"headless": headless, "args": args}
        if proxy:
            launch_kw["proxy"] = {k: v for k, v in proxy.items() if v}
        # Identity comes from lib/browser.py so it cannot differ between paths.
        # Without it the UA read "HeadlessChrome/151..." verbatim, which is the
        # loudest signal this crawler emits.
        ident = browser_id.context_args(pw, viewport={"width": 1280, "height": 1400})
        if state:
            browser = pw.chromium.launch(**launch_kw)
            ctx = browser.new_context(storage_state=state, **ident)
        else:
            browser = None
            ctx = pw.chromium.launch_persistent_context(
                str(profile_dir), **ident, **launch_kw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        # A 429 on any request is the earliest signal available — earlier than
        # the page text, which only appears once X gives up rendering.
        hits = {"n": 0}

        def _on_response(r):
            try:
                if r.status in RL_STATUSES and "/i/api/" in r.url:
                    hits["n"] += 1
            except Exception:
                pass
        page.on("response", _on_response)

        try:
            for acct in batch:
                yield from _one_account(page, acct, shot_dir=shot_dir,
                                        shot_rel=shot_rel, shots=shots,
                                        expand=expand, governor=governor,
                                        hits=hits)
        finally:
            ctx.close()
            if browser:
                browser.close()
    yield {"ev": "worker_done"}


def _shoot(page, sid: str, out_dir: Path, shot_rel: str, handle: str,
           dump_html: bool = False) -> tuple[str | None, str | None]:
    """Element-bounded PNG of one post, with its media actually loaded.

    `locator.screenshot()` IS the html-to-png step — taken on the live page, so
    X's CSS-in-JS and lazy-loaded images are already resolved. Rendering a saved
    `outerHTML` through wkhtmltoimage or html2image instead would drop the
    stylesheet and produce an unstyled fragment, so this stays on the live page
    and simply waits for the images first.
    """
    # `:has(a[href*="/status/ID"])` matches ANY article containing a link to that
    # post — including a quote-tweet that embeds it. On a reverse-chronological
    # timeline `.first` then picks the NEWER quoting post, so the quoted post got
    # the quoter's screenshot: verified as two byte-identical PNGs under two
    # different status ids. Identify the article by its OWN permalink instead —
    # the one wrapping its <time> element — and tag it so the locator is exact.
    tagged = page.evaluate(r"""(sid) => {
        document.querySelectorAll('[data-alpha-shot]')
                .forEach(e => e.removeAttribute('data-alpha-shot'));
        const arts = [...document.querySelectorAll('article[data-testid="tweet"]')];

        // In a TIMELINE every post's timestamp is a link to itself, so the
        // permalink identifies the article exactly — and a quote-tweet embeds
        // the quoted post's link, which is why a looser match grabs the wrong
        // article.
        let art = arts.find(a => {
          const t = a.querySelector('time[datetime]');
          const link = t && t.closest('a[href*="/status/"]');
          const m = link && (link.getAttribute('href') || '').match(/\/status\/(\d+)/);
          return m && m[1] === sid;
        });

        // On a PERMALINK page the focal post's own timestamp is NOT a link —
        // you are already there — so the test above finds nothing and the
        // expanded post was silently saved without a screenshot. It is the
        // first article on that page.
        if (!art && location.pathname.includes('/status/' + sid)) art = arts[0];

        if (!art) return false;
        art.setAttribute('data-alpha-shot', sid);
        return true;
    }""", sid)
    if not tagged:
        raise RuntimeError(f"article for {sid} not found by its own permalink")
    loc = page.locator(f'article[data-alpha-shot="{sid}"]').first
    loc.scroll_into_view_if_needed(timeout=5000)
    # Media inside the post lazy-loads; without this the PNG can catch a grey
    # placeholder where the chart or video thumbnail should be.
    try:
        page.wait_for_function(
            """sid => {
                 const a = [...document.querySelectorAll('article[data-testid=\"tweet\"]')]
                   .find(x => [...x.querySelectorAll('a[href*="/status/"]')]
                     .some(y => (y.getAttribute('href')||'').includes('/status/'+sid)));
                 if (!a) return true;
                 return [...a.querySelectorAll('img')].every(i => i.complete && i.naturalWidth > 0);
               }""",
            arg=sid, timeout=4000)
    except Exception:
        pass
    _pause(0.2, 0.5)
    out_dir.mkdir(parents=True, exist_ok=True)
    loc.screenshot(path=str(out_dir / f"{sid}.png"), timeout=8000)
    if dump_html:
        # The raw markup, kept alongside the PNG. Not used for rendering — it is
        # unstyled on its own — but it preserves anything the picture crops.
        try:
            (out_dir / f"{sid}.html").write_text(loc.inner_html(), encoding="utf-8")
        except Exception:
            pass
    return f"{shot_rel}/{handle}/{sid}.png", None


def _one_account(page, acct, *, shot_dir: Path, shot_rel: str, shots: bool,
                 expand: bool, governor=None, hits: dict | None = None):
    handle = str(acct["handle"]).lstrip("@")
    t0 = time.time()
    hits = hits if hits is not None else {"n": 0}
    before = hits["n"]
    yield {"ev": "account_start", "handle": handle}

    # Refuse the load rather than spend budget we do not have. The budget is a
    # rolling hour on disk, so it survives the cron restart that would reset an
    # in-process bucket.
    if governor is not None:
        ok, why = governor.allow()
        if not ok:
            yield {"ev": "budget_exhausted", "handle": handle, "why": why}
            yield {"ev": "abort", "why": "BUDGET_EXHAUSTED"}
            return
        governor.charge(1)

    try:
        page.goto(f"https://x.com/{handle}", wait_until="domcontentloaded",
                  timeout=30000)
    except Exception as e:
        yield {"ev": "account_fail", "handle": handle, "why": "NAV_TIMEOUT",
               "detail": str(e)[:200]}
        return
    _pause(2.0, 3.5)

    if governor is not None and hits["n"] > before:
        sleep_s, abort = governor.rate_limited()
        yield {"ev": "rate_limited", "handle": handle, "http_429": hits["n"] - before,
               "sleep_s": round(sleep_s), "abort": abort}
        if abort:
            yield {"ev": "abort", "why": "RATE_LIMITED"}
            return
        time.sleep(sleep_s)
        try:
            page.reload(wait_until="domcontentloaded", timeout=30000)
            _pause(2.0, 3.5)
        except Exception:
            pass

    try:
        page.wait_for_selector(ARTICLE, timeout=20000)
    except Exception:
        st = None
        try:
            st = page.evaluate(f"({DIAGNOSE_JS})()")
        except Exception:
            pass
        why = _verdict(st)
        yield {"ev": "account_fail", "handle": handle, "why": why, "detail": st}
        if why == "RATE_LIMITED" and governor is not None:
            sleep_s, abort = governor.rate_limited()
            yield {"ev": "rate_limited", "handle": handle, "source": "page-text",
                   "sleep_s": round(sleep_s), "abort": abort}
            if not abort:
                time.sleep(sleep_s)
                return          # skip this account, keep the run alive
        if why in ("SESSION_CHALLENGED", "SESSION_EXPIRED", "RATE_LIMITED"):
            yield {"ev": "abort", "why": why}
        return

    seen: set[str] = set()
    folded: list[str] = []
    shot_n = missing = kept = stalls = rounds = old_run = out_of_window = 0
    max_id = 0
    bound = max(int(acct.get("floor_id") or 0), int(acct.get("hwm_id") or 0))
    out_dir = shot_dir / handle
    if shots:
        out_dir.mkdir(parents=True, exist_ok=True)

    while (kept < acct["max_posts"] and stalls < acct["stall_limit"]
           and old_run < 3 and rounds < acct["scroll_rounds"]
           and time.time() - t0 < acct["budget_s"]):
        rounds += 1
        _pause(1.0, 2.2)
        try:
            posts = page.evaluate(f"({EXTRACT_JS})()") or []
        except Exception as e:
            yield {"ev": "extract_fail", "handle": handle, "round": rounds,
                   "detail": str(e)[:200]}
            break

        fresh = 0
        for p in posts:
            sid = str((p or {}).get("status_id") or "")
            if not sid:
                continue
            i = int(sid)
            # A pinned post sits outside the timeline's ordering, so it must not
            # advance the end-of-window counter. **Neither may a repost**: its
            # status_id is the ORIGINAL post's snowflake, which can be months
            # old, so a retweet of old content reads as "past the window" no
            # matter when it was reposted. Three in a row therefore stopped the
            # crawl early, and on a repost-heavy feed that is immediate —
            # measured on @WatcherGuru, which served 17 posts across 4 scroll
            # rounds while a 24h capture kept 1 and exited in 8.9s.
            if not (p.get("is_pinned") or p.get("is_repost")):
                old_run = old_run + 1 if i <= bound else 0
            if i <= bound or sid in seen:
                # Not silent: `skipped` only counts what the ORCHESTRATOR
                # rejects, so an out-of-window drop here never reached the run
                # JSON. That made "posts: 0, skipped: 0" ambiguous between
                # "X sent nothing" and "we discarded everything", which cost a
                # long diagnosis.
                if i <= bound:
                    out_of_window += 1
                continue
            seen.add(sid)
            fresh += 1
            max_id = max(max_id, i)

            rel = err = None
            # A truncated post is screenshotted LATER, on its permalink page,
            # where X renders it unfolded. Capturing it here would bake a
            # "Show more" into the PNG — a picture of the fragment, next to the
            # full text in the JSON, which is worse than no picture.
            if shots and not p.get("truncated"):
                try:
                    # By locator, never by index: X virtualizes the timeline, so
                    # a DOM position captured a moment ago points somewhere else.
                    rel, _ = _shoot(page, sid, out_dir, shot_rel, handle,
                                    dump_html=acct.get("dump_html", False))
                    shot_n += 1
                except Exception as e:
                    err = str(e)[:160]
                    missing += 1

            if p.get("truncated"):
                folded.append(sid)
            yield {"ev": "post", "handle": handle, "post": p,
                   "screenshot": rel, "screenshot_error": err}
            kept += 1
            if kept >= acct["max_posts"]:
                break

        stalls = stalls + 1 if fresh == 0 else 0
        # Real wheel event — X's infinite scroll listens for it. Deliberately
        # shorter than the viewport so consecutive rounds overlap and nothing
        # slips past between two extractions.
        try:
            page.mouse.wheel(0, acct.get("scroll_px", 700))
        except Exception:
            page.evaluate(f"window.scrollBy(0, {acct.get('scroll_px', 700)})")

    # Recover the folded half AFTER the scroll pass — navigating mid-capture
    # would lose the scroll position and the virtualized DOM with it.
    n_exp = 0
    if expand and folded:
        for sid in folded:
            try:
                page.goto(f"https://x.com/{handle}/status/{sid}",
                          wait_until="domcontentloaded", timeout=25000)
                page.wait_for_selector(ARTICLE, timeout=15000)
                _pause(1.0, 2.0)
                full = page.evaluate(f"({EXPAND_JS})({json.dumps(sid)})")
                if full and full.get("text"):
                    n_exp += 1
                    # Now that the post is unfolded, take the picture. Same
                    # element-bounded locator, but of the complete post.
                    shot_rel_path = shot_err = None
                    if shots:
                        try:
                            shot_rel_path, _ = _shoot(
                                page, sid, out_dir, shot_rel, handle,
                                dump_html=acct.get("dump_html", False))
                            shot_n += 1
                        except Exception as e:
                            shot_err = str(e)[:160]
                            missing += 1
                    yield {"ev": "expand", "handle": handle, "status_id": sid,
                           "text": full["text"], "links": full.get("links") or [],
                           "still_truncated": bool(full.get("still_truncated")),
                           "screenshot": shot_rel_path,
                           "screenshot_error": shot_err}
            except Exception as e:
                yield {"ev": "expand_fail", "handle": handle, "status_id": sid,
                       "detail": str(e)[:160]}
            _pause(1.5, 3.0)

    stop = ("cap" if kept >= acct["max_posts"]
            else "window" if old_run >= 3
            else "stall" if stalls >= acct["stall_limit"]
            else "rounds" if rounds >= acct["scroll_rounds"]
            else "budget")
    yield {"ev": "account_done", "handle": handle, "kept": kept, "shots": shot_n,
           "out_of_window": out_of_window,
           "shots_missing": missing, "folded": len(folded), "expanded": n_exp,
           "max_id": str(max_id) if max_id else None, "rounds": rounds,
           "stop": stop, "duration_s": round(time.time() - t0, 2)}
    _pause(3.0, 7.0)   # profile pages rate-limit harder than search
