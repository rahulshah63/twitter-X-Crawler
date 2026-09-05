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


def _path(vault: Path) -> Path:
    return vault / "state" / "governor.json"


def _load(vault: Path) -> dict:
    p = _path(vault)
    if not p.exists():
        return {"loads": [], "ratelimits": 0, "last_rl": None}
    try:
        d = json.loads(p.read_text())
    except json.JSONDecodeError:
        return {"loads": [], "ratelimits": 0, "last_rl": None}
    d.setdefault("loads", [])
    d.setdefault("ratelimits", 0)
    return d


def _save(vault: Path, d: dict) -> None:
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, p)


class Governor:
    """Tracks page loads and rate-limit events across processes."""

    def __init__(self, vault: Path, budget: int = DEFAULT_BUDGET):
        self.vault = Path(vault)
        self.budget = budget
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
        return len(self._prune(_load(self.vault), time.time()))

    def allow(self) -> tuple[bool, str]:
        """Is there budget for one more page load in this rolling hour?"""
        now = time.time()
        d = _load(self.vault)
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
                d = _load(self.vault)
                self._prune(d, now)
                d["loads"].extend([now] * n)
                _save(self.vault, d)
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
                d = _load(self.vault)
                d["ratelimits"] = int(d.get("ratelimits") or 0) + 1
                d["last_rl"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _save(self.vault, d)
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
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()
    g = Governor(vault, a.budget)
    if a.cmd == "reset":
        _save(vault, {"loads": [], "ratelimits": 0, "last_rl": None})
        print("governor reset")
        return 0
    d = _load(vault)
    n = g.spent()
    ok, why = g.allow()
    print(f"  loads this hour   {n}/{a.budget}" + ("" if ok else f"  BLOCKED: {why}"))
    print(f"  rate-limit events {d.get('ratelimits', 0)} total"
          + (f", last {d['last_rl']}" if d.get("last_rl") else ""))
    print(f"  backoff ladder    {', '.join(str(b) + 's' for b in BACKOFF)}, then abort")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
