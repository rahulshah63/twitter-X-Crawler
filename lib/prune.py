#!/usr/bin/env python3
"""Retention. Screenshots are the only thing here that grows without bound.

`run_capture.sh` has called `alpha prune` since it was written, but the command
did not exist — so nothing was ever deleted and the log line went to stderr
unnoticed. At ~110KB per screenshot and 20 accounts hourly, that is real disk.

What is kept, and why:

  * **Screenshots referenced by a kept note, an open opportunity, or a story** —
    forever. They are the evidence behind a judgement.
  * **Everything still sitting in the queue** — it has not been reviewed yet.
  * **Everything else** — deleted after `--keep-days`.
  * **The JSONL** (candidates/accounts/skipped) — gzipped after 3 days and kept
    indefinitely. It is ~1KB a post, it is the corpus that makes re-scoring and
    weight tuning possible, and deleting it would make every past run
    unreproducible to save almost nothing.

    python prune.py --keep-days 14
    python prune.py --dry-run
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sqlite3
import time
from pathlib import Path


def referenced(vault: Path) -> set[str]:
    """status_ids whose screenshot must survive regardless of age."""
    ids: set[str] = set()
    for name in ("posts.jsonl", "queue.jsonl"):
        p = vault / name
        if p.exists():
            for line in p.read_text().splitlines():
                if line.strip():
                    try:
                        r = json.loads(line)
                        ids.add(str(r.get("status_id") or
                                    (r.get("id") or "").replace("x-", "")))
                    except json.JSONDecodeError:
                        continue
    for p in vault.glob("queue.*.jsonl"):
        for line in p.read_text().splitlines():
            if line.strip():
                try:
                    ids.add(str(json.loads(line)["status_id"]))
                except (json.JSONDecodeError, KeyError):
                    continue
    db = vault / "index.db"
    if db.exists():
        con = sqlite3.connect(db)
        try:
            for q in ("SELECT status_id FROM review WHERE decision='keep'",
                      "SELECT source_ids FROM opportunities",
                      "SELECT source_ids FROM stories"):
                for (v,) in con.execute(q):
                    if not v:
                        continue
                    if v.startswith("["):
                        ids.update(str(x) for x in json.loads(v))
                    else:
                        ids.add(str(v))
        except sqlite3.Error:
            pass
        con.close()
    return {i for i in ids if i}


def prune(vault: Path, keep_days: int, gzip_after: int, dry: bool) -> dict:
    now = time.time()
    keep_ids = referenced(vault)
    freed = kept = removed = zipped = 0

    for shot in vault.glob("raw/*/screenshots/*/*.png"):
        sid = shot.stem
        age_d = (now - shot.stat().st_mtime) / 86400
        if sid in keep_ids:
            kept += 1
            continue
        if age_d > keep_days:
            freed += shot.stat().st_size
            removed += 1
            if not dry:
                shot.unlink()

    for jl in vault.glob("raw/*/*.jsonl"):
        if (now - jl.stat().st_mtime) / 86400 > gzip_after:
            zipped += 1
            if not dry:
                with jl.open("rb") as fi, gzip.open(str(jl) + ".gz", "wb") as fo:
                    shutil.copyfileobj(fi, fo)
                jl.unlink()

    if not dry:
        for d in vault.glob("raw/*"):
            if d.is_dir() and not any(d.rglob("*")):
                shutil.rmtree(d, ignore_errors=True)

    return {"kept_referenced": kept, "removed": removed,
            "freed_mb": round(freed / 1048576, 1), "gzipped": zipped,
            "dry_run": dry}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default=str(Path(__file__).resolve().parent.parent / "vault"))
    ap.add_argument("--keep-days", type=int, default=14)
    ap.add_argument("--gzip-after", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    print(json.dumps(prune(Path(a.vault).expanduser(), a.keep_days,
                           a.gzip_after, a.dry_run)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
