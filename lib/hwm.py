#!/usr/bin/env python3
"""Per-account high-water marks — the dedupe state for timeline capture.

Replaces `.seen.json` for the timeline path (the search path keeps using it).
The difference matters at 300 accounts:

  * `.seen.json` holds every status_id ever seen, grows forever, and is rewritten
    only at the END of a run — so a crash loses the whole run's dedupe state.
  * This holds ONE id per account, is bounded by the roster, and is committed
    after every account, so a crash costs one account.

Snowflake ids are monotonic, so `status_id <= max_status_id` is an exact
"already captured" test with no set membership at all.

One deliberate policy change: a post is marked captured because it was
*captured*, never because it scored well. `.seen.json` conflated the two, so
raising the score bar could never re-admit a post it had already skipped.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1


def path(vault: Path) -> Path:
    return vault / "state" / "hwm.json"


@contextmanager
def _locked(vault: Path):
    """Serialise read-modify-write. Cheap: the file is ~25KB at 300 accounts."""
    d = vault / "state"
    d.mkdir(parents=True, exist_ok=True)
    lk = d / ".hwm.lock"
    lk.touch(exist_ok=True)
    with lk.open("r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load(vault: Path) -> dict:
    p = path(vault)
    if not p.exists():
        return {"version": VERSION, "accounts": {}, "cursor": 0}
    try:
        d = json.loads(p.read_text())
    except json.JSONDecodeError:
        return {"version": VERSION, "accounts": {}, "cursor": 0}
    d.setdefault("accounts", {})
    d.setdefault("cursor", 0)
    return d


def _save(vault: Path, state: dict) -> None:
    """Atomic: write a sibling temp file, fsync, rename. APFS rename is atomic,
    so a crash mid-write leaves the previous state intact rather than a truncated
    file that would silently reset every mark to zero."""
    p = path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    with tmp.open("w") as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)


def key(handle: str) -> str:
    return "@" + str(handle).lstrip("@").lower()


def get(state: dict, handle: str) -> int:
    rec = (state.get("accounts") or {}).get(key(handle)) or {}
    try:
        return int(rec.get("max_status_id") or 0)
    except (TypeError, ValueError):
        return 0


def commit(vault: Path, handle: str, max_id: int | str | None,
           run_id: str, kept: int) -> None:
    """Advance one account's mark. Call AFTER its posts are durably written."""
    with _locked(vault):
        state = load(vault)
        rec = state["accounts"].setdefault(key(handle), {})
        old = int(rec.get("max_status_id") or 0)
        new = int(max_id or 0)
        # Never move a mark backwards: a partial run must not re-open posts the
        # previous run already captured.
        rec["max_status_id"] = str(max(old, new))
        rec["last_ok"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rec["last_run"] = run_id
        rec["last_kept"] = kept
        rec["fail_streak"] = 0
        _save(vault, state)


def note_failure(vault: Path, handle: str, why: str) -> int:
    with _locked(vault):
        state = load(vault)
        rec = state["accounts"].setdefault(key(handle), {})
        rec["fail_streak"] = int(rec.get("fail_streak") or 0) + 1
        rec["last_fail"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rec["last_fail_why"] = why
        _save(vault, state)
        return rec["fail_streak"]


def fmt_h(hours: float | None) -> str:
    """`1h44`, `52m`, `2d 3h`. Minutes below an hour, days above a day — a bare
    decimal like `1.73h` is the kind of number a reader has to convert before
    they can react to it."""
    if hours is None:
        return "—"
    m = int(round(hours * 60))
    if m < 60:
        return f"{m}m"
    if m < 24 * 60:
        return f"{m // 60}h{m % 60:02d}"
    return f"{m // 1440}d {(m % 1440) // 60}h"


def coverage(vault: Path, handles: list[str]) -> dict:
    """The OBSERVED revisit interval, from `last_ok`.

    Measured rather than computed, and the two disagree in exactly the case that
    matters. The arithmetic — roster / visits-per-hour — assumes every run
    succeeds and every account is equally due; what actually goes wrong is
    starvation. Seven quiet handles once took all four slots on every run for 34
    hours while that arithmetic still cheerfully said 1h40.

    `hwm.commit` stamps `last_ok` on EVERY visit, including one that found
    nothing, so the spread of ages is the revisit interval itself:

      * in steady round-robin the ages are uniform on [0, T], so the OLDEST age
        is the cycle time T — the number that has to stay under the capture
        window — and the median is about T/2, the typical staleness.
      * an account that is failing or starved shows up as the oldest, by name,
        which is the whole point of reporting it.

    Never-visited accounts are counted separately rather than folded in as
    infinity; a roster addition is `never` for its first cycle and that is not
    a fault.
    """
    state = load(vault)
    accounts = state.get("accounts") or {}
    now = datetime.now(timezone.utc)
    ages: list[tuple[float, str]] = []
    never: list[str] = []
    for h in handles:
        rec = accounts.get(key(h)) or {}
        last = rec.get("last_ok")
        if not last:
            never.append(str(h).lstrip("@"))
            continue
        try:
            when = datetime.fromisoformat(last)
        except ValueError:
            never.append(str(h).lstrip("@"))
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        ages.append(((now - when).total_seconds() / 3600.0, str(h).lstrip("@")))
    ages.sort()
    out = {"n": len(handles), "seen": len(ages), "never": len(never),
           "never_handles": never[:5], "median_h": None,
           "worst_h": None, "worst": None}
    if ages:
        out["median_h"] = ages[len(ages) // 2][0]
        out["worst_h"], out["worst"] = ages[-1]
    return out


def cursor_get(vault: Path) -> int:
    return int(load(vault).get("cursor") or 0)


def cursor_set(vault: Path, i: int) -> None:
    """Where the next cycle starts. A cycle that runs out of time leaves the tail
    of the roster uncaptured; without a cursor that same tail starves forever."""
    with _locked(vault):
        state = load(vault)
        state["cursor"] = int(i)
        _save(vault, state)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./vault")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()
    state = load(vault)
    if a.json:
        json.dump(state, sys.stdout, indent=1, sort_keys=True)
        return 0
    accts = state.get("accounts") or {}
    print(f"cursor: {state.get('cursor', 0)}   accounts tracked: {len(accts)}")
    rows = sorted(accts.items(), key=lambda kv: kv[1].get("last_ok") or "", reverse=True)
    for h, r in rows[:40]:
        print(f"  {h:<24} id={r.get('max_status_id','0'):<20} "
              f"kept={r.get('last_kept','-'):<4} last_ok={r.get('last_ok','never')}"
              + (f"  FAILS={r['fail_streak']}" if r.get("fail_streak") else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
