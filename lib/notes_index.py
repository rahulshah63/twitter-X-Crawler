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


-- One row per (note, label). Every list-valued label lives here so that
-- "how many notes carry quality_flag=first-party-as-onchain" is a GROUP BY.

CREATE TABLE IF NOT EXISTS note_entities (
  status_id TEXT, observed_at TEXT, handle TEXT,
  type TEXT,                      -- tokens|protocols|chains|orgs|people|contracts
  key TEXT,                       -- canonical, lowercased/uppercased per bucket
  display TEXT, role TEXT, attrs TEXT,
  PRIMARY KEY (status_id, type, key)
);

CREATE TABLE IF NOT EXISTS note_quantities (
  status_id TEXT, observed_at TEXT, handle TEXT,
  kind TEXT, value REAL, unit TEXT, of_entity TEXT,
  stated INT, derived_from TEXT, as_of TEXT
);

CREATE TABLE IF NOT EXISTS note_relations (
  status_id TEXT, observed_at TEXT,
  subject TEXT, predicate TEXT, object TEXT, qualifier TEXT,
  confidence TEXT, source_url TEXT
);


CREATE INDEX IF NOT EXISTS idx_ent_key   ON note_entities(key);
CREATE INDEX IF NOT EXISTS idx_ent_sid  ON note_entities(status_id);
CREATE INDEX IF NOT EXISTS idx_ent_type  ON note_entities(type, key);
CREATE INDEX IF NOT EXISTS idx_qty       ON note_quantities(kind, of_entity);
CREATE INDEX IF NOT EXISTS idx_rel_pred  ON note_relations(predicate);
"""

VIEWS = """
-- ── READING ──────────────────────────────────────────────────────────────
-- `posts` already IS the whole record — capture and note on one row. These
-- views only add the roll-ups a column cannot hold.

-- ═══ ① READ ONE POST — six concerns, each its own nested column ═══════════
-- `posts` is flat by necessity (52 columns, two stages). This view groups it
-- the way it is actually thought about, so a reader opens ONE row and sees
-- summary / labels / entities / relations / quantities / narrative as
-- separate nested objects rather than a wall of columns.
CREATE VIEW IF NOT EXISTS v_post AS
SELECT
  -- identity
  p.status_id, p.handle, p.posted_sortable AS posted_at, p.url, p.shot,

  -- ① CONCISE SUMMARY — the claim, then the note compressed.
  -- Named `overview`, NOT `summary`: datasette-render-markdown matches by
  -- column NAME across the whole database, so a JSON column called `summary`
  -- was being claimed by the markdown renderer (because posts.summary is real
  -- prose) and pretty-json never got to format it. Distinct names let each
  -- renderer take the columns it should.
  json_object('claim', p.summary, 'abstract', p.abstract) AS overview,

  -- ② LABELING — every closed-vocabulary axis, in one place
  json_object(
    'signal_type',    json(coalesce(p.signal_type, '[]')),
    'confidence',     p.confidence,
    'actionability',  p.actionability,
    'stance',         p.stance,
    'horizon',        p.horizon,
    'account_type',   p.account_type,
    'first_party',    p.first_party,
    'evidence_basis', json(coalesce(p.evidence_basis, '[]')),
    'quality_flags',  json(coalesce(p.quality_flags, '[]')),
    'tags',           json(coalesce(p.tags, '[]')),
    'cluster',        p.cluster
  ) AS labels,

  -- ③ ENTITIES — nested BY TYPE, so tokens/protocols/people read apart
  -- json(m), not m: json_group_object embeds an already-JSON string as a
  -- quoted STRING, so the arrays came out escaped instead of nested.
  (SELECT json_group_object(t, json(m)) FROM (
      SELECT e.type AS t,
             json_group_array(json_object('key', e.key, 'display', e.display,
                                          'role', e.role)) AS m
      FROM note_entities e WHERE e.status_id = p.status_id
      GROUP BY e.type)) AS entities,

  -- ④ RELATIONS — typed edges with per-edge confidence
  (SELECT json_group_array(json_object(
            'subject', r.subject, 'predicate', r.predicate,
            'object', r.object, 'confidence', r.confidence))
     FROM note_relations r WHERE r.status_id = p.status_id) AS relations,

  -- ⑤ QUANTITIES — stated vs derived, never mixed when summing
  (SELECT json_group_array(json_object(
            'kind', q.kind, 'value', q.value, 'unit', q.unit,
            'of', q.of_entity, 'stated', q.stated,
            'derived_from', q.derived_from))
     FROM note_quantities q WHERE q.status_id = p.status_id) AS quantities,

  -- ⑥ NARRATIVE — the prose, in reading order
  json_object(
    'why_it_matters', p.why_it_matters,
    'how_to_verify',  json(coalesce(p.verification, '[]')),
    'unspoken_truth', json(coalesce(p.unspoken_truth, '[]'))
  ) AS narrative,

  -- what the CAPTURE stage thought, kept beside it because it is often wrong
  json_object('evidence', p.evidence, 'categories', p.categories,
              'usd_magnitude', p.usd_magnitude) AS classifier,
  p.note_path, p.text AS post_text
