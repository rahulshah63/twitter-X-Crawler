#!/usr/bin/env python3
"""Per-account timeline capture — the Phase-1 stage. Model-free, schedulable.

Splits at the process boundary: `timeline_worker.mjs` drives the browser and
knows nothing but how to read a page; this file owns every policy decision —
roster, batching, the window, dedupe, scoring, exit codes, backoff.

    python timeline_capture.py --accounts ../config/accounts.yaml --window-hours 10
    python timeline_capture.py --only 0xKarim --window-hours 24 --dry-run

Two rules this stage exists to enforce:

  * **Capture, do not judge.** `--min-score` defaults to 0. A run of the search
    path's default (25) would have dropped 29 of 35 real yield posts, including
    every one that became a note. Author selection is the filter; ranking is a
    reading order applied downstream, not a gate applied here.
  * **Objective metadata only.** Phase 1 emits what the page states. Nothing
    here writes a summary, a confidence, or a note — that is Phase 2's job.

Exit codes match the search path: 0 ok, 2 session expired, 3 challenged (also
touches .capture.disabled), 4 rate-limited out, 5 selector drift.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

import governor as gov
import hwm
import snowflake
from score import score_post

LIB = Path(__file__).resolve().parent
ROOT = LIB.parent

EXIT_OK, EXIT_EXPIRED, EXIT_CHALLENGED, EXIT_RATELIMIT, EXIT_DRIFT = 0, 2, 3, 4, 5


@dataclass
class Account:
    handle: str
    tier: int = 2
    max_posts: int = 60
    # The round cap must NEVER be what ends an account — the window boundary
    # should be. Measured on @blknoiz06 over the same window: 8 rounds -> 13
    # posts, 4/11 gold, stop=rounds. 25 rounds -> 16 posts, stop=rounds. 40
    # rounds -> 38 posts, 11/11 gold, stop=window, 52s. Rounds are cheap (a
    # scroll and an extract); `budget_s` is the real backstop, so set this high
    # and let time bound the account.
    scroll_rounds: int = 60
    stall_limit: int = 4
    budget_s: int = 120
    scroll_px: int = 700
    drop_reposts: bool = True
    dump_html: bool = False
    cadence_h: float = 1.0
    signal_type: list = field(default_factory=list)
    hwm_id: int = 0
    floor_id: int = 0


def load_roster(cfg_path: Path, only: list[str] | None, tiers: list[int] | None,
                window_hours: float, vault: Path,
                dump_html: bool = False) -> list[Account]:
    if only:
        raw = {"defaults": {}, "accounts": [{"handle": h} for h in only]}
    else:
        raw = yaml.safe_load(cfg_path.read_text()) or {}
    d = raw.get("defaults") or {}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    floor_id = snowflake.floor_id_for(cutoff)
    state = hwm.load(vault)

    out: list[Account] = []
    for row in raw.get("accounts") or []:
        row = {"handle": row} if isinstance(row, str) else dict(row)
        if row.get("enabled") is False:
            continue
        if tiers and int(row.get("tier", d.get("tier", 2))) not in tiers:
            continue
        handle = str(row["handle"]).lstrip("@")
        # Per-account override -> roster `defaults:` -> the dataclass default.
        # Never repeat a default value here: a second copy silently wins over the
        # dataclass and makes tuning look like it did nothing, which is exactly
        # what a hardcoded `scroll_rounds=8` did until it was caught.
        base = Account(handle=handle)

        def pick(field, cast=int):
            if field in row:
                return cast(row[field])
            if field in d:
                return cast(d[field])
            return getattr(base, field)

        out.append(Account(
            handle=handle,
            tier=pick("tier"),
            max_posts=pick("max_posts"),
            scroll_rounds=pick("scroll_rounds"),
            stall_limit=pick("stall_limit"),
            budget_s=pick("budget_s"),
            scroll_px=pick("scroll_px"),
            drop_reposts=pick("drop_reposts", bool),
            dump_html=dump_html,
            cadence_h=float(row.get("cadence_h", d.get("cadence_h", 1))),
            signal_type=list(row.get("signal_type") or []),
            hwm_id=hwm.get(state, handle),
            floor_id=floor_id,
        ))
    return out


def batches(accts: list[Account], size: int):
    for i in range(0, len(accts), size):
        yield accts[i:i + size]


def admit(post: dict, acct: Account, floor_id: int) -> tuple[bool, str]:
    """Re-check the worker's decisions. Worker output is untrusted input."""
    sid = post.get("status_id")
    if not snowflake.is_snowflake(sid):
        return False, "bad-status-id"
    i = int(sid)
    if i <= floor_id:
        return False, "out-of-window"
    if i <= acct.hwm_id:
        return False, "already-captured"
    if post.get("is_repost") and acct.drop_reposts:
        return False, "repost"
    return True, ""


