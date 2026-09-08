#!/usr/bin/env python3
"""Coverage audit over the notes already written.

    ./bin/alpha notes audit

Answers one question: **is the note pass actually filling the shape we
designed?** Run it before a backfill. A prompt that never emits `relations`, or
never derives a number, is a gap you would otherwise pay to bake into every
post — and re-running a backfill costs the whole bill again.

Three kinds of finding, in the order they matter:

* **structural** — notes with no entities, no relations, no derived number.
  These mean a whole field of the schema is dead.
* **vocabulary** — values the model has never once used. Some are correctly
  rare (`depeg`, `exploited_via`); a whole GROUP going unused means the model
  cannot see when it applies.
* **fill rate** — optional fields nobody sets. Cheap to ignore, but a field at
  0% is either useless or unexplained in the prompt.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vocab  # noqa: E402


def q1(db, sql, *a):
    r = db.execute(sql, a).fetchone()
    return r[0] if r else 0


def used(db, table, col):
    return {r[0] for r in db.execute(f"select distinct {col} from {table}") if r[0]}


def used_j(db, block, key):
    """A scalar inside one of the four JSON note blocks."""
    return {r[0] for r in db.execute(
        f"select distinct json_extract({block}, '$.{key}') from posts") if r[0]}


def used_ja(db, block, key):
    """An array inside one of the four JSON note blocks."""
    return {r[0] for r in db.execute(
        f"select distinct je.value from posts, "
        f"json_each(json_extract({block}, '$.{key}')) je") if r[0]}


def used_json(db, col):
    return {r[0] for r in db.execute(
        f"select distinct je.value from posts, json_each(coalesce({col},'[]')) je")
        if r[0]}


def bar(n, total, width=24):
    if not total:
        return ""
    filled = round(width * n / total)
    return "█" * filled + "·" * (width - filled)


def check_metadata(db, meta_path: Path) -> list[str]:
    """Run every canned query and description target against the live schema.

    A canned query is the one thing in this project that fails in the UI and
    nowhere else — nothing imports it, no test touches it, and Datasette only
    reports the error to whoever clicked the link. `read_a_post` shipped
    selecting a column that had been renamed, and the first sign was a red box
    in the browser.
    """
    if not meta_path.exists():
        return [f"{meta_path} not found"]
    meta = json.loads(meta_path.read_text())
    idx = (meta.get("databases") or {}).get("index") or {}
    real = {r[0] for r in db.execute(
        "select name from sqlite_master where type in ('table','view')")}
    errs = []
    for name in (idx.get("tables") or {}):
        if name not in real:
            errs.append(f"metadata describes `{name}`, which does not exist")
    for name, q in (idx.get("queries") or {}).items():
        try:
            db.execute(q["sql"]).fetchone()
        except Exception as e:
            errs.append(f"canned query `{name}` FAILS: {e}")
    for col in ((meta.get("plugins") or {})
                .get("datasette-render-markdown") or {}).get("columns", []):
        # A markdown column that is really JSON gets claimed by the wrong
        # renderer and silences the other one.
        hits = [t for t in real if col in
                {r[1] for r in db.execute(f"pragma table_info({t})")}]
        for t in hits:
            try:
                v = db.execute(f"select {col} from {t} "
                               f"where {col} is not null limit 1").fetchone()
            except Exception:
                continue
            if v and str(v[0]).strip().startswith(("{", "[")):
                errs.append(f"markdown column `{col}` holds JSON in `{t}` — "
                            f"it will block datasette-pretty-json there")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./vault")
    ap.add_argument("--db")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--metadata", default="config/datasette-metadata.json")
    args = ap.parse_args()

    vault = Path(args.vault).expanduser()
    db_path = Path(args.db) if args.db else vault / "index.db"
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)

    n = q1(db, "select count(*) from posts where note_summary is not null")
    if not n:
        print("no notes yet — nothing to audit")
        return 0
    posts = q1(db, "select count(*) from posts")
    findings = []

    print(f"COVERAGE AUDIT — {n} notes of {posts} posts\n")

    # ── structural ────────────────────────────────────────────────────────
    print("STRUCTURAL — a zero here means a dead field")
    checks = [
        ("has >=1 entity",   "select count(*) from posts p where p.note_summary is not null"
                             " and exists (select 1 from note_entities e"
                             "             where e.status_id=p.status_id)"),
        ("has >=1 relation", "select count(*) from posts p where p.note_summary is not null"
                             " and exists (select 1 from note_relations r"
                             "             where r.status_id=p.status_id)"),
        ("has >=1 quantity", "select count(*) from posts p where p.note_summary is not null"
                             " and exists (select 1 from note_quantities q"
                             "             where q.status_id=p.status_id)"),
        ("DERIVED a number", "select count(*) from posts p where p.note_summary is not null"
                             " and exists (select 1 from note_quantities q"
                             "             where q.status_id=p.status_id and q.stated=0)"),
        ("has verification", "select count(*) from posts where json_array_length(json_extract(note_narrative,'$.verification')) > 0"),
        ("has unspoken_truth","select count(*) from posts where json_array_length(json_extract(note_narrative,'$.unspoken_truth')) > 0"),
        ("has quality_flags","select count(*) from posts where json_array_length(json_extract(note_labels,'$.quality_flags')) > 0"),
        ("has abstract",     "select count(*) from posts where length(coalesce(json_extract(note_summary,'$.abstract'),'')) >= 120"),
    ]
    for label, sql in checks:
        c = q1(db, sql)
        pct = 100 * c / n
        print(f"  {label:<20} {c:>3}/{n}  {pct:>5.0f}%  {bar(c, n)}")
        if pct == 0:
            findings.append(f"NO note has {label} — that field is dead")
        elif pct < 40 and "DERIVED" in label:
            findings.append(f"only {pct:.0f}% derive a number; the rule is in the "
                            f"prompt but is not landing")

    # ── vocabulary ────────────────────────────────────────────────────────
    print("\nVOCABULARY — used / available")
    axes = [
        ("signal_type",  used_ja(db, "note_labels", "signal_type"),  vocab.SIGNAL_TYPE),
        ("quality_flags", used_ja(db, "note_labels", "quality_flags"), vocab.QUALITY_FLAG),
        ("evidence_basis", used_ja(db, "note_labels", "evidence_basis"), vocab.EVIDENCE_BASIS),
        ("actionability", used_j(db, "note_labels", "actionability"), vocab.ACTIONABILITY),
        ("confidence",   used_j(db, "note_labels", "confidence"),   vocab.CONFIDENCE),
        ("stance",       used_j(db, "note_labels", "stance"),       vocab.STANCE),
        ("horizon",      used_j(db, "note_labels", "horizon"),      vocab.HORIZON),
        ("account_type", used_j(db, "note_labels", "account_type"), vocab.ACCOUNT_TYPE),
        ("entity type",  used(db, "note_entities", "type"), set(vocab.ENTITY_BUCKETS)),
        ("entity role",  used(db, "note_entities", "role"), vocab.ENTITY_ROLE),
        ("predicate",    used(db, "note_relations", "predicate"), set(vocab.PREDICATES)),
        ("quantity kind", used(db, "note_quantities", "kind"), vocab.QUANTITY_KIND),
    ]
    for name, u, avail in axes:
        u = {x for x in u if x}
        print(f"  {name:<15} {len(u):>3}/{len(avail):<3} {bar(len(u), len(avail))}")
        if not u:
            findings.append(f"`{name}` is NEVER set — the model is not filling it")
        elif len(u) == 1 and len(avail) > 3:
            findings.append(f"`{name}` only ever takes {u.pop()!r} — "
                            f"suspiciously monotone")

    # ── what the model never reaches for ──────────────────────────────────
    print("\nNEVER USED — rare is fine, a whole group is a prompt gap")
    for name, u, avail in axes:
        unused = sorted(set(avail) - {x for x in u if x})
        if unused and len(unused) < len(avail):
            head = ", ".join(unused[:10])
            more = f" (+{len(unused)-10})" if len(unused) > 10 else ""
            print(f"  {name:<15} {head}{more}")

    # ── skipped posts ─────────────────────────────────────────────────────
    sk = vault / "notes_skipped.jsonl"
    if sk.exists():
        rows = [json.loads(l) for l in sk.read_text().splitlines() if l.strip()]
        if rows:
            print(f"\nSKIPPED — {len(rows)} post(s) never produced a valid note")
            seen = {}
            for r in rows:
                k = (r.get("errors") or ["?"])[0].split("\n")[0][:70]
                seen[k] = seen.get(k, 0) + 1
            for k, c in sorted(seen.items(), key=lambda x: -x[1])[:5]:
                print(f"  {c:>3}x {k}")
            findings.append(f"{len(rows)} post(s) in notes_skipped.jsonl")

    meta_errs = check_metadata(db, Path(args.metadata))
    print("\nUI — canned queries and renderer config")
    if meta_errs:
        for e in meta_errs:
            print(f"  ✗ {e}")
        findings += meta_errs
    else:
        print("  every canned query runs; every described table exists")

    print("\n" + ("FINDINGS" if findings else "NO FINDINGS — shape is being filled"))
    for f in findings:
        print(f"  · {f}")
    if args.json:
        print(json.dumps({"notes": n, "findings": findings}))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