FROM posts p WHERE p.summary IS NOT NULL
ORDER BY p.posted_sortable DESC;

-- Same six concerns, but every post including the un-analysed ones.
CREATE VIEW IF NOT EXISTS v_full AS
SELECT p.*,
  -- json(m), not m: json_group_object embeds an already-JSON string as a
  -- quoted STRING, so the arrays came out escaped instead of nested.
  (SELECT json_group_object(t, json(m)) FROM (
      SELECT e.type AS t,
             json_group_array(json_object('key', e.key, 'display', e.display,
                                          'role', e.role)) AS m
      FROM note_entities e WHERE e.status_id = p.status_id
      GROUP BY e.type)) AS entities,
  (SELECT json_group_array(json_object('kind', q.kind, 'value', q.value,
                                       'unit', q.unit, 'of', q.of_entity,
                                       'stated', q.stated))
     FROM note_quantities q WHERE q.status_id = p.status_id)    AS quantities,
  (SELECT json_group_array(json_object('subject', r.subject,
                                       'predicate', r.predicate,
                                       'object', r.object,
                                       'confidence', r.confidence))
     FROM note_relations r WHERE r.status_id = p.status_id)     AS relations
FROM posts p ORDER BY p.posted_sortable DESC;

-- ═══ ② FILTERING ══════════════════════════════════════════════════════════
-- The analysed posts, trimmed to what a reader scans.
CREATE VIEW IF NOT EXISTS v_notes AS
SELECT status_id, posted_sortable AS posted_at, handle, account_type,
       actionability, confidence, stance, horizon, signal_type, quality_flags,
       summary, abstract, cluster, note_path, shot, url,
       (SELECT group_concat(display, ', ') FROM note_entities e
          WHERE e.status_id = posts.status_id AND e.type='tokens')  AS tokens,
       (SELECT count(*) FROM note_quantities q
          WHERE q.status_id = posts.status_id)                      AS n_quantities,
       (SELECT count(*) FROM note_relations r
          WHERE r.status_id = posts.status_id)                      AS n_relations
FROM posts WHERE summary IS NOT NULL ORDER BY posted_sortable DESC;

-- Captured but not yet analysed. This is what the note pass drains.
CREATE VIEW IF NOT EXISTS v_note_backlog AS
SELECT status_id, handle, posted_sortable AS posted_at, evidence, categories,
       substr(text, 1, 240) AS excerpt, url, shot
FROM posts WHERE summary IS NULL ORDER BY posted_sortable DESC;

-- ═══ ③ AGGREGATION — questions ACROSS posts ══════════════════════════════
CREATE VIEW IF NOT EXISTS v_entity_freq AS
SELECT type, key, max(display) AS display,
       count(DISTINCT status_id) AS notes,
       count(DISTINCT handle)    AS sources,
       sum(role IN ('subject','actor')) AS as_subject,
       min(observed_at) AS first_seen, max(observed_at) AS last_seen
FROM note_entities GROUP BY type, key ORDER BY notes DESC, sources DESC;

-- Two entities named by the same post. `distinct_sources` is the only column
-- separating a cluster from one account quoting itself.
CREATE VIEW IF NOT EXISTS v_entity_cooccurrence AS
SELECT a.type AS a_type, a.display AS a, b.type AS b_type, b.display AS b,
       count(DISTINCT a.status_id) AS notes,
       count(DISTINCT a.handle)    AS distinct_sources,
       max(a.observed_at) AS last_seen
FROM note_entities a JOIN note_entities b
  ON a.status_id=b.status_id AND (a.type||a.key) < (b.type||b.key)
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

-- Which accounts produce posts worth acting on, and which produce filler.
CREATE VIEW IF NOT EXISTS v_source_quality AS
SELECT handle, count(*) notes,
       sum(actionability IN ('verify','act')) actionable,
       sum(actionability='archive')           archived,
       sum(confidence='high')                 high_conf,
       round(1.0*sum(actionability IN ('verify','act'))/count(*),2) hit_rate,
       round(avg(engagement_rate),5)          avg_eng,
       max(posted_sortable) last_seen
FROM posts WHERE summary IS NOT NULL
GROUP BY handle ORDER BY hit_rate DESC, notes DESC;

-- The pipeline's own error rate, countable.
CREATE VIEW IF NOT EXISTS v_quality_flags AS
SELECT je.value AS flag, count(*) notes,
       group_concat(DISTINCT substr(p.status_id,-8)) AS example_ids
FROM posts p, json_each(p.quality_flags) je
GROUP BY je.value ORDER BY notes DESC;

-- ═══ ④ GRAPH ═════════════════════════════════════════════════════════════
CREATE VIEW IF NOT EXISTS v_note_edges AS
SELECT subject, predicate, object, qualifier, confidence,
       status_id AS source_id, source_url, observed_at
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


