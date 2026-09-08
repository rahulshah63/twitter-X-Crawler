#!/usr/bin/env python3
"""Post-processing: turn the note ledgers into a queryable SQLite database.

    ./bin/alpha notes index --rebuild
    ./bin/alpha notes doctor

The note tables live in `vault/index.db` beside `posts` so Datasette can serve
and SQL can join them. They are DERIVED and safe to drop — every row comes from
`vault/{posts,entities,quantities,relations}.jsonl`, which the note writer
appends to. The markdown notes are for humans; this is the surface a harness
agent filters and aggregates on, so it never has to parse frontmatter.

Filtering is `WHERE` on the flat views. Aggregation is `GROUP BY` on the long
tables — which is why entities, quantities and labels are stored one row per
value instead of packed into a list column.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

LEDGERS = ("posts", "entities", "quantities", "relations")

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
  id TEXT PRIMARY KEY,            -- x-<status_id>
  note_path TEXT, url TEXT,
  handle TEXT, display_name TEXT, verified INT,
  account_type TEXT, first_party INT,
  posted_at TEXT,                 -- sortable: 'YYYY-MM-DD HH:MM:SS'
  posted_raw TEXT, captured_at TEXT, run_id TEXT,
  replies INT, reposts INT, likes INT, bookmarks INT, views INT,
  engagement_rate REAL,
  confidence TEXT, actionability TEXT, stance TEXT, horizon TEXT,
  cluster TEXT, quoted_handle TEXT,
  summary TEXT, abstract TEXT,
  why_it_matters TEXT, verification TEXT, falsifiers TEXT, follow_ups TEXT,
  post_text TEXT, links_out TEXT,
  -- Label lists live HERE as JSON, not in a child table. They fan out at most
  -- ~11 per note and every question about them is still one line with
  -- json_each: `select je.value, count(*) from notes, json_each(signal_type) je
  -- group by 1`. A separate note_labels table bought nothing and cost a join.
  signal_type TEXT, evidence_basis TEXT, quality_flags TEXT, tags TEXT,
  links TEXT,                     -- [{kind, to}] — max 1 per note in practice
  schema TEXT
);


-- One row per (note, label). Every list-valued label lives here so that
-- "how many notes carry quality_flag=first-party-as-onchain" is a GROUP BY.

CREATE TABLE IF NOT EXISTS note_entities (
  note_id TEXT, observed_at TEXT, handle TEXT,
  type TEXT,                      -- tokens|protocols|chains|orgs|people|contracts
  key TEXT,                       -- canonical, lowercased/uppercased per bucket
  display TEXT, role TEXT, attrs TEXT,
  PRIMARY KEY (note_id, type, key)
);

CREATE TABLE IF NOT EXISTS note_quantities (
  note_id TEXT, observed_at TEXT, handle TEXT,
  kind TEXT, value REAL, unit TEXT, of_entity TEXT,
  stated INT, derived_from TEXT, as_of TEXT
);

CREATE TABLE IF NOT EXISTS note_relations (
  note_id TEXT, observed_at TEXT,
  subject TEXT, predicate TEXT, object TEXT, qualifier TEXT,
  confidence TEXT, source_url TEXT
);


CREATE INDEX IF NOT EXISTS idx_ent_key   ON note_entities(key);
CREATE INDEX IF NOT EXISTS idx_ent_type  ON note_entities(type, key);
CREATE INDEX IF NOT EXISTS idx_qty       ON note_quantities(kind, of_entity);
CREATE INDEX IF NOT EXISTS idx_rel_pred  ON note_relations(predicate);
CREATE INDEX IF NOT EXISTS idx_notes_pa  ON notes(posted_at);
"""

