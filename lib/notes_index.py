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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vocab  # noqa: E402

LEDGERS = ("posts", "entities", "quantities", "relations")

# The note's fan-out lives as JSON on the post row; these three views unnest it
# with json_each so every aggregation query below is written against rows.
#
# TRIPWIRE: a json_each unnest CANNOT be indexed, so every query here is a full
# scan plus a JSON parse. Measured on this schema, with the same fan-out per
# post (~4 entities, 2 quantities, 2 relations):
#
#     posts    v_flow_by_token   key lookup   v_entity_freq
#     1,000              15ms          4ms            11ms
#    10,000             150ms         36ms           124ms
#    50,000             770ms        185ms           665ms
#
# Linear, and still an order of magnitude under Datasette's 8s
# sql_time_limit_ms at 50k. At roughly 150 posts/day that is a year of capture.
# Materialise these back into real tables when `posts` approaches ~300k rows, or
# sooner if the fan-out per post grows a lot. The markdown notes and the JSONL
# ledgers are the source of truth, so it is a rebuild, not a migration.
UNNEST = """
DROP VIEW IF EXISTS note_entities;
CREATE VIEW note_entities AS
SELECT p.status_id, p.posted_sortable AS observed_at, p.handle,
       je.value ->> 'type'    AS type,
       je.value ->> 'key'     AS key,
       je.value ->> 'display' AS display,
       je.value ->> 'role'    AS role,
       je.value ->> 'attrs'   AS attrs,
       je.value ->> 'source'  AS source
FROM posts p, json_each(p.note_entities) je
WHERE p.note_entities IS NOT NULL;

DROP VIEW IF EXISTS note_quantities;
CREATE VIEW note_quantities AS
SELECT p.status_id, p.posted_sortable AS observed_at, p.handle,
       je.value ->> 'kind'         AS kind,
       CAST(je.value ->> 'value' AS REAL) AS value,
       je.value ->> 'unit'         AS unit,
       je.value ->> 'of'           AS of_entity,
       CAST(je.value ->> 'stated' AS INTEGER) AS stated,
       je.value ->> 'derived_from' AS derived_from,
       je.value ->> 'as_of'        AS as_of
FROM posts p, json_each(p.note_quantities) je
WHERE p.note_quantities IS NOT NULL;

DROP VIEW IF EXISTS note_relations;
CREATE VIEW note_relations AS
SELECT p.status_id, p.posted_sortable AS observed_at,
       je.value ->> 'subject'    AS subject,
       je.value ->> 'predicate'  AS predicate,
       je.value ->> 'object'     AS object,
       je.value ->> 'qualifier'  AS qualifier,
       je.value ->> 'confidence' AS confidence,
       p.url                     AS source_url
FROM posts p, json_each(p.note_relations) je
WHERE p.note_relations IS NOT NULL;
"""

SCHEMA = ""   # no note tables any more: the note lives on `posts`


