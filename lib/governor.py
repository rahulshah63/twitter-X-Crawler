#!/usr/bin/env python3
"""Rate governor — a load budget that survives across runs, plus a backoff ladder.

Two things the pipeline had no answer for:

  * **No 429 handling anywhere.** X answers a soft limit with a page, not always
    a status code, so both signals matter: an HTTP 429 on the GraphQL endpoints
    AND the "rate limit exceeded" body text.
  * **No budget that means anything.** A token bucket held in process memory
    resets on every cron invocation, so an hourly job would happily do its full
    allowance 24 times a day and call itself throttled. The budget therefore
    lives on disk, keyed to a rolling window.

The ladder is deliberately steep and short: 60s, 120s, 240s, 480s, 900s, then
stop. Politely retrying a rate limit forever is how a soft limit becomes a
challenge, and a challenge is how an account is lost.

    python governor.py status
    python governor.py reset
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path

WINDOW_S = 3600           # the budget window: loads per rolling hour
DEFAULT_BUDGET = 90       # 50 accounts/hour + headroom for retries and
                          # expansion navigations. A hard ceiling, not a target.
BACKOFF = (60, 120, 240, 480, 900)

# The budget is per SCOPE, and a scope is one session. A rate limit is enforced
# against an account and an egress IP, never against this host, so a single
# shared bucket made every session in a pool compete for one allowance: three
# sessions on three residential IPs would have throttled each other at 90/hour
# between them while each was individually doing a third of that. Single-session
# operation is the scope "_default" and behaves exactly as before.
DEFAULT_SCOPE = "_default"


def _path(vault: Path) -> Path:
    return vault / "state" / "governor.json"


def _blank() -> dict:
    return {"loads": [], "ratelimits": 0, "last_rl": None}


def _load_all(vault: Path) -> dict:
    """The whole file: {"scopes": {name: {loads, ratelimits, last_rl}}}.

    Migrates the flat pre-pool shape ({"loads": [...]}) into the "_default"
    scope on read, so an existing governor.json keeps its rolling hour instead
    of resetting to zero the moment this lands.
    """
    p = _path(vault)
    if not p.exists():
        return {"scopes": {}}
    try:
        d = json.loads(p.read_text())
    except json.JSONDecodeError:
        return {"scopes": {}}
    if "scopes" not in d:
        d = {"scopes": {DEFAULT_SCOPE: {"loads": d.get("loads") or [],
                                        "ratelimits": int(d.get("ratelimits") or 0),
                                        "last_rl": d.get("last_rl")}}}
    d.setdefault("scopes", {})
    return d


def _load(vault: Path, scope: str = DEFAULT_SCOPE) -> dict:
    d = _load_all(vault)["scopes"].get(scope) or _blank()
    d.setdefault("loads", [])
    d.setdefault("ratelimits", 0)
    return d


def _save(vault: Path, d: dict, scope: str = DEFAULT_SCOPE) -> None:
    """Read-modify-write the WHOLE file, replacing one scope. Callers hold the
    lock: several shard workers write this file concurrently, and a blind
    overwrite of the file from one of them would drop the others' loads."""
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    all_ = _load_all(vault)
    all_["scopes"][scope] = d
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(all_))
    os.replace(tmp, p)


class Governor:
    """Tracks page loads and rate-limit events across processes."""

    def __init__(self, vault: Path, budget: int = DEFAULT_BUDGET,
                 scope: str = DEFAULT_SCOPE):
        self.vault = Path(vault)
        self.budget = budget
        self.scope = scope or DEFAULT_SCOPE
        self.rl_this_run = 0

    def _lock(self):
        d = self.vault / "state"
        d.mkdir(parents=True, exist_ok=True)
        lk = d / ".governor.lock"
        lk.touch(exist_ok=True)
        return lk.open("r+")

    def _prune(self, d: dict, now: float) -> list:
        d["loads"] = [t for t in d["loads"] if now - t < WINDOW_S]
        return d["loads"]

    def spent(self) -> int:
        return len(self._prune(_load(self.vault, self.scope), time.time()))

    def allow(self) -> tuple[bool, str]:
        """Is there budget for one more page load in this rolling hour?"""
        now = time.time()
        d = _load(self.vault, self.scope)
        n = len(self._prune(d, now))
        if n >= self.budget:
            oldest = min(d["loads"]) if d["loads"] else now
            return False, (f"hourly budget spent ({n}/{self.budget}); "
                           f"resets in {int(WINDOW_S - (now - oldest))}s")
        return True, ""

    def charge(self, n: int = 1) -> None:
        with self._lock() as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                now = time.time()
                d = _load(self.vault, self.scope)
                self._prune(d, now)
                d["loads"].extend([now] * n)
                # Record the ceiling this scope is actually charged against.
                # `governor status` otherwise reports every scope against its
                # own CLI default of 90 — so a session capped at 20 showed
                # "2/90" and looked to have 88 loads of headroom it does not
                # have. A budget display that overstates headroom is worse than
                # none.
                d["budget"] = self.budget
                _save(self.vault, d, self.scope)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def rate_limited(self) -> tuple[float, bool]:
        """Record a rate-limit hit. Returns (sleep_seconds, should_abort).

        Counted per RUN, not per hour: five in one cycle means X is actively
        pushing back right now, and the correct response is to stop rather than
        to keep proving it.
        """
        self.rl_this_run += 1
        with self._lock() as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                d = _load(self.vault, self.scope)
                d["ratelimits"] = int(d.get("ratelimits") or 0) + 1
                d["last_rl"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _save(self.vault, d, self.scope)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        if self.rl_this_run > len(BACKOFF):
            return 0.0, True
        base = BACKOFF[self.rl_this_run - 1]
        # Jitter so several workers backing off together do not retry in lockstep
        # and produce the same burst that triggered the limit.
        return base * random.uniform(0.8, 1.3), False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["status", "reset"])
    ap.add_argument("--vault", default=str(Path(__file__).resolve().parent.parent / "vault"))
    ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    ap.add_argument("--scope", default=None,
                    help="one session's bucket; default is every scope on file")
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()

    if a.cmd == "reset":
        scopes = ([a.scope] if a.scope
                  else list(_load_all(vault)["scopes"]) or [DEFAULT_SCOPE])
        for s in scopes:
            _save(vault, _blank(), s)
        print(f"governor reset: {', '.join(scopes)}")
        return 0

    # Show every scope. With a pool the interesting number is the BUSIEST
    # session, and a single total would hide one session carrying the roster
    # while the rest sit quarantined.
    scopes = [a.scope] if a.scope else (sorted(_load_all(vault)["scopes"])
                                        or [DEFAULT_SCOPE])
    for s in scopes:
        # Prefer the budget the scope was last charged against over this
        # command's default; --budget still overrides when given explicitly.
        known = _load(vault, s).get("budget")
        budget = a.budget if a.budget != DEFAULT_BUDGET else int(known or a.budget)
        g = Governor(vault, budget, s)
        d = _load(vault, s)
        n = g.spent()
        ok, why = g.allow()
        print(f"{s}")
        print(f"  loads this hour   {n}/{budget}" + ("" if ok else f"  BLOCKED: {why}"))
        print(f"  rate-limit events {d.get('ratelimits', 0)} total"
              + (f", last {d['last_rl']}" if d.get("last_rl") else ""))
    print(f"  backoff ladder    {', '.join(str(b) + 's' for b in BACKOFF)}, then abort")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