VIEWS = """
-- ── FILTERING ────────────────────────────────────────────────────────────
-- One flat row per note with the labels re-packed for eyeballing. Filter here.
CREATE VIEW IF NOT EXISTS v_notes AS
SELECT n.*,
  (SELECT group_concat(display,', ') FROM note_entities e
     WHERE e.note_id=n.id AND e.type='tokens')         AS tokens,
  (SELECT count(*) FROM note_quantities q WHERE q.note_id=n.id) AS n_quantities,
  (SELECT count(*) FROM note_relations r WHERE r.note_id=n.id)  AS n_relations
FROM notes n;





-- ── AGGREGATION ──────────────────────────────────────────────────────────
-- What the vault is about, and when it last cared.
CREATE VIEW IF NOT EXISTS v_entity_freq AS
SELECT type, key, max(display) AS display,
       count(DISTINCT note_id) AS notes,
       count(DISTINCT handle)  AS sources,
       sum(role IN ('subject','actor')) AS as_subject,
       min(observed_at) AS first_seen, max(observed_at) AS last_seen
FROM note_entities GROUP BY type, key ORDER BY notes DESC, sources DESC;

-- Two entities named by the same note. This is the cluster detector: a pair
-- seen by 2+ DIFFERENT handles is corroboration, one handle twice is an echo.
CREATE VIEW IF NOT EXISTS v_entity_cooccurrence AS
SELECT a.type AS a_type, a.display AS a, b.type AS b_type, b.display AS b,
       count(DISTINCT a.note_id) AS notes,
       count(DISTINCT a.handle)  AS distinct_sources,
       max(a.observed_at) AS last_seen
FROM note_entities a JOIN note_entities b
  ON a.note_id=b.note_id AND (a.type||a.key) < (b.type||b.key)
GROUP BY a.type,a.key,b.type,b.key
HAVING notes > 1 ORDER BY distinct_sources DESC, notes DESC;

-- Money by token. `stated=1` only: never sum a number the note derived.
CREATE VIEW IF NOT EXISTS v_flow_by_token AS
SELECT of_entity AS token, kind, unit,
       count(*) n, round(sum(value),2) total, round(max(value),2) largest,
       min(observed_at) first_seen, max(observed_at) last_seen
FROM note_quantities
WHERE stated=1 AND unit='USD' AND of_entity IS NOT NULL
GROUP BY of_entity, kind, unit ORDER BY total DESC;


-- Which accounts produce notes worth acting on, and which produce filler.
CREATE VIEW IF NOT EXISTS v_source_quality AS
SELECT handle, count(*) notes,
       sum(actionability IN ('verify','act')) actionable,
       sum(actionability='archive')           archived,
       sum(confidence='high')                 high_conf,
       round(1.0*sum(actionability IN ('verify','act'))/count(*),2) hit_rate,
       round(avg(engagement_rate),5)          avg_eng,
       max(posted_at) last_seen
FROM notes GROUP BY handle ORDER BY hit_rate DESC, notes DESC;

-- The pipeline's own error rate, countable at last.
CREATE VIEW IF NOT EXISTS v_quality_flags AS
SELECT je.value AS flag, count(*) notes,
       group_concat(DISTINCT substr(n.id,3,8)) AS example_ids
FROM notes n, json_each(n.quality_flags) je
GROUP BY je.value ORDER BY notes DESC;


-- ── ONE ROW PER POST — the whole record, linked ────────────────────────
-- Everything about a post in a single row: what was captured, what the note
-- concluded, and its entities, numbers and edges rolled up. This is the view
-- to open when you want to READ; the child tables are for asking questions
-- ACROSS notes, which a JSON column cannot answer without a scan.
CREATE VIEW IF NOT EXISTS v_full AS
SELECT
  p.status_id, p.handle, p.posted_at AS captured_posted_at, p.url, p.shot,
  p.evidence AS db_evidence, p.categories AS db_categories,
  n.id IS NOT NULL AS has_note,
  n.summary, n.abstract, n.actionability, n.confidence, n.stance, n.horizon,
  n.account_type, n.first_party, n.cluster,
  n.signal_type, n.evidence_basis, n.quality_flags, n.tags, n.links,
  n.why_it_matters, n.verification, n.falsifiers,
  (SELECT json_group_array(json_object('type', e.type, 'key', e.key,
                                       'display', e.display, 'role', e.role))
     FROM note_entities e WHERE e.note_id = n.id)          AS entities,
  (SELECT json_group_array(json_object('kind', q.kind, 'value', q.value,
                                       'unit', q.unit, 'of', q.of_entity,
                                       'stated', q.stated))
     FROM note_quantities q WHERE q.note_id = n.id)        AS quantities,
  (SELECT json_group_array(json_object('subject', r.subject,
                                       'predicate', r.predicate,
                                       'object', r.object,
                                       'confidence', r.confidence))
     FROM note_relations r WHERE r.note_id = n.id)         AS relations,
  n.note_path, p.text AS post_text
FROM posts p LEFT JOIN notes n ON n.id = 'x-' || p.status_id
ORDER BY p.posted_at DESC;

-- ── JOINED TO CAPTURE (only meaningful inside index.db) ──────────────────
-- Every captured post with its note, or NULL. This is the coverage view: it is
-- the only place that answers "what has the crawl captured that nobody has
-- looked at yet", because notes and posts are built by different stages.
CREATE VIEW IF NOT EXISTS v_post_notes AS
SELECT p.status_id, p.handle, p.posted_at, p.run_id,
       p.evidence AS db_evidence, p.categories AS db_categories,
       n.id IS NOT NULL          AS has_note,
       n.actionability, n.confidence, n.stance, n.horizon,
       n.summary, n.note_path, p.shot,
       substr(p.text, 1, 240)    AS excerpt, p.url
FROM posts p LEFT JOIN notes n ON n.id = 'x-' || p.status_id
ORDER BY p.posted_at DESC;

-- Captured but not yet noted. Drives the note pass and shows the backlog.
CREATE VIEW IF NOT EXISTS v_note_backlog AS
SELECT status_id, handle, posted_at, db_evidence, db_categories, excerpt, url, shot
FROM v_post_notes WHERE has_note = 0 ORDER BY posted_at DESC;

-- ── GRAPH ────────────────────────────────────────────────────────────────
CREATE VIEW IF NOT EXISTS v_note_edges AS
SELECT subject, predicate, object, qualifier, confidence,
       note_id AS source_id, source_url, observed_at
FROM note_relations ORDER BY observed_at DESC;


"""


