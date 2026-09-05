#!/usr/bin/env python3
"""Write one analyzed post to the vault, and keep index.md / relations.jsonl in sync.

Claude produces the analysis (the judgment part); this script only handles the
mechanical write so that every note comes out with identical structure. Feed it
a JSON object on stdin that merges the captured candidate with the analysis
fields from references/output-schema.md.

    cat analyzed.json | python render_note.py --vault ./alpha-vault
"""

from __future__ import annotations

import argparse
import fcntl
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REQUIRED = ["status_id", "url", "handle", "text", "signal_type",
            "summary", "why_it_matters", "confidence", "actionability"]

VALID_CONFIDENCE = {"low", "medium", "high"}
VALID_ACTIONABILITY = {"archive", "watch", "verify", "act"}


def yaml_scalar(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if any(c in s for c in ':#\n"') or s.strip() != s or s == "":
        return json.dumps(s)
    return s


def as_bullets(v) -> list[str]:
    """Coerce a body field to a list of bullet lines.

    A bare string is the common case from a hand-written or model-written note,
    and `for x in "abc"` yields characters — which rendered every `verification`
    and `falsifiers` field one character per bullet in the notes written on
    2026-09-04. Accept both shapes rather than trusting the caller.
    """
    if v is None:
        return []
    if isinstance(v, str):
        v = v.strip()
        return [v] if v else []
    return [str(x) for x in v if str(x).strip()]


def yaml_list(items) -> str:
    return "[" + ", ".join(yaml_scalar(i) for i in (items or [])) + "]"


def build_frontmatter(d: dict) -> str:
    m = d.get("metrics") or {}
    ent = d.get("entities") or {}
    lines = [
        "---",
        f"id: x-{d['status_id']}",
        f"url: {d['url']}",
        f"captured_at: {d.get('captured_at') or datetime.now(timezone.utc).isoformat()}",
        f"posted_at: {yaml_scalar(d.get('posted_at'))}",
        "author:",
        f"  handle: {yaml_scalar(d['handle'])}",
        f"  display_name: {yaml_scalar(d.get('display_name'))}",
        f"  verified: {yaml_scalar(bool(d.get('verified')))}",
        "metrics:",
        f"  replies: {yaml_scalar(m.get('replies'))}",
        f"  reposts: {yaml_scalar(m.get('reposts'))}",
        f"  likes: {yaml_scalar(m.get('likes'))}",
        f"  bookmarks: {yaml_scalar(m.get('bookmarks'))}",
        f"  views: {yaml_scalar(m.get('views'))}",
        f"alpha_score: {yaml_scalar(d.get('score'))}",
        f"signal_type: {yaml_list(d.get('signal_type'))}",
        f"confidence: {yaml_scalar(d['confidence'])}",
        f"actionability: {yaml_scalar(d['actionability'])}",
        "entities:",
    ]
    for key in ("tokens", "protocols", "chains", "orgs", "people", "contracts"):
        lines.append(f"  {key}: {yaml_list(ent.get(key))}")
    lines.append("relations:")
    for r in d.get("relations") or []:
        lines.append(
            f"  - {{subject: {yaml_scalar(r['subject'])}, "
            f"predicate: {yaml_scalar(r['predicate'])}, "
            f"object: {yaml_scalar(r['object'])}}}"
        )
    lines.append(f"screenshot: {yaml_scalar(d.get('screenshot_rel') or d.get('screenshot'))}")
    lines.append(f"tags: {yaml_list(d.get('tags'))}")
    lines.append("---")
    return "\n".join(lines)


def build_body(d: dict) -> str:
    parts = [f"\n# {d['summary']}\n"]
    if d.get("screenshot_rel"):
        parts.append(f"![capture]({d['screenshot_rel']})\n")
    parts.append("## Post\n")
    parts.append("> " + (d["text"] or "").replace("\n", "\n> ") + "\n")
    parts.append(f"— [{d['handle']}]({d['url']})\n")

    if d.get("links"):
        parts.append("## Referenced sources\n")
        parts.extend(f"- {u}" for u in as_bullets(d["links"]))
        parts.append("")

    parts.append("## Why it matters\n")
    parts.append(d["why_it_matters"] + "\n")

    if d.get("verification"):
        parts.append("## How to verify\n")
        parts.extend(f"- {v}" for v in as_bullets(d["verification"]))
        parts.append("")

    if d.get("falsifiers"):
        parts.append("## What would falsify this\n")
        parts.extend(f"- {f}" for f in as_bullets(d["falsifiers"]))
        parts.append("")

    if d.get("follow_ups"):
        parts.append("## Follow-ups\n")
        parts.extend(f"- [ ] {f}" for f in as_bullets(d["follow_ups"]))
        parts.append("")

    return "\n".join(parts)


def update_index(vault: Path, d: dict, rel_path: Path) -> None:
    """Insert a row at the top of index.md.

    Read-modify-write, so it is serialised on a lock file: two notes written
    concurrently would otherwise each read the same index and one would silently
    drop the other's row. The capture stage never calls this, but the Phase-2
    note writer can run in parallel with a hand-written note.
    """
    index = vault / "index.md"
    header = ("# Alpha vault\n\n"
              "| Posted | Author | Signal | Score | Conf | Note |\n"
              "|---|---|---|---|---|---|\n")
    row = (f"| {(d.get('posted_at') or '')[:16]} "
           f"| {d['handle']} "
           f"| {', '.join(d.get('signal_type') or [])} "
           f"| {d.get('score', '')} "
           f"| {d['confidence']} "
           f"| [{d['summary'][:60]}]({rel_path.as_posix()}) |")

    if not index.exists():
        index.write_text(header + row + "\n")
        return

    lines = index.read_text().splitlines()
    try:
        insert_at = next(i for i, l in enumerate(lines) if l.startswith("|---")) + 1
    except StopIteration:
        index.write_text(header + row + "\n")
        return
    lines.insert(insert_at, row)          # newest first
    index.write_text("\n".join(lines) + "\n")


def append_ledger(vault: Path, d: dict, rel_path: Path) -> None:
    """One JSON line per kept note. The wiki layer builds from this rather than
    re-parsing frontmatter out of every markdown file."""
    ent = d.get("entities") or {}
    with (vault / "posts.jsonl").open("a") as fh:
        fh.write(json.dumps({
            "id": f"x-{d['status_id']}",
            "note": rel_path.as_posix(),
            "url": d["url"],
            "handle": d["handle"],
            "display_name": d.get("display_name"),
            "verified": bool(d.get("verified")),
            "posted_at": d.get("posted_at"),
            "score": d.get("score"),
            "signal_type": d.get("signal_type") or [],
            "confidence": d["confidence"],
            "actionability": d["actionability"],
            "entities": {k: ent.get(k) or [] for k in
                         ("tokens", "protocols", "chains", "orgs", "people", "contracts")},
            "mentions": d.get("mentions") or [],
            "quoted_handle": d.get("quoted_handle"),
            "summary": d["summary"],
        }) + "\n")


# Closed on purpose — see references/output-schema.md. Extending this set is a
# deliberate edit to that table AND to this tuple, never an inline invention:
# a typo'd predicate is worse than a missing edge, because it silently creates a
# second vocabulary nobody queries.
PREDICATES = (
    "deploys_on", "issues_token", "acquired", "invested_in", "integrates_with",
    "exploited", "exploited_via", "governs", "listed_on", "competes_with",
    "employs", "founded", "depends_on", "unlocks_on", "offers_yield",
    "verified_against", "mentions",
)


def append_relations(vault: Path, d: dict) -> int:
    rels = d.get("relations") or []
    if not rels:
        return 0
    bad = sorted({r["predicate"] for r in rels if r["predicate"] not in PREDICATES})
    if bad:
        sys.exit(f"unknown predicate(s): {', '.join(bad)}\n"
                 f"valid: {', '.join(PREDICATES)}\n"
                 f"To add one, edit references/output-schema.md and PREDICATES here.")
    path = vault / "relations.jsonl"
    with path.open("a") as fh:
        for r in rels:
            # Per-edge confidence wins. A medium-confidence note can still carry a
            # high-confidence structural fact ("Full Sail deploys on Sui") and a
            # low-confidence one, and flattening them to the note's level makes the
            # graph over-confident exactly where it should hedge.
            fh.write(json.dumps({
                "subject": r["subject"],
                "predicate": r["predicate"],
                "object": r["object"],
                "source_id": f"x-{d['status_id']}",
                "source_url": d["url"],
                "confidence": r.get("confidence") or d["confidence"],
                "observed_at": d.get("posted_at"),
            }) + "\n")
    return len(rels)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./alpha-vault")
    ap.add_argument("--reject", action="store_true",
                    help="log to rejected.jsonl instead of writing a note; "
                         "requires a 'reject_reason' field")
    args = ap.parse_args()

    d = json.load(sys.stdin)
    vault = Path(args.vault).expanduser()
    vault.mkdir(parents=True, exist_ok=True)

    if args.reject:
        if not d.get("reject_reason"):
            sys.exit("reject requires a 'reject_reason' — the reject log is what "
                     "makes the score tunable, so an empty reason is worthless")
        with (vault / "rejected.jsonl").open("a") as fh:
            fh.write(json.dumps({
                "status_id": d.get("status_id"),
                "url": d.get("url"),
                "handle": d.get("handle"),
                "score": d.get("score"),
                "text": (d.get("text") or "")[:280],
                "reject_reason": d["reject_reason"],
            }) + "\n")
        print(f"rejected {d.get('status_id')}: {d['reject_reason']}")
        return 0

    missing = [k for k in REQUIRED if not d.get(k)]
    if missing:
        sys.exit(f"missing required fields: {', '.join(missing)}")
    if d["confidence"] not in VALID_CONFIDENCE:
        sys.exit(f"confidence must be one of {sorted(VALID_CONFIDENCE)}")
    if d["actionability"] not in VALID_ACTIONABILITY:
        sys.exit(f"actionability must be one of {sorted(VALID_ACTIONABILITY)}")

    # Validate the whole payload BEFORE any write. A note that fails on its last
    # step still leaves a .md file and a ledger row behind, and the vault is
    # append-only by design — so a partial write is a manual cleanup, not a retry.
    bad_preds = sorted({r["predicate"] for r in (d.get("relations") or [])
                        if r.get("predicate") not in PREDICATES})
    if bad_preds:
        sys.exit(f"unknown predicate(s): {', '.join(bad_preds)}\n"
                 f"valid: {', '.join(PREDICATES)}\n"
                 f"To add one, edit references/output-schema.md and PREDICATES here.")

    day = (d.get("posted_at") or datetime.now(timezone.utc).isoformat())[:10]
    day_dir = vault / "posts" / day
    day_dir.mkdir(parents=True, exist_ok=True)

    # move the screenshot next to its note so the vault stays portable
    if d.get("screenshot"):
        src = Path(d["screenshot"])
        if not src.is_absolute():
            src = vault / src
        if src.exists():
            dest = day_dir / f"{d['status_id']}.png"
            shutil.copy2(src, dest)
            d["screenshot_rel"] = dest.name

    note_path = day_dir / f"{d['status_id']}.md"
    note_path.write_text(build_frontmatter(d) + build_body(d))

    append_ledger(vault, d, note_path.relative_to(vault))
    n_rel = append_relations(vault, d)
    lock = vault / ".index.lock"
    lock.touch(exist_ok=True)
    with lock.open("r+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            update_index(vault, d, note_path.relative_to(vault))
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)

    print(f"wrote {note_path}  ({n_rel} relations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
