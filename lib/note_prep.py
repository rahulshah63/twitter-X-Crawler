#!/usr/bin/env python3
"""Deterministic half of a note: everything a script can know without judgment.

Reads the rows of a Datasette/`posts` query as JSON on stdin (an array, or one
object per line) and emits one candidate payload per row on stdout. The model
then fills only the fields under `_needs_judgment` and pipes the result to
`./bin/alpha note --batch`.

    curl -sS -u "$AUTH" --get "$DS/index.json" ... | ./bin/alpha notes prep > cand.json

Nothing here is a guess. Cashtags, hex addresses, @handles and URLs are lifted
by regex; entity TYPE, role, labels, quantities, relations and prose are left
empty on purpose, because those are the parts a rule gets wrong.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

CASHTAG = re.compile(r"\$([A-Za-z][A-Za-z0-9]{1,14})\b")
ADDRESS = re.compile(r"\b(0x[a-fA-F0-9]{40})\b")
HANDLE = re.compile(r"@([A-Za-z0-9_]{1,15})\b")

# X renders a long link broken across lines: "https://\nhypurrscan.io/address/0x43\n4b…"
# Left as-is it is neither clickable nor greppable.
SPLIT_URL = re.compile(r"https?://\s*[^\s]+(?:\s*\n\s*[^\s]+)*", re.M)


def rejoin_urls(text: str) -> list[str]:
    out = []
    for m in SPLIT_URL.finditer(text or ""):
        u = re.sub(r"\s+", "", m.group(0)).rstrip("…").rstrip(".")
        if len(u) > 12:
            out.append(u)
    return out


def norm_ts(v):
    """`posted_at` is '…T13:27:20.000Z', `captured_at` is '…T13:52:19+00:00'.
    Comparing either against `datetime('now', …)` pits 'T' (0x54) against ' '
    (0x20), so every post from today sorts above the bound. Normalise once,
    here, and the trap cannot be re-entered downstream."""
    if not v:
        return None
    return str(v).replace("T", " ")[:19]


def as_int(v):
    """Metrics arrive as ints from sqlite and as strings from some JSON paths
    (a TEXT-typed column, or Datasette's shape options). engagement_rate does
    arithmetic on them, so coerce here rather than crashing in the writer."""
    if v is None or v == "":
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def jsonish(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except Exception:
            return [v] if v else []
    return v or []


def prep(row: dict, shots_prefix: str = "shots") -> dict:
    text = row.get("text") or ""
    shot = row.get("screenshot") or ""
    if shot.startswith("raw/"):           # stored as raw/…, served at shots/…
        shot = shots_prefix + shot[3:]

    links_out = rejoin_urls(text)
    tokens = sorted({"$" + t.upper() for t in CASHTAG.findall(text)})
    # X breaks long links across lines, so an address inside a explorer URL is
    # invisible to a regex over the raw text. Scan the rejoined links too —
    # that is where the subject address usually lives.
    addrs = sorted({a.lower() for a in ADDRESS.findall(text + " " + " ".join(links_out))})
    mentions = [m if m.startswith("@") else "@" + m
                for m in jsonish(row.get("mentions"))]
    in_text = {"@" + h for h in HANDLE.findall(text)}
    people = sorted(set(mentions) | in_text | {row.get("handle")} - {None})

    return {
        # ── mechanical: copied, never inferred ───────────────────────────
        "status_id": row.get("status_id"),
        "url": row.get("url"),
        "handle": row.get("handle"),
        "display_name": row.get("display_name"),
        "verified": bool(row.get("verified")),
        "posted_at": row.get("posted_at"),
        "captured_at": row.get("captured_at"),
        "run_id": row.get("run_id"),
        # No score, no rank. The capture ranker is a reading order that has never
        # read the post, and carrying it into a note invites treating it as a
        # verdict — a 425-view promo held the top rank of a 24h window, and a
        # first-party PR post reached 93.55 because a hex address read as
        # onchain evidence. A note states its own judgment or none.
        "metrics": {k: as_int(row.get(k)) for k in
                    ("replies", "reposts", "likes", "bookmarks", "views")},
        "text": text,
        "screenshot": shot or None,
        "quoted_handle": row.get("quoted_handle"),
        "mentions": mentions,
        "links_out": links_out,

        # ── candidates: regex only. Promote, retype or drop them. ────────
        "_candidates": {
            "tokens": tokens,
            "contracts": addrs,
            "people": people,
            "is_quote": bool(row.get("is_quote")),
            "has_media": bool(row.get("has_media")),
            "posted_at_sortable": norm_ts(row.get("posted_at")),
            # carried so the note can say the pipeline was wrong, not inherit it
            "db_categories": row.get("categories"),
            "db_evidence": row.get("evidence"),
            "db_usd_magnitude": row.get("usd_magnitude"),
        },

        # ── judgment: the model fills these. Empty is a failure, not a default.
        "_needs_judgment": [
            "signal_type", "confidence", "actionability", "stance", "horizon",
            "evidence_basis", "quality_flags", "account_type", "first_party",
            "entities", "quantities", "relations", "links", "cluster", "tags",
            "summary", "abstract", "why_it_matters", "verification",
            "unspoken_truth",
        ],
    }


SELECT = """
select status_id, url, handle, display_name, verified, posted_at, captured_at,
       run_id, replies, reposts, likes, views, evidence, categories,
       usd_magnitude, is_repost, is_quote, quoted_handle, has_media, screenshot,
       links, mentions, text
from posts
where substr(replace(posted_at,'T',' '),1,19) >= datetime('now', ?)
order by posted_at desc
"""


def noted_ids(vault: Path) -> set[str]:
    """status_ids that already have a note, from the writer's own ledger."""
    p = vault / "posts.jsonl"
    if not p.exists():
        return set()
    out = set()
    for line in p.read_text().splitlines():
        if line.strip():
            try:
                i = json.loads(line).get("id") or ""
                if i.startswith("x-"):
                    out.add(i[2:])
            except json.JSONDecodeError:
                continue
    return out


def from_index(db_path: Path, window: str, limit: int | None) -> list[dict]:
    """Read the capture index directly, so a note pass is not hand-fed.

    The window bound is normalised inside the query for the reason in norm_ts:
    comparing the raw `posted_at` against `datetime('now', …)` silently matches
    every post from today.
    """
    import sqlite3
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    sql = SELECT + (f" limit {int(limit)}" if limit else "")
    rows = [dict(r) for r in db.execute(sql, (f"-{window}",)).fetchall()]
    db.close()
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./vault")   # accepted, unused; keeps bin/alpha uniform
    ap.add_argument("--shots-prefix", default="shots")
    ap.add_argument("--db", nargs="?", const="AUTO",
                    help="read vault/index.db directly instead of stdin")
    ap.add_argument("--window", default="3 hours",
                    help="with --db: how far back, e.g. '90 minutes', '24 hours'")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--new-only", action="store_true",
                    help="skip posts that already have a note (reads "
                         "vault/posts.jsonl). Required for anything on a timer: "
                         "without it every run re-analyses the same posts and "
                         "pays for them again.")
    args = ap.parse_args()

    if args.db:
        db_path = (Path(args.vault) / "index.db" if args.db == "AUTO"
                   else Path(args.db))
        if not db_path.exists():
            sys.exit(f"{db_path} not found — run ./bin/alpha index build first")
        rows = from_index(db_path, args.window, None)
        if args.new_only:
            done = noted_ids(Path(args.vault))
            before = len(rows)
            rows = [r for r in rows if str(r.get("status_id")) not in done]
            print(f"--new-only: {before - len(rows)} of {before} already noted",
                  file=sys.stderr)
        if args.limit:
            rows = rows[:args.limit]
        json.dump([prep(r, args.shots_prefix) for r in rows], sys.stdout, indent=2)
        sys.stdout.write("\n")
        print(f"prepped {len(rows)} candidate(s) from {db_path} "
              f"(last {args.window})", file=sys.stderr)
        return 0

    raw = sys.stdin.read().strip()
    if not raw:
        sys.exit("no input — pipe posts-query JSON in, or pass --db")
    try:
        rows = json.loads(raw)
    except json.JSONDecodeError:
        rows = [json.loads(l) for l in raw.splitlines() if l.strip()]
    if isinstance(rows, dict):
        rows = rows.get("rows", [rows])

    json.dump([prep(r, args.shots_prefix) for r in rows], sys.stdout, indent=2)
    sys.stdout.write("\n")
    print(f"prepped {len(rows)} candidate(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