def read_jsonl(path: Path, dedupe: bool = True) -> list[dict]:
    """Read a ledger, dropping byte-identical repeats.

    The ledgers are append-only, so re-writing a note appends its rows a second
    time. `posts.jsonl` survives that (keyed by id, last wins) but quantities and
    relations have no natural key — without this, re-writing one flow note
    doubles its notional in `v_flow_by_token`. Measured, not hypothetical.
    """
    if not path.exists():
        return []
    out, seen = [], set()
    for i, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if dedupe:
            if line in seen:
                continue
            seen.add(line)
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as e:
            print(f"  skipped {path.name}:{i} — {e}", file=sys.stderr)
    return out


def compact(vault: Path) -> int:
    """Rewrite each ledger with exact duplicates removed, newest kept."""
    total = 0
    for name in LEDGERS:
        p = vault / f"{name}.jsonl"
        if not p.exists():
            continue
        lines = [l for l in p.read_text().splitlines() if l.strip()]
        kept, seen = [], set()
        for l in reversed(lines):          # keep the LAST occurrence
            if l in seen:
                continue
            seen.add(l)
            kept.append(l)
        kept.reverse()
        dropped = len(lines) - len(kept)
        if dropped:
            p.write_text("\n".join(kept) + "\n")
        print(f"  {name}.jsonl: {len(lines)} -> {len(kept)} ({dropped} duplicate)")
        total += dropped
    return total


def sortable(ts) -> str | None:
    """The one normalisation. See lib/note_prep.norm_ts for why it matters."""
    return str(ts).replace("T", " ")[:19] if ts else None