VIEWS = """
-- Each view is DROPped before it is created. `CREATE VIEW IF NOT EXISTS` is a
-- trap for a definition that changes: it silently keeps the old view, so a
-- renamed column never reaches the server. That happened when v_post.summary
-- became v_post.overview — the file said `overview`, the database still had
-- `summary`, and the canned query 400'd with "no such column: overview".

-- ═══ ① READ ONE POST — the markdown note's own shape ══════════════════════
-- Mirrors vault/posts/<date>/<id>.md block for block, so what you read here and
-- what you read in the file are the same document. The field contract is
-- generated at references/contract/schema.json; this view is its SQL face.
DROP VIEW IF EXISTS v_post;
CREATE VIEW v_post AS
SELECT
  p.status_id,
  json_object('schema', json_extract(p.note_meta, '$.schema'),
              'id', 'x-' || p.status_id, 'url', p.url)          AS identity,
  json_object('captured_at', p.captured_at, 'posted_at', p.posted_at,
              'run_id', p.run_id,
              'author', json_object(
                 'handle', p.handle, 'display_name', p.display_name,
                 'verified', p.verified,
                 'account_type', json_extract(p.note_labels, '$.account_type'),
                 'first_party', json_extract(p.note_labels, '$.first_party')))
                                                                AS provenance,
  json_object('replies', p.replies, 'reposts', p.reposts, 'likes', p.likes,
              'views', p.views,
              'engagement_rate', json_extract(p.note_meta, '$.engagement_rate'))
                                                                AS metrics,
  json(coalesce(p.note_labels, '{}'))                           AS labels,
  -- entities, nested BY TYPE. json(m) not m: json_group_object embeds an
  -- already-JSON string as a quoted STRING, so the arrays came out escaped.
  (SELECT json_group_object(t, json(m)) FROM (
      SELECT e.type AS t,
             json_group_array(json_object('key', e.key, 'display', e.display,
                                          'role', e.role, 'source', e.source)) AS m
      FROM note_entities e WHERE e.status_id = p.status_id
      GROUP BY e.type))                                         AS entities,
  (SELECT json_group_array(json_object(
            'kind', q.kind, 'value', q.value, 'unit', q.unit,
            'of', q.of_entity, 'stated', q.stated,
            'derived_from', q.derived_from))
     FROM note_quantities q WHERE q.status_id = p.status_id)     AS quantities,
  (SELECT json_group_array(json_object(
            'subject', r.subject, 'predicate', r.predicate,
            'object', r.object, 'confidence', r.confidence))
     FROM note_relations r WHERE r.status_id = p.status_id)      AS relations,
  json(coalesce(p.note_summary, '{}'))                          AS summary,
  json(coalesce(p.note_narrative, '{}'))                        AS narrative,
  -- what the CAPTURE stage thought, kept beside it because it is often wrong
  json_object('evidence', p.evidence, 'categories', p.categories,
              'usd_magnitude', p.usd_magnitude)                 AS classifier,
  p.shot, p.note, p.text AS post_text
FROM posts p WHERE p.note_summary IS NOT NULL
ORDER BY p.posted_sortable DESC;

-- ═══ ② FILTERING — scalars extracted, so WHERE stays readable ════════════
DROP VIEW IF EXISTS v_notes;
CREATE VIEW v_notes AS
SELECT status_id, posted_sortable AS posted_at, handle, url, shot,
       json_extract(note_labels, '$.actionability') AS actionability,
       json_extract(note_labels, '$.confidence')    AS confidence,
       json_extract(note_labels, '$.stance')        AS stance,
       json_extract(note_labels, '$.horizon')       AS horizon,
       json_extract(note_labels, '$.account_type')  AS account_type,
       json_extract(note_labels, '$.cluster')       AS cluster,
       json_extract(note_labels, '$.signal_type')   AS signal_type,
       json_extract(note_labels, '$.quality_flags') AS quality_flags,
       json_extract(note_summary, '$.claim')        AS claim,
       json_extract(note_summary, '$.abstract')     AS abstract,
       note,
       (SELECT group_concat(display, ', ') FROM note_entities e
          WHERE e.status_id = posts.status_id AND e.type='tokens') AS tokens,
       (SELECT count(*) FROM note_quantities q
          WHERE q.status_id = posts.status_id)                     AS n_quantities,
       (SELECT count(*) FROM note_relations r
          WHERE r.status_id = posts.status_id)                     AS n_relations
FROM posts WHERE note_summary IS NOT NULL ORDER BY posted_sortable DESC;

-- Captured but not yet analysed. This is what the note pass drains.
DROP VIEW IF EXISTS v_note_backlog;
CREATE VIEW v_note_backlog AS
SELECT status_id, handle, posted_sortable AS posted_at, evidence, categories,
       substr(text, 1, 240) AS excerpt, url, shot
FROM posts WHERE note_summary IS NULL ORDER BY posted_sortable DESC;

-- ═══ ③ AGGREGATION — questions ACROSS posts ══════════════════════════════
DROP VIEW IF EXISTS v_entity_freq;
CREATE VIEW v_entity_freq AS
SELECT type, key, max(display) AS display,
       group_concat(DISTINCT source) AS resolved_by,
       count(DISTINCT status_id) AS posts,
       count(DISTINCT handle)    AS sources,
       sum(role IN ('subject','actor')) AS as_subject,
       min(observed_at) AS first_seen, max(observed_at) AS last_seen
FROM note_entities GROUP BY type, key ORDER BY posts DESC, sources DESC;

-- Two entities named by the same post. `distinct_sources` is the only column
-- separating a cluster from one account quoting itself.
DROP VIEW IF EXISTS v_entity_cooccurrence;
CREATE VIEW v_entity_cooccurrence AS
SELECT a.type AS a_type, a.display AS a, b.type AS b_type, b.display AS b,
       count(DISTINCT a.status_id) AS posts,
       count(DISTINCT a.handle)    AS distinct_sources,
       max(a.observed_at) AS last_seen
FROM note_entities a JOIN note_entities b
  ON a.status_id=b.status_id AND (a.type||a.key) < (b.type||b.key)
GROUP BY a.type,a.key,b.type,b.key
HAVING posts > 1 ORDER BY distinct_sources DESC, posts DESC;

-- Money by token. `stated=1` only: never sum a number the note derived.
DROP VIEW IF EXISTS v_flow_by_token;
CREATE VIEW v_flow_by_token AS
SELECT of_entity AS token, kind, unit,
       count(*) n, round(sum(value),2) total, round(max(value),2) largest,
       min(observed_at) first_seen, max(observed_at) last_seen
FROM note_quantities
WHERE stated=1 AND unit='USD' AND of_entity IS NOT NULL
GROUP BY of_entity, kind, unit ORDER BY total DESC;

DROP VIEW IF EXISTS v_source_quality;
CREATE VIEW v_source_quality AS
SELECT handle, count(*) notes,
       sum(json_extract(note_labels,'$.actionability') IN ('verify','act')) actionable,
       sum(json_extract(note_labels,'$.actionability') = 'archive')         archived,
       -- high_conf counts HISTORICAL notes only: note-level confidence was
       -- removed on 2026-09-09 after measuring inverted against human review
       -- (0 of 27 high-confidence notes kept). Kept so the column does not
       -- vanish from a view someone may be querying; it stops growing.
       sum(json_extract(note_labels,'$.confidence') = 'high')               high_conf_legacy,
       round(1.0*sum(json_extract(note_labels,'$.actionability')
                     IN ('verify','act'))/count(*), 2)                      hit_rate,
       round(avg(json_extract(note_meta,'$.engagement_rate')), 5)           avg_eng,
       max(posted_sortable) last_seen
FROM posts WHERE note_summary IS NOT NULL
GROUP BY handle ORDER BY hit_rate DESC, notes DESC;

-- Which whitelisted accounts are actually worth the rotation slot.
--
-- DELIBERATELY NOT A SCORE. This project deleted `score` and `rank` on
-- 2026-09-08 and note-level `confidence` on 2026-09-09, both for being read as
-- verdicts they had not earned. This puts the components side by side and lets
-- a human weigh them. The ORDER BY is a starting point, not a ruling.
--
-- READ `notes` FIRST — it is the denominator for every rate here. An account
-- with 1 note at act_rate 1.00 is not better than one with 64 at 0.13; it is
-- unmeasured. Small-n noise is the failure mode of this view.
--
-- RATES, NOT COUNTS. The first cut carried five raw counts — actionable,
-- quantified, with_relations, loose_numbers, promotional — and they correlated
-- at r≈0.90 with EACH OTHER, because every one of them scales with how many
-- notes an account has. Five columns all answering "how much did this account
-- post". Dividing by `notes` makes them independent and comparable across
-- accounts of very different volume, which is the whole point of the view.
--
-- The columns, and what each is evidence of:
--   peer_follows  how many OTHER roster accounts follow this one. A follow is a
--                 standing endorsement where a mention is incidental, and these
--                 are accounts we already hand-picked — peer respect, not
--                 popularity. The only signal here not derived from our own
--                 model, and the slowest to move (8 seeds/day, ~5-day sweep).
--   notes         the denominator. Read it before any rate.
--   act_rate      share of notes the model marked `verify` or `act` — there was
--                 a checkable number, or something to do. The value signal.
--   struct_rate   share of notes that produced a quantity or a graph edge: the
--                 post named entities and numbers rather than having a mood.
--                 Replaces `quantified` and `with_relations`, which were r=0.90
--                 with each other and measured the same thing twice.
--   loose_rate    share whose OWN numbers were flagged — no denominator, ROE
--                 framing, unreconciled figures. The ACCURACY signal, and a
--                 negative. See vocab.FLAG_NUMBERS.
--   promo_rate    share flagged for how the SOURCE behaves: engagement
--                 instructions, paid or affiliated, self-quote clusters. A
--                 conflict signal, which is NOT inaccuracy — a protocol talking
--                 about itself can still be precise. See vocab.FLAG_SOURCE.
--
-- NO HUMAN COLUMN. `review` holds 142 keep/reject decisions and they were here
-- until 2026-09-09, but nothing reviews on the current path, so the number was
-- frozen history presented as a live signal. Consequence: everything below is
-- model- or graph-derived and nothing is validated against a human judgement.
-- Treat the ordering as a hypothesis about your sources, not a measurement.
DROP VIEW IF EXISTS v_account_value;
CREATE VIEW v_account_value AS
SELECT
  a.handle,
  a.signal_type,
  (SELECT count(DISTINCT f.seed) FROM follows f
     WHERE lower(f.handle) = '@' || lower(a.handle)
       AND lower(f.seed)  <> '@' || lower(a.handle))                    AS peer_follows,
  count(p.status_id)                                                    AS notes,
  round(1.0 * sum(json_extract(p.note_labels,'$.actionability')
                  IN ('verify','act')) / nullif(count(p.status_id),0), 2) AS act_rate,
  round(1.0 * sum(json_array_length(coalesce(p.note_quantities,'[]')) > 0
                  OR json_array_length(coalesce(p.note_relations,'[]')) > 0)
        / nullif(count(p.status_id),0), 2)                              AS struct_rate,
  round(1.0 * sum(EXISTS (SELECT 1 FROM json_each(
                    coalesce(json_extract(p.note_labels,'$.quality_flags'),'[]')) x
                   WHERE x.value IN ('emissions-unsplit', 'no-denominator', 'no-liquidation-level', 'no-tvl-floor', 'notional-as-profit', 'price-target', 'roe-framing', 'self-reported', 'unnamed-chain', 'unreconciled-numbers')))
        / nullif(count(p.status_id),0), 2)                              AS loose_rate,
  round(1.0 * sum(EXISTS (SELECT 1 FROM json_each(
                    coalesce(json_extract(p.note_labels,'$.quality_flags'),'[]')) x
                   WHERE x.value IN ('engagement-instruction', 'first-party-claim', 'paid-or-affiliated', 'self-quote-cluster')))
        / nullif(count(p.status_id),0), 2)                              AS promo_rate,
  max(p.posted_sortable)                                                AS last_post
FROM accounts a
LEFT JOIN posts p
  ON lower(p.handle) = '@' || lower(a.handle)
 AND p.note_summary IS NOT NULL
GROUP BY lower(a.handle)
-- Peer respect first, then value density. Accounts with too few notes to judge
-- sort where their peer_follows puts them, which is honest: that is the only
-- thing actually known about them.
ORDER BY peer_follows DESC, act_rate DESC, notes DESC;

-- The pipeline's own error rate, countable.
DROP VIEW IF EXISTS v_quality_flags;
CREATE VIEW v_quality_flags AS
SELECT je.value AS flag, count(*) posts,
       group_concat(DISTINCT substr(p.status_id,-8)) AS example_ids
FROM posts p, json_each(json_extract(p.note_labels,'$.quality_flags')) je
GROUP BY je.value ORDER BY posts DESC;

-- ═══ ④ GRAPH ═════════════════════════════════════════════════════════════
DROP VIEW IF EXISTS v_note_edges;
CREATE VIEW v_note_edges AS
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
    # SCHEMA may already have been applied by index_db.build (it must be, so
    # that upsert_post can write regex entities before this runs). Idempotent
    # either way.
    db.executescript(SCHEMA)
    db.executescript(UNNEST)     # the three fan-out views, before VIEWS uses them
    db.executescript(VIEWS)

    ledger = read_jsonl(vault / "posts.jsonl")
    # Append-only: a re-written note appears twice. Last row for an id wins.
    latest = {}
    for r in ledger:
        if r.get("id"):
            latest[r["id"]] = r

    NOTE_COLS = ("posted_sortable", "note_meta", "note_labels",
                 "note_summary", "note_narrative", "note")
    orphans = []
    for nid, p in latest.items():
        sid = nid[2:] if nid.startswith("x-") else nid
        vals = {
            "posted_sortable": sortable(p.get("posted_at")),
            # A clickable link, not a bare path. `note_path` inside note_meta
            # is 'posts/<date>/<id>.md'; the UI serves vault/posts at /notes/,
            # so this opens the actual markdown in a new tab.
            "note": (f'<a href="/notes/{p["note"][6:]}" target="_blank">'
                     f'{p["note"].split("/")[-1]}</a>'
                     if (p.get("note") or "").startswith("posts/") else None),
            "note_meta": json.dumps({
                "note_path": p.get("note"), "noted_at": p.get("captured_at"),
                "schema": p.get("schema"),
                "engagement_rate": p.get("engagement_rate"),
            }),
            "note_labels": json.dumps({
                "signal_type": p.get("signal_type") or [],
                "confidence": p.get("confidence"),
                "actionability": p.get("actionability"),
                "stance": p.get("stance"),
                "horizon": p.get("horizon"),
                "evidence_basis": p.get("evidence_basis") or [],
                "quality_flags": p.get("quality_flags") or [],
                "tags": p.get("tags") or [],
                "cluster": p.get("cluster"),
                "account_type": p.get("account_type"),
                "first_party": p.get("first_party"),
            }),
            "note_summary": json.dumps({
                "claim": p.get("summary"), "abstract": p.get("abstract"),
            }),
            "note_narrative": json.dumps({
                "why_it_matters": p.get("why_it_matters"),
                "verification": p.get("verification") or [],
                "unspoken_truth": p.get("unspoken_truth") or [],
                "follow_ups": p.get("follow_ups") or [],
                "links": p.get("links") or [],
            }),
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

    # The three fan-out blocks become JSON arrays on the post row. Grouped by
    # status_id first so each post is written once.
    from collections import defaultdict
    ents, qtys, rels = defaultdict(list), defaultdict(list), defaultdict(list)
    for e in read_jsonl(vault / "entities.jsonl"):
        ents[_sid(e.get("source_id"))].append({
            "type": e.get("type"), "key": e.get("key"),
            "display": e.get("display"), "role": e.get("role"),
            "attrs": e.get("attrs") or {}, "source": "model"})
    for q in read_jsonl(vault / "quantities.jsonl"):
        qtys[_sid(q.get("source_id"))].append({
            "kind": q.get("kind"), "value": q.get("value"),
            "unit": q.get("unit"), "of": q.get("of"),
            "stated": int(bool(q.get("stated", True))),
            "derived_from": q.get("derived_from"), "as_of": q.get("as_of")})
    for r in read_jsonl(vault / "relations.jsonl"):
        rels[_sid(r.get("source_id"))].append({
            "subject": r.get("subject"), "predicate": r.get("predicate"),
            "object": r.get("object"), "qualifier": r.get("qualifier"),
            "confidence": r.get("confidence")})

    for sid in set(ents) | set(qtys) | set(rels):
        if not sid:
            continue
        # Keep any regex entities upsert_post already put on the row; the model
        # rows are authoritative for a (type, key) it also resolved.
        row = db.execute("SELECT note_entities FROM posts WHERE status_id=?",
                         (sid,)).fetchone()
        prior = json.loads(row[0]) if row and row[0] else []
        model = ents.get(sid) or []
        have = {(x.get("type"), x.get("key")) for x in model}
        keep_regex = [x for x in prior if x.get("source") == "regex"
                      and (x.get("type"), x.get("key")) not in have]
        db.execute(
            "UPDATE posts SET note_entities=?, note_quantities=?, "
            "note_relations=? WHERE status_id=?",
            (json.dumps(model + keep_regex),
             json.dumps(qtys.get(sid) or []),
             json.dumps(rels.get(sid) or []), sid))

    db.commit()
    counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("note_entities", "note_quantities", "note_relations")}
    counts["noted_posts"] = db.execute(
        "SELECT count(*) FROM posts WHERE note_summary IS NOT NULL").fetchone()[0]
    return counts


def build(vault: Path, db_path: Path, rebuild: bool) -> dict:
    """Standalone build. `rebuild` only drops the NOTE tables — it must never
    unlink the file, because that file is usually index.db."""
    db = sqlite3.connect(db_path)
    if rebuild:
        db.execute("UPDATE posts SET note_meta=NULL, note_labels=NULL, "
                   "note_summary=NULL, note_narrative=NULL, "
                   "note_quantities=NULL, note_relations=NULL")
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
