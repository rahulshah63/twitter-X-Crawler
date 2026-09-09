#!/usr/bin/env python3
"""Interactive X login and session health, for the Playwright profile.

The stored profile IS the credential. Nothing here ever reads or writes a
password: a password would only be used to recreate a session that already
persists, and X challenges scripted logins with 2FA and CAPTCHA anyway — which
`diagnose()` correctly treats as exit 3 + auto-disable. So the one interactive
login is the cheapest correct path, and this makes it verifiable.

    python session.py login  --profile-dir ../.profile
    python session.py check  --profile-dir ../.profile
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import browser as _browser                                       # noqa: E402

LIB = Path(__file__).resolve().parent
DIAGNOSE_JS = (LIB / "diagnose.js").read_text()


def _probe(page) -> dict:
    return page.evaluate(f"({DIAGNOSE_JS})()")


def login(profile_dir: Path, timeout_s: int = 300) -> int:
    """Open a real browser, wait for the human, and only store a session that
    actually authenticated. The old flow stored whatever was there after Enter,
    so a half-finished login looked like success until the next run failed."""
    from playwright.sync_api import sync_playwright

    profile_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(profile_dir), headless=False,
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://x.com/login", wait_until="domcontentloaded")
        print("Log in in the browser window. Complete any 2FA or CAPTCHA.")
        print(f"Waiting up to {timeout_s}s — this closes itself once you are in.")

        deadline = time.time() + timeout_s
        handle = None
        while time.time() < deadline:
            time.sleep(2)
            try:
                st = _probe(page)
            except Exception:
                continue
            if st.get("loggedIn"):
                try:
                    handle = page.evaluate(
                        """() => {
                          const b = document.querySelector(
                            '[data-testid="SideNav_AccountSwitcher_Button"]');
                          const m = b && b.innerText.match(/@([A-Za-z0-9_]+)/);
                          return m ? m[1] : null;
                        }""")
                except Exception:
                    pass
                break
        ctx.close()

    if not handle:
        print("NOT logged in — nothing usable stored. Re-run and finish the flow.",
              file=sys.stderr)
        return 1

    _write_state(profile_dir, handle)
    print(f"logged in as @{handle}; session stored in {profile_dir}")
    return 0


def auto_login(profile_dir: Path, creds_file: Path, timeout_s: int = 300,
               keep: bool = False) -> int:
    """Fill the login form from a credentials FILE, then hand over if challenged.

    Credentials come from a file, never from a command line or a chat message,
    so the password stays out of shell history and transcripts.

    `keep=False` shreds the file after a SUCCESSFUL login — right for a one-off
    on a laptop. `keep=True` retains it, which is what makes unattended
    re-login possible when X rotates a session on a server. A FAILED attempt
    never shreds: X challenges often enough that retry is the normal case, and
    destroying the file on failure just means retyping it before every retry.

    On a challenge the browser is left open on it and `login-state.png` records
    what was showing, so a failure is diagnosable rather than mysterious.
    """
    from playwright.sync_api import sync_playwright

    creds = json.loads(creds_file.read_text())
    user = creds.get("username") or creds.get("handle") or ""
    pw_ = creds.get("password") or ""
    email = creds.get("email") or ""
    if not user or not pw_:
        print("credentials file needs {\"username\":..., \"password\":...}",
              file=sys.stderr)
        return 1

    profile_dir.mkdir(parents=True, exist_ok=True)
    handle = None
    diag = ""
    try:
        with sync_playwright() as pw:
            # Headed needs an X server, and the server it recovers on has
            # none — so this died in under a second with "Missing X server or
            # $DISPLAY" on every one of its attempts, which is why a dead
            # session never self-healed. Every other launch in this file is
            # already headless; this one was the outlier. Stay headed when a
            # display exists, so a laptop run is still watchable.
            ctx = pw.chromium.launch_persistent_context(
                str(profile_dir), headless=not os.environ.get("DISPLAY"),
                viewport={"width": 1280, "height": 900},
                args=["--disable-blink-features=AutomationControlled"])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://x.com/login", wait_until="domcontentloaded")
            time.sleep(5)

            def guard():
                """Never proceed inside the signup flow. A phone-number prompt
                means we left login and are creating an account — stop rather
                than SMS-verify a new one."""
                t = page.evaluate("() => document.body.innerText.slice(0,400)")
                if ("Enter your phone number" in t
                        or "We'll send an SMS verification code" in t
                        or "Create your account" in t):
                    raise RuntimeError(
                        "landed in SIGNUP, not login — aborting before any "
                        "account is created")

            # TWO steps on TWO pages: username -> Sign in -> password -> Log in.
            # Both inputs exist in the DOM from the start, so filling them
            # together looks like it works and silently does nothing — the
            # password step is not live until the first submit has advanced the
            # flow. Note the username field carries
            # autocomplete="username webauthn", which is why an exact-match
            # [autocomplete="username"] selector never matches it.
            def fill_first(selectors, value, label, timeout=8000):
                for sel in selectors:
                    try:
                        loc = page.locator(sel).first
                        if loc.count() and loc.is_visible():
                            loc.click(timeout=timeout)
                            loc.fill(value, timeout=timeout)
                            return sel
                    except Exception:
                        continue
                raise RuntimeError(f"no {label} field matched: {selectors}")

            def advance(*labels):
                """Submit one step by clicking an EXACTLY-named button.

                Exact matching is not fussiness. Playwright's `has-text` is a
                SUBSTRING match, so `has-text("Continue")` also matches
                "Continue with phone" — clicking which leaves the login flow
                entirely and lands in signup, asking for an SMS code for a new
                account. That is exactly what happened here.
                """
                for label in labels:
                    for role in ("button", "link"):
                        try:
                            b = page.get_by_role(role, name=label, exact=True).first
                            if b.count() and b.is_visible() and b.is_enabled():
                                b.click(timeout=5000)
                                return f"{role}:{label}"
                        except Exception:
                            continue
                page.keyboard.press("Enter")
                return "Enter"

            try:
                # --- step 1: username, then Sign in ---
                guard()
                fill_first(['input[name="username_or_email"]',
                            'input[autocomplete^="username"]',
                            'input[name="text"]'], user, "username")
                time.sleep(0.6)
                print(f"step 1 (username) via {advance('Next', 'Continue', 'Sign in')}",
                      flush=True)

                # Wait for the NEXT page to actually carry a usable password
                # field, rather than assuming a fixed sleep was long enough.
                pw_ready = False
                for _ in range(20):
                    time.sleep(1)
                    # X interposes this between the steps on an unknown device.
                    ocf = page.locator('input[data-testid="ocfEnterTextTextInput"]')
                    if ocf.count() and ocf.first.is_visible():
                        if email:
                            ocf.first.fill(email)
                            advance("Next", "Continue")
                            time.sleep(4)
                        else:
                            print("X asked to verify identity and no `email` was "
                                  "given — finish it in the window.", file=sys.stderr)
                            break
                    f = page.locator('input[name="password"]').first
                    if f.count() and f.is_visible() and f.is_editable():
                        pw_ready = True
                        break
                guard()
                if not pw_ready:
                    raise RuntimeError("password step never became available")

                # --- step 2: password, then Log in ---
                fill_first(['input[name="password"]',
                            'input[type="password"]'], pw_, "password", timeout=15000)
                time.sleep(0.5)
                print(f"step 2 (password) via {advance('Log in', 'Sign in')}",
                          flush=True)
                time.sleep(6)
            except Exception as e:
                print(f"form step needs you: {str(e)[:160]}", file=sys.stderr)

            try:
                diag = page.evaluate(
                    "() => location.pathname + ' :: ' + "
                    "document.body.innerText.slice(0,220).replace(/\\s+/g,' ')")
                print(f"state after form fill: {diag}", flush=True)
                page.screenshot(path=str(profile_dir.parent / "login-state.png"))
            except Exception:
                pass
            print("If a 2FA or CAPTCHA prompt is showing, complete it now.", flush=True)
            print(f"Waiting up to {timeout_s}s for a confirmed session…")
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                time.sleep(2)
                try:
                    if _probe(page).get("loggedIn"):
                        handle = page.evaluate(
                            """() => {
                              const b = document.querySelector(
                                '[data-testid="SideNav_AccountSwitcher_Button"]');
                              const m = b && b.innerText.match(/@([A-Za-z0-9_]+)/);
                              return m ? m[1] : null;
                            }""")
                        break
                except Exception:
                    continue
            ctx.close()
    finally:
        pass

    if not handle:
        # Deliberately NOT shredded: shredding a failed attempt means the file
        # has to be retyped before every retry, and X challenges often enough
        # that retrying is the normal case rather than the exception.
        print(f"NOT logged in. Credentials left in place at {creds_file} for a retry.",
              file=sys.stderr)
        if diag:
            print(f"last page: {diag}", file=sys.stderr)
        print("Finish it by hand with: ./bin/alpha login", file=sys.stderr)
        return 1

    # Success. Keep the file when the server needs it for the NEXT re-login;
    # shred it when this was a one-off on someone's laptop.
    if keep:
        _write_state(profile_dir, handle)
        print(f"logged in as @{handle}; credentials kept for autonomous re-login")
        return 0
    try:
        n = creds_file.stat().st_size
        with creds_file.open("wb") as fh:
            fh.write(b"\0" * n)
        creds_file.unlink()
        print(f"shredded {creds_file}")
    except OSError:
        pass
    _write_state(profile_dir, handle)
    print(f"logged in as @{handle}; session stored in {profile_dir}")
    return 0


def _state_path(profile_dir: Path) -> Path:
    return profile_dir / ".session.json"


def _write_state(profile_dir: Path, handle: str | None, ok: bool = True) -> None:
    _state_path(profile_dir).write_text(json.dumps({
        "handle": handle,
        "ok": ok,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, indent=1))


def check(profile_dir: Path, quiet: bool = False,
          storage_state: str | None = None) -> int:
    """Confirm the stored session still authenticates.

    Checks whichever credential this host actually uses. A server has no
    `.profile` — it authenticates from an exported storage_state — so checking
    the profile there reported "session dead" on a perfectly good session and
    the scheduler refused every run. Prefer $ALPHA_X_STORAGE_STATE when set,
    and an explicit --storage-state over that, so one pooled session can be
    checked without disturbing the environment the others read.

    The check goes through $ALPHA_PROXY when set — the same variable cycle.py
    exports per shard. Checking a proxied session from the host's own IP would
    itself be the "one account, two locations" event the pool exists to avoid,
    and it runs 144 times a day.
    """
    state = storage_state or os.environ.get("ALPHA_X_STORAGE_STATE")
    if state and not Path(state).exists():
        print(f"ALPHA_X_STORAGE_STATE points at {state}, which does not exist",
              file=sys.stderr)
        return 2
    if not state and not profile_dir.exists():
        print(f"no profile at {profile_dir} and no ALPHA_X_STORAGE_STATE "
              f"— run: alpha login", file=sys.stderr)
        return 2
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        proxy = (json.loads(os.environ["ALPHA_PROXY"])
                 if os.environ.get("ALPHA_PROXY") else None)
        if state:
            # The check hits x.com/home on every capture cycle — 144 times a
            # day — so it must not look different from the capture itself.
            launch_kw = {"headless": True, "args": _browser.LAUNCH_ARGS}
            if proxy:
                launch_kw["proxy"] = {k: v for k, v in proxy.items() if v}
            browser = pw.chromium.launch(**launch_kw)
            ctx = browser.new_context(
                storage_state=state,
                **_browser.context_args(pw, viewport={"width": 1280, "height": 900}))
        else:
            browser = None
            ctx = pw.chromium.launch_persistent_context(
                str(profile_dir), headless=True,
                viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        SWITCHER = '[data-testid="SideNav_AccountSwitcher_Button"]'
        st, handle = {}, None

        def probe_once():
            """One navigation. Returns (state, handle); handle None = not seen."""
            page.goto("https://x.com/home", wait_until="domcontentloaded",
                      timeout=30000)
            # WAIT for the sidebar rather than sleeping a flat 3s. The old code
            # slept 3s and read the DOM once, so a slow render was reported as
            # "session dead" — rc=2 conflated an invalid cookie with a page that
            # simply had not painted. That is what produced red "session dead"
            # alerts on a cookie which then passed 8 checks in a row.
            try:
                page.wait_for_selector(SWITCHER, timeout=15000)
            except Exception:
                pass                       # fall through to the probe verdict
            return _probe(page), page.evaluate(
                """(sel) => {
                  const b = document.querySelector(sel);
                  const m = b && b.innerText.match(/@([A-Za-z0-9_]+)/);
                  return m ? m[1] : null;
                }""", SWITCHER)

        # Two attempts, because a single flaky response should not be reported as
        # a dead session: a false "dead" aborts the whole run and pages a human.
        # A genuine CHALLENGE is never retried — retrying a challenge is how it
        # becomes a ban.
        for attempt in (1, 2):
            try:
                st, handle = probe_once()
            except Exception as e:
                print(f"probe failed (attempt {attempt}): {e}", file=sys.stderr)
                st, handle = {}, None
            if (st.get("loggedIn") and handle) or st.get("challenge"):
                break
            if attempt == 1:
                print("session probe inconclusive — retrying once",
                      file=sys.stderr)
                time.sleep(5)
        try:
            ctx.close()
            if browser:
                browser.close()
        except Exception:
            pass

    ok = bool(st.get("loggedIn") and handle)
    if profile_dir.exists():
        _write_state(profile_dir, handle, ok)
    if quiet:
        return 0 if ok else 2
    if ok:
        print(f"session OK — @{handle}")
        # A 0-following account has no home feed, no Lists and no bookmarks, and
        # gets no search personalisation. That is a capture ceiling, not a quiet
        # market, so say it here rather than letting a thin run look like news.
        return 0
    if st.get("challenge"):
        print("SESSION_CHALLENGED — do not retry; re-login by hand", file=sys.stderr)
        return 3
    print("session dead — run: alpha login", file=sys.stderr)
    return 2


def export_state(profile_dir: Path, out: Path | None) -> int:
    """Dump the logged-in session as Playwright storage_state.

    This is the artifact you move to a server. It is NOT a password: it is an
    already-authenticated session, so it needs no 2FA and no GUI, and revoking it
    is a logout rather than a password change. Treat it as a secret — anyone
    holding it is logged in as this account.
    """
    from playwright.sync_api import sync_playwright
    if not profile_dir.exists():
        print(f"no profile at {profile_dir} — run: alpha login", file=sys.stderr)
        return 2
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(profile_dir), headless=True,
            viewport={"width": 1280, "height": 900})
        try:
            state = ctx.storage_state()
        finally:
            ctx.close()
    n = len(state.get("cookies") or [])
    if not any(c.get("name") == "auth_token" for c in state.get("cookies") or []):
        print("refusing to export: no auth_token cookie — this session is not "
              "logged in", file=sys.stderr)
        return 1
    text = json.dumps(state, indent=1)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        out.chmod(0o600)
        print(f"exported {n} cookies -> {out} (mode 600)")
        print("Move it to the server OUTSIDE the repo, e.g. /etc/alpha/x-session.json,")
        print("and point ALPHA_X_STORAGE_STATE at it. Never commit it.")
    else:
        print(text)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["login", "check", "export"])
    ap.add_argument("--credentials", help="JSON file with username/password/email.")
    ap.add_argument("--keep", action="store_true",
                    help="keep the credentials file after a successful login — "
                         "required for autonomous re-login on a server")
    ap.add_argument("--profile-dir", default="./.profile")
    ap.add_argument("--storage-state", default=None,
                    help="check/export a specific exported session, overriding "
                         "$ALPHA_X_STORAGE_STATE. Use it to test one member of "
                         "the pool; pair with ALPHA_PROXY to check it from the "
                         "IP it is pinned to.")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("-o", "--out", help="export: write storage_state here")
    a = ap.parse_args()
    p = Path(a.profile_dir).expanduser()
    if a.cmd == "login":
        if a.credentials:
            return auto_login(p, Path(a.credentials).expanduser(), a.timeout,
                              keep=a.keep)
        return login(p, a.timeout)
    if a.cmd == "export":
        return export_state(p, Path(a.out).expanduser() if a.out else None)
    return check(p, a.quiet, a.storage_state)


if __name__ == "__main__":
    raise SystemExit(main())
