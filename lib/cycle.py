#!/usr/bin/env python3
"""Run one capture cycle across the session pool, in parallel.

Shards the accounts that are DUE across the healthy sessions and runs one worker
process per session. Process isolation rather than threads, because each worker
owns a browser: a crashed Chromium then costs one shard, not the cycle.

    python cycle.py --window-hours 10
    python cycle.py --due-only --max-minutes 45

**Due-based, not all-or-nothing.** Each account carries `cadence_h`; a cycle
picks up only what is overdue. That is what lets 25 curated accounts run hourly
while a 253-account long tail rolls through twice a day, on one schedule and
without starving the tail — `hwm.json` already records `last_ok` per account, so
the state this needs is state that already exists.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

LIB = Path(__file__).resolve().parent
ROOT = LIB.parent
sys.path.insert(0, str(LIB))

EXIT_CHALLENGED = 3          # matches lib/timeline_capture.py

import hwm          # noqa: E402
import sessions     # noqa: E402


def due_accounts(accounts_cfg: Path, vault: Path, *, due_only: bool,
                 now: datetime) -> list[dict]:
    raw = yaml.safe_load(accounts_cfg.read_text()) or {}
    d = raw.get("defaults") or {}
    state = hwm.load(vault)
    out = []
    for row in raw.get("accounts") or []:
        row = {"handle": row} if isinstance(row, str) else dict(row)
        if row.get("enabled") is False:
            continue
        handle = str(row["handle"]).lstrip("@")
        cadence = float(row.get("cadence_h", d.get("cadence_h", 10)))
        if due_only:
            rec = (state.get("accounts") or {}).get(hwm.key(handle)) or {}
            last = rec.get("last_ok")
            if last:
                try:
                    when = datetime.fromisoformat(last)
                    if now - when < timedelta(hours=cadence):
                        continue      # not due yet
                except ValueError:
                    pass
        row["handle"] = handle
        row["_cadence_h"] = cadence
        out.append(row)
    return out


def run_shard(sess: sessions.Session, handles: list[str], args, run_id: str,
              vault: Path) -> dict:
    """One session, one subprocess, its own browser and its own egress IP."""
    if not handles:
        return {"session": sess.name, "accounts": 0, "exit": 0}
    cmd = [sys.executable, str(LIB / "timeline_capture.py"),
           "--vault", str(vault),
           "--window-hours", str(args.window_hours),
           "--max-minutes", str(args.max_minutes),
           "--driver", "playwright",
           "--storage-state", str(Path(sess.storage_state).expanduser()),
           "--run-id", run_id,
           "--shard", sess.name,
           "--budget", str(sess.max_loads_per_hour),
           "--governor-scope", sess.name,
           "--no-rotate"]
    if args.headless:
        cmd.append("--headless")
    if args.no_shots:
        cmd.append("--no-shots")
    for h in handles:
        cmd += ["--only", h]
    env = dict(os.environ)
    if sess.proxy:
        env["ALPHA_PROXY"] = json.dumps(sess.proxy)
    if sess.browser_id:
        env["ALPHA_BROWSER_ID"] = json.dumps(sess.browser_id)

    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    rc = p.returncode
    why = ""
    for line in (p.stdout or "").splitlines():
        if line.startswith("ABORT:"):
            why = line.split(":", 1)[1].strip()
    if p.stderr.strip():
        print(f"[{sess.name}] {p.stderr.strip()[-300:]}", file=sys.stderr)

    # A challenge quarantines the session; the run continues on the rest.
    # Exit 3 IS a challenge, whether or not the marker line made it to stdout —
    # relying on the ABORT: line alone recorded s01's challenge as a plain
    # "exit3", which does not quarantine, so the next cycle would have retried a
    # session X had just flagged. Retrying a challenge is how it becomes a ban.
    if rc == EXIT_CHALLENGED:
        why = "SESSION_CHALLENGED"
    sessions.mark(vault, sess.name, ok=(rc == 0),
                  why=why or (f"exit{rc}" if rc else ""), loads=len(handles))
    return {"session": sess.name, "accounts": len(handles), "exit": rc,
            "why": why, "duration_s": round(time.time() - t0, 1),
            "stdout_tail": (p.stdout or "").strip().splitlines()[-1:]}


def probe_session(sess: sessions.Session, vault: Path) -> bool:
    """One `session check` against a quarantined session — ONE page load, never
    a crawl, and through that session's own proxy so it is seen from the IP it
    is pinned to.

    A challenge is often an interstitial rather than an invalidated session:
    measured 2026-09-09, s01 was challenged and its stored cookies still
    authenticated forty minutes later. Without this, a third of the roster stays
    dark until a human notices. With it, the common case heals itself and only a
    genuinely dead session waits for a person.
    """
    env = dict(os.environ)
    if sess.proxy:
        env["ALPHA_PROXY"] = json.dumps(sess.proxy)
    if sess.browser_id:
        env["ALPHA_BROWSER_ID"] = json.dumps(sess.browser_id)
    env.pop("ALPHA_X_STORAGE_STATE", None)     # --storage-state is authoritative
    cmd = [sys.executable, str(LIB / "session.py"), "check",
           "--storage-state", str(Path(sess.storage_state).expanduser()),
           "--quiet"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0


def run_probes(pool: list, vault: Path, now: datetime) -> list[str]:
    """Probe every quarantined session whose cooldown has elapsed. Returns the
    names that came back."""
    recovered = []
    for s in sessions.probe_due(pool, vault, now):
        rung = int((s.health or {}).get("probe_rung") or 0)
        wait = sessions.QUARANTINE_PROBE_MIN[rung]
        if probe_session(s, vault):
            sessions.clear_quarantine(vault, s.name)
            recovered.append(s.name)
            print(f"  probe {s.name}: PASSED after {wait}m — back in the pool")
        else:
            n = sessions.probe_failed(vault, s.name)
            nxt = (f"{sessions.QUARANTINE_PROBE_MIN[n]}m"
                   if n < len(sessions.QUARANTINE_PROBE_MIN) else "never (needs a human)")
            print(f"  probe {s.name}: failed (rung {n}) — next attempt in {nxt}")
    return recovered


# Fields that are a straight sum across shards. `posts` is the one that matters
# most: run_capture.sh reads it to decide whether to trigger the note pass.
_SUM = ("accounts", "failed", "posts", "skipped", "shots", "shots_missing",
        "expanded", "rate_limits")


def merge_summaries(vault: Path, run_id: str, shards: list[str], *,
                    verdict: int, duration_s: float) -> dict:
    """Fold the per-shard `last_run.<shard>.json` files into `last_run.json`.

    Without this the pool is silently half-wired. Shard workers write
    `last_run.<shard>.json` (they must — ten processes appending to one file
    interleave), but TWO consumers only ever read the unsharded name:
    `run_capture.sh`, which tests `posts > 0` to touch state/notes-trigger, and
    notify.run_report. So flipping USE_POOL=1 without this would keep capturing
    posts while the LLM note pass never fired again and every Telegram card
    reported a stale single-session run — both failures being of the kind that
    look completely healthy from the outside.
    """
    out = {"run_id": run_id, "shards": []}
    for k in _SUM:
        out[k] = 0
    worst_ratio, worst = -1.0, None
    for name in shards:
        f = vault / "state" / f"last_run.{name}.json"
        if not f.exists():
            continue
        try:
            s = json.loads(f.read_text())
        except json.JSONDecodeError:
            continue
        # Only THIS cycle's file. A shard that was quarantined, had no due
        # accounts, or crashed before writing leaves last cycle's file on disk,
        # and folding that in would re-count posts that were already noted —
        # and re-fire the note pass on an empty cycle.
        if str(s.get("run_id")) != str(run_id):
            continue
        for k in _SUM:
            out[k] += int(s.get(k) or 0)
        cap = int(s.get("budget") or 0) or 90
        spent = int(s.get("budget_spent") or 0)
        if spent / cap > worst_ratio:
            worst_ratio, worst = spent / cap, (spent, cap)
        out["shards"].append({"shard": name, "posts": int(s.get("posts") or 0),
                              "accounts": int(s.get("accounts") or 0),
                              "budget_spent": spent, "budget": cap,
                              "exit": int(s.get("exit") or 0)})
        out.setdefault("window_hours", s.get("window_hours"))
    # The budget line reports the BUSIEST session, not the total: a pooled
    # total against one ceiling is a meaningless ratio, and the number a human
    # needs is how close the most-loaded login is to its own limit.
    out["budget_spent"], out["budget"] = worst if worst else (0, 90)
    out["duration_s"] = round(duration_s, 1)
    out["exit"] = verdict
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--accounts", default=str(ROOT / "config" / "accounts.yaml"))
    ap.add_argument("--sessions", default=str(ROOT / "config" / "sessions.yaml"))
    ap.add_argument("--vault", default=str(ROOT / "vault"))
    ap.add_argument("--window-hours", type=float, default=10.0)
    ap.add_argument("--max-minutes", type=float, default=45.0)
    ap.add_argument("--due-only", action="store_true",
                    help="only accounts overdue against their cadence_h")
    ap.add_argument("--max-parallel", type=int, default=10)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--no-shots", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    vault = Path(a.vault).expanduser()
    now = datetime.now(timezone.utc)
    pool = sessions.load_pool(Path(a.sessions).expanduser())
    if not pool:
        print(f"no session pool at {a.sessions} — see config/sessions.yaml.example",
              file=sys.stderr)
        return 1
    # Before deciding who is usable, give quarantined sessions their scheduled
    # probe. A challenge that has since cleared should not cost the roster a
    # shard until someone happens to look.
    recovered = run_probes(pool, vault, now)

    live = sessions.usable(pool, vault)
    if not live:
        print("no usable sessions (missing state files, or all quarantined)",
              file=sys.stderr)
        return 2

    accts = due_accounts(Path(a.accounts).expanduser(), vault,
                         due_only=a.due_only, now=now)
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    if not accts:
        # Stamp an EMPTY summary rather than returning early. Two consumers read
        # state/last_run.json unconditionally after a run — run_capture.sh, to
        # decide whether to touch state/notes-trigger, and notify.run_report —
        # so leaving the previous run's file in place made a do-nothing cycle
        # report the LAST cycle's numbers. Observed: a "nothing due" cycle
        # logged `dur=0s` alongside a stale `posts: 1` and spuriously woke the
        # note pass. A cycle that did nothing has to say it did nothing.
        print("nothing due")
        if not a.dry_run:
            (vault / "state").mkdir(parents=True, exist_ok=True)
            (vault / "state" / "last_run.json").write_text(json.dumps({
                "run_id": run_id, "accounts": 0, "failed": 0, "posts": 0,
                "skipped": 0, "shots": 0, "shots_missing": 0, "expanded": 0,
                "rate_limits": 0, "budget_spent": 0, "budget": 0,
                "window_hours": a.window_hours, "duration_s": 0.0,
                "exit": 0, "nothing_due": True, "shards": []}))
        return 0
    buckets = sessions.shard([x["handle"] for x in accts], pool, vault)

    if a.dry_run:
        print(f"run {run_id}: {len(accts)} due across {len(live)}/{len(pool)} sessions")
        for s in live:
            hs = buckets.get(s.name, [])
            print(f"  {s.name:<8} {len(hs):>4} accts  "
                  f"proxy={(s.proxy or {}).get('server', 'host IP')}")
        return 0

    print(f"cycle {run_id}: {len(accts)} accounts, {len(live)} sessions")
    t_cycle = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=min(a.max_parallel, len(live))) as ex:
        futs = [ex.submit(run_shard, s, buckets.get(s.name, []), a, run_id, vault)
                for s in live]
        for f in futs:
            r = f.result()
            results.append(r)
            print(f"  {r['session']:<8} accts={r['accounts']:<4} exit={r['exit']} "
                  f"{r.get('why','')} {r.get('duration_s','')}s")

    bad = [r for r in results if r["exit"] not in (0,)]
    verdict = 0 if len(bad) < len(results) else 1
    summary = {"run_id": run_id, "sessions": len(live), "accounts": len(accts),
               "failed_shards": len(bad),
               "quarantined": [r["session"] for r in results
                               if r.get("why") == "SESSION_CHALLENGED"]}
    (vault / "state").mkdir(parents=True, exist_ok=True)
    (vault / "state" / "last_cycle.json").write_text(json.dumps(summary))

    merged = merge_summaries(vault, run_id, [s.name for s in live],
                             verdict=verdict, duration_s=time.time() - t_cycle)
    if recovered:
        merged["recovered_sessions"] = recovered
    (vault / "state" / "last_run.json").write_text(json.dumps(merged))

    summary["posts"] = merged["posts"]
    print(json.dumps(summary))
    # A cycle is a failure only if EVERY shard failed; one sick session is
    # expected and is exactly what the pool is for.
    return verdict


if __name__ == "__main__":
    raise SystemExit(main())