def ingest(db: sqlite3.Connection, vault: Path) -> dict:
    """Create the note tables/views in an OPEN connection and load the ledgers.

    Callable against `index.db` so Datasette — which serves exactly one file and
    cannot join across databases — sees notes and posts together. `index_db.build`
    calls this at the end of every build, so the note tables survive a
    `--rebuild` (they are derived from the JSONL, same as everything else) and
    Datasette is never showing posts with the notes missing.
    """
    db.executescript(SCHEMA)
    db.executescript(VIEWS)

    posts = read_jsonl(vault / "posts.jsonl")
    # The ledger is append-only, so a re-written note appears twice. Last row
    # for an id wins — that is the current state of the note.
    latest = {}
    for p in posts:
        if p.get("id"):
            latest[p["id"]] = p

    for nid, p in latest.items():
        m = p.get("metrics") or {}
        db.execute(
            "INSERT OR REPLACE INTO notes VALUES (" + ",".join("?" * 38) + ")", (
                nid, p.get("note"), p.get("url"), p.get("handle"),
                p.get("display_name"), int(bool(p.get("verified"))),
                p.get("account_type"),
                None if p.get("first_party") is None else int(bool(p["first_party"])),
                sortable(p.get("posted_at")), p.get("posted_at"),
                sortable(p.get("captured_at")), p.get("run_id"),
                m.get("replies"), m.get("reposts"), m.get("likes"),
                m.get("bookmarks"), m.get("views"), p.get("engagement_rate"),
                p.get("confidence"), p.get("actionability"), p.get("stance"),
                p.get("horizon"), p.get("cluster"), p.get("quoted_handle"),
                p.get("summary"), p.get("abstract"),
                p.get("why_it_matters"),
                json.dumps(p.get("verification") or []),
                json.dumps(p.get("falsifiers") or []),
                json.dumps(p.get("follow_ups") or []),
                p.get("post_text"), json.dumps(p.get("links_out") or []),
                json.dumps(p.get("signal_type") or []),
                json.dumps(p.get("evidence_basis") or []),
                json.dumps(p.get("quality_flags") or []),
                json.dumps(p.get("tags") or []),
                json.dumps(p.get("links") or []),
                p.get("schema"),
            ))

    for e in read_jsonl(vault / "entities.jsonl"):
        db.execute("INSERT OR REPLACE INTO note_entities VALUES (?,?,?,?,?,?,?,?)", (
            e.get("source_id"), sortable(e.get("observed_at")), e.get("handle"),
            e.get("type"), e.get("key"), e.get("display"), e.get("role"),
            json.dumps(e.get("attrs") or {}),
        ))

    db.execute("DELETE FROM note_quantities")
    for q in read_jsonl(vault / "quantities.jsonl"):
        db.execute("INSERT INTO note_quantities VALUES (?,?,?,?,?,?,?,?,?,?)", (
            q.get("source_id"), sortable(q.get("observed_at")), q.get("handle"),
            q.get("kind"), q.get("value"), q.get("unit"), q.get("of"),
            int(bool(q.get("stated", True))), q.get("derived_from"), q.get("as_of"),
        ))

    db.execute("DELETE FROM note_relations")
    for r in read_jsonl(vault / "relations.jsonl"):
        db.execute("INSERT INTO note_relations VALUES (?,?,?,?,?,?,?,?)", (
            r.get("source_id"), sortable(r.get("observed_at")),
            r.get("subject"), r.get("predicate"), r.get("object"),
            json.dumps(r["qualifier"]) if r.get("qualifier") else None,
            r.get("confidence"), r.get("source_url"),
        ))

    db.commit()
    return {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("notes", "note_entities",
                      "note_quantities", "note_relations")}


def build(vault: Path, db_path: Path, rebuild: bool) -> dict:
    """Standalone build. `rebuild` only drops the NOTE tables — it must never
    unlink the file, because that file is usually index.db."""
    db = sqlite3.connect(db_path)
    if rebuild:
        for t in ("note_relations", "note_quantities",
                  "note_entities", "notes"):
            db.execute(f"DROP TABLE IF EXISTS {t}")
        db.commit()
    counts = ingest(db, vault)
    db.close()
    return counts


def doctor(vault: Path) -> int:
    """Drift check. The ledgers are only appended by the note writer, so a note
    that was hand-written or hand-edited will not be in them — and every view
    above would silently under-report."""
    md = {p.stem for p in (vault / "posts").glob("*/*.md")}
    led = {p["id"][2:] for p in read_jsonl(vault / "posts.jsonl") if p.get("id")}
    orphan_md = sorted(md - led)
    orphan_led = sorted(led - md)
    print(f"notes on disk: {len(md)}   ledger rows: {len(led)}")
    if orphan_md:
        print(f"\n{len(orphan_md)} note(s) NOT in posts.jsonl — hand-written, "
              f"invisible to every aggregate:")
        for s in orphan_md[:20]:
            print("  ", s)
        print("  fix: re-emit them through ./bin/alpha note")
    if orphan_led:
        print(f"\n{len(orphan_led)} ledger row(s) with no note file:")
        for s in orphan_led[:20]:
            print("  ", s)
    if not orphan_md and not orphan_led:
        print("in sync")
    return 1 if (orphan_md or orphan_led) else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="build",
                    choices=["build", "doctor", "sql", "compact"])
    ap.add_argument("--vault", default="./vault")
    ap.add_argument("--rebuild", action="store_true",
                    help="drop and reload the note tables (never the file)")
    ap.add_argument("--db", help="target database (default: <vault>/index.db)")
    ap.add_argument("-q", "--query", help="SQL to run against the note tables")
    args = ap.parse_args()

    vault = Path(args.vault).expanduser()
    # index.db, not a separate notes.db: one file is what Datasette can serve
    # and what SQL can join. `--db` still allows a standalone file.
    db_path = Path(args.db) if args.db else vault / "index.db"

    if args.cmd == "doctor":
        return doctor(vault)

    if args.cmd == "compact":
        compact(vault)
        return 0

    counts = build(vault, db_path, args.rebuild)
    print(f"built {db_path}")
    for k, v in counts.items():
        print(f"  {k:<16} {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