def _sid(source_id) -> str | None:
    """Ledger rows carry `x-<status_id>`; the tables now key on the bare id."""
    if not source_id:
        return None
    s = str(source_id)
    return s[2:] if s.startswith("x-") else s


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

    ledger = read_jsonl(vault / "posts.jsonl")
    # Append-only: a re-written note appears twice. Last row for an id wins.
    latest = {}
    for r in ledger:
        if r.get("id"):
            latest[r["id"]] = r

    NOTE_COLS = (
        "note_path", "noted_at", "schema", "posted_sortable", "account_type",
        "first_party", "engagement_rate", "confidence", "actionability",
        "stance", "horizon", "cluster", "signal_type", "evidence_basis",
        "quality_flags", "tags", "note_links", "summary", "abstract",
        "why_it_matters", "verification", "unspoken_truth", "follow_ups",
    )
    orphans = []
    for nid, p in latest.items():
        sid = nid[2:] if nid.startswith("x-") else nid
        m = p.get("metrics") or {}
        vals = {
            "note_path": p.get("note"), "noted_at": p.get("captured_at"),
            "schema": p.get("schema"),
            "posted_sortable": sortable(p.get("posted_at")),
            "account_type": p.get("account_type"),
            "first_party": (None if p.get("first_party") is None
                            else int(bool(p["first_party"]))),
            "engagement_rate": p.get("engagement_rate"),
            "confidence": p.get("confidence"),
            "actionability": p.get("actionability"),
            "stance": p.get("stance"), "horizon": p.get("horizon"),
            "cluster": p.get("cluster"),
            "signal_type": json.dumps(p.get("signal_type") or []),
            "evidence_basis": json.dumps(p.get("evidence_basis") or []),
            "quality_flags": json.dumps(p.get("quality_flags") or []),
            "tags": json.dumps(p.get("tags") or []),
            "note_links": json.dumps(p.get("links") or []),
            "summary": p.get("summary"), "abstract": p.get("abstract"),
            "why_it_matters": p.get("why_it_matters"),
            "verification": json.dumps(p.get("verification") or []),
            "unspoken_truth": json.dumps(p.get("unspoken_truth") or []),
            "follow_ups": json.dumps(p.get("follow_ups") or []),
            "sid": sid,
        }
        cur = db.execute(
            f"UPDATE posts SET {','.join(c + '=:' + c for c in NOTE_COLS)} "
            "WHERE status_id = :sid", vals)
        # A note whose post is not in `posts` — pruned raw JSONL, or a note
        # written against a different vault. Silently dropping it is how a
        # merged table loses data a separate one would have kept, so it is
        # reported rather than swallowed.
        if cur.rowcount == 0:
            orphans.append(sid)

    if orphans:
        print(f"WARNING: {len(orphans)} note(s) have no row in `posts` and were "
              f"NOT applied: {', '.join(orphans[:5])}"
              f"{'…' if len(orphans) > 5 else ''}", file=sys.stderr)

    for e in read_jsonl(vault / "entities.jsonl"):
        db.execute("INSERT OR REPLACE INTO note_entities VALUES (?,?,?,?,?,?,?,?)", (
            _sid(e.get("source_id")), sortable(e.get("observed_at")), e.get("handle"),
            e.get("type"), e.get("key"), e.get("display"), e.get("role"),
            json.dumps(e.get("attrs") or {}),
        ))

    db.execute("DELETE FROM note_quantities")
    for q in read_jsonl(vault / "quantities.jsonl"):
        db.execute("INSERT INTO note_quantities VALUES (?,?,?,?,?,?,?,?,?,?)", (
            _sid(q.get("source_id")), sortable(q.get("observed_at")), q.get("handle"),
            q.get("kind"), q.get("value"), q.get("unit"), q.get("of"),
            int(bool(q.get("stated", True))), q.get("derived_from"), q.get("as_of"),
        ))

    db.execute("DELETE FROM note_relations")
    for r in read_jsonl(vault / "relations.jsonl"):
        db.execute("INSERT INTO note_relations VALUES (?,?,?,?,?,?,?,?)", (
            _sid(r.get("source_id")), sortable(r.get("observed_at")),
            r.get("subject"), r.get("predicate"), r.get("object"),
            json.dumps(r["qualifier"]) if r.get("qualifier") else None,
            r.get("confidence"), r.get("source_url"),
        ))

    db.commit()
    counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("note_entities", "note_quantities", "note_relations")}
    counts["noted_posts"] = db.execute(
        "SELECT count(*) FROM posts WHERE summary IS NOT NULL").fetchone()[0]
    return counts


def build(vault: Path, db_path: Path, rebuild: bool) -> dict:
    """Standalone build. `rebuild` only drops the NOTE tables — it must never
    unlink the file, because that file is usually index.db."""
    db = sqlite3.connect(db_path)
    if rebuild:
        for t in ("note_relations", "note_quantities", "note_entities"):
            db.execute(f"DROP TABLE IF EXISTS {t}")
        # Blank the note columns on posts too; they are the other half of a
        # note and a --rebuild that left them would be a half rebuild.
        db.execute("UPDATE posts SET summary=NULL, abstract=NULL, "
                   "why_it_matters=NULL, verification=NULL, "
                   "unspoken_truth=NULL, actionability=NULL, confidence=NULL, "
                   "signal_type=NULL, quality_flags=NULL, note_path=NULL")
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