def enrich(post: dict, acct: Account, run_id: str, ev: dict,
           window_hours: float, window_start: str) -> dict:
    p = dict(post)
    s, reasons = score_post(p, explain=True)
    p["score"] = s
    p["score_reasons"] = reasons
    p["captured_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    p["run_id"] = run_id
    p["screenshot"] = ev.get("screenshot")
    p["screenshot_error"] = ev.get("screenshot_error")
    # Additive provenance — `classify.py` returns {**post, ...} so these ride
    # through the whole pipeline untouched.
    p["source"] = "timeline"
    p["source_handle"] = "@" + acct.handle
    p["source_tier"] = acct.tier
    p["window_hours"] = window_hours
    p["window_start"] = window_start
    return p


def spawn(batch: list[Account], *, shot_dir: Path, shot_rel: str, shots: bool,
          task_space: str, expand: bool, driver: str = "playwright",
          profile_dir: Path | None = None, headless: bool = False,
          storage_state: str | None = None, governor=None):
    """Run one batch on the chosen driver, yielding a common event stream.

    Both drivers do the same five things — navigate, scroll, evaluate, wait,
    screenshot — so they emit identical events and `eval_capture.py` can score
    one against the other. Playwright is the default because it needs no GUI app
    and its element screenshots are correct without manual clip arithmetic.
    """
    if driver == "playwright":
        import timeline_playwright
        yield from timeline_playwright.run(
            [asdict(a) | {"hwm_id": a.hwm_id, "floor_id": a.floor_id} for a in batch],
            shot_dir=shot_dir, shot_rel=shot_rel, shots=shots, expand=expand,
            profile_dir=profile_dir or (ROOT / ".profile"), headless=headless,
            storage_state=storage_state, governor=governor,
            proxy=json.loads(os.environ["ALPHA_PROXY"])
            if os.environ.get("ALPHA_PROXY") else None)
        return
    # ego-browser does not forward custom env vars into its Node runtime, so the
    # config is prepended to the worker source and the whole thing goes down
    # stdin. Keeps the browser payloads in their own files — still one copy of
    # every selector — while giving the worker a single typed config object.
    # Snowflake ids exceed Number.MAX_SAFE_INTEGER, so they MUST cross into JS as
    # strings. As bare JSON numbers `2095710578677334284` parses to
    # ...334300 and BigInt() then yields ...334272 — a silently wrong window and
    # dedupe boundary. Verified, and it is why a re-run leaked one post.
    def wire(a: Account) -> dict:
        d = asdict(a)
        d["hwm_id"] = str(a.hwm_id)
        d["floor_id"] = str(a.floor_id)
        return d

    cfg = {
        "batch": [wire(a) for a in batch],
        "extract_js": (LIB / "extract.js").read_text(),
        "locate_js": (LIB / "locate_post.js").read_text(),
        "diagnose_js": (LIB / "diagnose.js").read_text(),
        "expand_js": (LIB / "expand_post.js").read_text(),
        "expand": expand,
        "shot_dir": str(shot_dir),
        "shot_rel": shot_rel,
        "shots": bool(shots),
        "task_space": task_space,
    }
    script = ("globalThis.__ALPHA_CFG = " + json.dumps(cfg) + ";\n"
              + (LIB / "timeline_worker.mjs").read_text())
    # cliLog writes to STDERR, not stdout — verified, and the reason an earlier
    # version of this read zero events from a worker that was emitting perfectly.
    # Merge the streams and pick our lines out by prefix, so it keeps working
    # whichever stream ego-browser chooses.
    proc = subprocess.Popen(["ego-browser", "nodejs"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    proc.stdin.write(script)
    proc.stdin.close()
    tail: list[str] = []
    try:
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("JSON{"):
                try:
                    yield json.loads(line[4:])
                except json.JSONDecodeError:
                    continue
            elif line:
                tail = (tail + [line])[-8:]     # keep a little context for errors
    finally:
        proc.stdout.close()
        proc.wait()
        if proc.returncode:
            print(f"  worker rc={proc.returncode}: {' | '.join(tail)[:400]}",
                  file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--accounts", default=str(ROOT / "config" / "accounts.yaml"))
    ap.add_argument("--vault", default=str(ROOT / "vault"))
    ap.add_argument("--only", action="append", help="handle; repeatable, skips the roster")
    ap.add_argument("--tier", type=int, action="append")
    ap.add_argument("--window-hours", type=float, default=10.0)
    ap.add_argument("--batch-size", type=int, default=20)
    ap.add_argument("--limit", type=int, help="cap accounts this cycle")
    ap.add_argument("--due-only", action="store_true",
                    help="only accounts overdue against their cadence_h. With "
                         "--limit this is the rolling slice: fire often, take "
                         "the few that are actually due.")
    ap.add_argument("--max-minutes", type=float, default=240.0)
    ap.add_argument("--min-score", type=int, default=None,
                    help="UNSET by default on purpose — capture does not judge. "
                         "Note a floor of 0 is still a filter: score_post gives "
                         "ordinary posts negative scores, and a live run dropped "
                         "7 of 23 at `--min-score 0`.")
    ap.add_argument("--no-shots", action="store_true")
    ap.add_argument("--dump-html", action="store_true",
                    help="also save each post's raw outerHTML beside its PNG")
    ap.add_argument("--no-expand", action="store_true",
                    help="skip permalink expansion of truncated posts. On by "
                         "default: the folded half is often the half that matters.")
    ap.add_argument("--no-rotate", action="store_true", help="ignore the roster cursor")
    ap.add_argument("--no-shuffle", action="store_true",
                    help="walk the roster in file order (default: shuffled)")
    ap.add_argument("--task-space", default="alpha timeline capture")
    ap.add_argument("--driver", choices=["playwright"], default="playwright",
                    help="playwright only. The ego-browser arm was removed: it "
                         "has no headless mode, so it cannot run unattended, and "
                         "its raw-CDP screenshots needed manual clip arithmetic "
                         "that produced blank captures.")
    ap.add_argument("--profile-dir", default=str(ROOT / ".profile"))
    ap.add_argument("--storage-state", default=None,
                    help="path to an exported session (server use). Defaults to "
                         "$ALPHA_X_STORAGE_STATE. Keep it outside the repo.")
    ap.add_argument("--budget", type=int, default=gov.DEFAULT_BUDGET,
                    help="max page loads per ROLLING HOUR, persisted across runs "
                         "so an hourly cron cannot spend a fresh allowance every "
                         "invocation")
    ap.add_argument("--headless", action="store_true",
                    help="X serves reduced content to obvious headless browsers")
    ap.add_argument("--run-id", default=None,
                    help="share a run dir across parallel shard workers")
    ap.add_argument("--shard", default=None,
                    help="shard name; each worker writes its own files so "
                         "parallel sessions never interleave into one handle")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, touch nothing")
    a = ap.parse_args()

    vault = Path(a.vault).expanduser()
    disabled = vault / ".capture.disabled"
    if disabled.exists() and not a.dry_run:
        print(f"refusing: {disabled} exists ({disabled.read_text().strip()[:80]})",
              file=sys.stderr)
        return EXIT_OK

    roster = load_roster(Path(a.accounts).expanduser(), a.only, a.tier,
                         a.window_hours, vault, dump_html=a.dump_html)
    if not roster:
        print("no accounts in roster", file=sys.stderr)
        return EXIT_OK

    # Resume where the last cycle ran out of time, so a slow cycle degrades into
    # coverage lag instead of a permanently starved tail of the roster.
    start = 0 if (a.only or a.no_rotate) else hwm.cursor_get(vault) % len(roster)
    ordered = roster[start:] + roster[:start]
    if not a.only and not a.no_shuffle:
        # Same accounts, different order every cycle. Visiting 50 profiles in an
        # identical sequence on the hour is a signature; the volume is the same
        # either way, so this costs nothing.
        random.shuffle(ordered)
    if a.due_only:
        # Sort by staleness so a short slice always takes the most overdue,
        # rather than whatever the cursor happened to land on.
        state = hwm.load(vault)
        now = datetime.now(timezone.utc)

        def overdue_by(acc: Account) -> float:
            rec = (state.get("accounts") or {}).get(hwm.key(acc.handle)) or {}
            last = rec.get("last_ok")
            if not last:
                return 1e9                      # never captured: most overdue
            try:
                age_h = (now - datetime.fromisoformat(last)).total_seconds() / 3600
            except ValueError:
                return 1e9
            cadence = float(getattr(acc, "cadence_h", 0) or a.window_hours)
            return age_h - cadence               # >0 means due

        ordered = sorted(ordered, key=overdue_by, reverse=True)
        ordered = [x for x in ordered if overdue_by(x) > 0]
        if not ordered:
            print("nothing due")
            return EXIT_OK
    if a.limit:
        ordered = ordered[:a.limit]

    governor = gov.Governor(vault, a.budget)
    run_id = a.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    window_start = (datetime.now(timezone.utc)
                    - timedelta(hours=a.window_hours)).isoformat(timespec="seconds")
    floor_id = roster[0].floor_id

    if a.dry_run:
        print(f"run_id      {run_id}")
        print(f"window      {a.window_hours}h  (floor id {floor_id} = "
              f"{snowflake.to_dt(floor_id).isoformat()})")
        print(f"roster      {len(roster)} accounts, starting at index {start}")
        print(f"this cycle  {len(ordered)} accounts in "
              f"{(len(ordered) + a.batch_size - 1)//a.batch_size} batches")
        print(f"shots       {'off' if a.no_shots else 'on'}")
        for acc in ordered[:10]:
            print(f"  @{acc.handle:<22} tier={acc.tier} cap={acc.max_posts} "
                  f"hwm={acc.hwm_id or '-'}")
        if len(ordered) > 10:
            print(f"  ... {len(ordered)-10} more")
        return EXIT_OK

    raw = vault / "raw" / run_id
    shots_dir = raw / "screenshots"
    raw.mkdir(parents=True, exist_ok=True)
    shots_dir.mkdir(parents=True, exist_ok=True)

    by_handle = {acc.handle: acc for acc in ordered}
    n_posts = n_skip = n_shots = n_missing = n_fail = n_expanded = n_rl = 0
    verdict = EXIT_OK
    t_start = time.time()
    done_idx = 0

    # Each shard owns its own files. Appending from ten processes into one
    # handle interleaves partial lines; separate files merge cleanly later.
    sfx = f".{a.shard}" if a.shard else ""
    with (raw / f"candidates{sfx}.jsonl").open("w") as fc, \
         (raw / f"skipped{sfx}.jsonl").open("w") as fs, \
         (raw / f"accounts{sfx}.jsonl").open("w") as fa, \
         (vault / f"queue{sfx}.jsonl").open("a") as fq:

        pending: dict[str, list[dict]] = {}
        written: dict[str, dict] = {}   # status_id -> row, amendable until flush

        for batch in batches(ordered, a.batch_size):
            if (time.time() - t_start) / 60 > a.max_minutes:
                print(f"stopping: {a.max_minutes}min budget reached", file=sys.stderr)
                break

            for ev in spawn(batch, shot_dir=shots_dir,
                            shot_rel=f"raw/{run_id}/screenshots",
                            shots=not a.no_shots, task_space=a.task_space,
                            expand=not a.no_expand, driver=a.driver,
                            profile_dir=Path(a.profile_dir).expanduser(),
                            headless=a.headless,
                            storage_state=a.storage_state,
                            governor=governor):
                kind = ev.get("ev")

                if kind == "post":
                    acct = by_handle.get(ev.get("handle"))
                    if not acct:
                        continue
                    ok, why = admit(ev.get("post") or {}, acct, floor_id)
                    if not ok:
                        n_skip += 1
                        fs.write(json.dumps({
                            "status_id": (ev.get("post") or {}).get("status_id"),
                            "handle": ev.get("handle"), "reason": why}) + "\n")
                        continue
                    row = enrich(ev["post"], acct, run_id, ev,
                                 a.window_hours, window_start)
                    if a.min_score is not None and row["score"] < a.min_score:
                        n_skip += 1
                        fs.write(json.dumps({"status_id": row["status_id"],
                                             "handle": ev.get("handle"),
                                             "reason": f"score<{a.min_score}"}) + "\n")
                        continue
                    # Buffered, not written yet: the expansion pass runs after
                    # the scroll loop and rewrites text/links/score in place.
                    written[str(row["status_id"])] = row
                    pending.setdefault(acct.handle, []).append(row)
                    n_posts += 1
                    if row.get("screenshot"):
                        n_shots += 1
                    if row.get("screenshot_error"):
                        n_missing += 1

                elif kind == "expand":
                    sid = str(ev.get("status_id"))
                    row = written.get(sid)
                    if row and ev.get("text"):
                        before = len(row.get("text") or "")
                        row["text"] = ev["text"]
                        row["links"] = sorted(set((row.get("links") or [])
                                                  + (ev.get("links") or [])))
                        row["truncated"] = bool(ev.get("still_truncated"))
                        row["expanded"] = True
                        row["text_len_before"] = before
                        # The permalink screenshot supersedes the feed one: it
                        # shows the post unfolded.
                        if ev.get("screenshot"):
                            row["screenshot"] = ev["screenshot"]
                            row["screenshot_error"] = None
                        elif ev.get("screenshot_error"):
                            row["screenshot_error"] = ev["screenshot_error"]
                        # Re-score: the folded half changes what the post says,
                        # so a score computed on the stub is simply wrong.
                        row["score"], row["score_reasons"] = score_post(row, explain=True)
                        n_expanded += 1

                elif kind == "account_done":
                    handle = ev.get("handle")
                    fa.write(json.dumps(ev) + "\n")
                    rows = pending.pop(handle, [])
                    for r in rows:
                        line = json.dumps(r)
                        fc.write(line + "\n")
                        fq.write(line + "\n")
                        written.pop(str(r["status_id"]), None)
                    # Durability before the mark: a mark committed ahead of the
                    # rows it covers would skip those posts forever.
                    fc.flush(); fq.flush(); os.fsync(fc.fileno()); os.fsync(fq.fileno())
                    if rows:
                        hwm.commit(vault, handle,
                                   max(int(r["status_id"]) for r in rows),
                                   run_id, len(rows))
                    done_idx += 1
                    print(f"  @{handle:<22} kept={ev.get('kept',0):<3} "
                          f"shots={ev.get('shots',0):<3} stop={ev.get('stop')} "
                          f"{ev.get('duration_s')}s")

                elif kind == "account_fail":
                    n_fail += 1
                    handle = ev.get("handle")
                    fa.write(json.dumps(ev) + "\n")
                    hwm.note_failure(vault, handle, ev.get("why", "?"))
                    print(f"  @{handle:<22} FAIL {ev.get('why')}", file=sys.stderr)

                elif kind in ("rate_limited", "budget_exhausted"):
                    n_rl += 1
                    fa.write(json.dumps(ev) + "\n")
                    print(f"  RATE LIMIT: {ev.get('why') or ev.get('handle')} "
                          f"backoff {ev.get('sleep_s','-')}s"
                          + ("  ABORTING" if ev.get("abort") else ""),
                          file=sys.stderr)

                elif kind == "abort":
                    why = ev.get("why")
                    verdict = {"BUDGET_EXHAUSTED": EXIT_OK,
                               "SESSION_CHALLENGED": EXIT_CHALLENGED,
                               "SESSION_EXPIRED": EXIT_EXPIRED,
                               "RATE_LIMITED": EXIT_RATELIMIT,
                               "STORAGE_STATE_MISSING": EXIT_EXPIRED,
                               "PLAYWRIGHT_MISSING": EXIT_DRIFT}.get(why, EXIT_DRIFT)
                    print(f"ABORT: {why}", file=sys.stderr)
                    break

            if verdict != EXIT_OK:
                break
            time.sleep(random.uniform(4.0, 9.0))

    if not (a.only or a.no_rotate):
        hwm.cursor_set(vault, (start + done_idx) % len(roster))

    if verdict == EXIT_CHALLENGED:
        (vault / ".capture.disabled").write_text(
            f"challenged {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n")

    # A capture that returns nothing across many healthy accounts is a broken
    # selector, not a quiet day. Say so loudly instead of writing an empty file.
    if verdict == EXIT_OK and done_idx >= 20 and n_posts == 0:
        verdict = EXIT_DRIFT
        print("no posts across 20+ accounts — selector drift?", file=sys.stderr)

    summary = {
        "run_id": run_id, "accounts": done_idx, "failed": n_fail,
        "posts": n_posts, "skipped": n_skip, "shots": n_shots,
        "shots_missing": n_missing, "expanded": n_expanded,
        "rate_limits": n_rl, "budget_spent": governor.spent(),
        "window_hours": a.window_hours,
        "duration_s": round(time.time() - t_start, 1), "exit": verdict,
    }
    (vault / "state").mkdir(parents=True, exist_ok=True)
    name = f"last_run{sfx}.json" if a.shard else "last_run.json"
    (vault / "state" / name).write_text(json.dumps(summary))
    print(json.dumps(summary))
    return verdict


if __name__ == "__main__":
    raise SystemExit(main())
