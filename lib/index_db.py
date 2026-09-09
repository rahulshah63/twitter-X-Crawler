#!/usr/bin/env python3
"""Build a queryable SQLite index over the vault, for Datasette to serve.

The flat files stay the source of truth — that is the LLM Wiki pattern this repo
is built on: the notes are an immutable sources layer, and everything above them
is rewritten from scratch on each ingest. So this database is DERIVED and always
safe to delete; `--rebuild` reconstructs it from JSONL and markdown.

The one exception is the `review` table, which holds human decisions and is
therefore the only thing here that cannot be regenerated. It is keyed on
status_id and preserved across rebuilds.

    python index_db.py build --rebuild
    datasette vault/index.db --setting sql_time_limit_ms 5000

Datasette gives search, facets, filters and custom SQL with no UI to maintain,
which is why there is no UI in this repo.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB))
import snowflake
import vault as vault_lib
import vocab  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
  status_id TEXT PRIMARY KEY,
  url TEXT, handle TEXT, display_name TEXT, verified INTEGER,
  posted_at TEXT, captured_at TEXT, run_id TEXT, source TEXT,
  text TEXT, text_len INTEGER,
  truncated INTEGER, expanded INTEGER, is_repost INTEGER,
  is_quote INTEGER, is_pinned INTEGER, quoted_handle TEXT,
  has_media INTEGER, screenshot TEXT,
  replies INTEGER, reposts INTEGER, likes INTEGER, views INTEGER,
  evidence TEXT, categories TEXT,
  usd_magnitude INTEGER, links TEXT, mentions TEXT,
  -- A markdown image, rendered by datasette-render-markdown. Stored on `posts`
  -- rather than only on the views, because the raw table with facets is a
  -- perfectly good way to browse and a bare file path is not viewable.
  shot TEXT,

  -- ── the note ─────────────────────────────────────────────────────────
  -- One post, one row, whatever stage produced the column. `posts` used to
  -- hold only capture output and a separate `notes` table held the model's;
  -- reading a post then meant a join, and the two tables were 1:1 by
  -- construction. Merged 2026-09-08.
  --
  -- Two writers, and they do not collide: `upsert_post` names only the capture
  -- columns in its ON CONFLICT SET clause, and the note pass UPDATEs only
  -- these. A rebuild reloads both from their own JSONL.
  -- FOUR JSON blocks, mirroring the markdown note's frontmatter sections,
  -- not 23 flat columns. Twenty-three made `posts` unreadable in the UI — a
  -- horizontal scroll of note_path, noted_at, schema, account_type,
  -- first_party, … — and none of them are queried on their own.
  --
  -- `posted_sortable` stays flat because it is the ORDER BY and the window
  -- bound on every query, and an index on a json_extract is a worse trade than
  -- one column. Everything else is read as a block or extracted:
  --   json_extract(note_labels, '$.actionability')
  posted_sortable TEXT,           -- 'YYYY-MM-DD HH:MM:SS'; posted_at is not
  note_meta TEXT,                 -- {note_path, noted_at, schema, engagement_rate}
  note TEXT,                      -- clickable <a> to the rendered markdown
  note_labels TEXT,               -- {signal_type[], confidence, actionability,
                                  --  stance, horizon, evidence_basis[],
                                  --  quality_flags[], tags[], cluster,
                                  --  account_type, first_party}
  note_summary TEXT,              -- {claim, abstract}
  note_narrative TEXT,            -- {why_it_matters, verification[],
                                  --  unspoken_truth[], follow_ups[], links[]}
  -- The three fan-out blocks, as JSON arrays on the row. `note_entities`,
  -- `note_quantities` and `note_relations` are VIEWS that json_each these back
  -- into rows, so every aggregation query is unchanged while the storage is one
  -- table. See the tripwire note on those views before scaling this.
  note_entities TEXT,             -- [{type, key, display, role, attrs, source}]
  note_quantities TEXT,           -- [{kind, value, unit, of, stated, derived_from}]
  note_relations TEXT             -- [{subject, predicate, object, qualifier, confidence}]
);
CREATE INDEX IF NOT EXISTS ix_posts_sortable ON posts(posted_sortable);
CREATE INDEX IF NOT EXISTS ix_posts_act
  ON posts(json_extract(note_labels, '$.actionability'));
CREATE INDEX IF NOT EXISTS ix_posts_handle   ON posts(handle);
CREATE INDEX IF NOT EXISTS ix_posts_posted   ON posts(posted_at);



-- Who each crawled account follows. Derived from vault/graph/follows.jsonl,
-- so it rebuilds freely. A follow is a STANDING endorsement, which is why this
-- is kept apart from mentions: people mention scammers, critics and jokes.
CREATE TABLE IF NOT EXISTS follows (
  seed TEXT, handle TEXT, kind TEXT, display_name TEXT, bio TEXT,
  verified INTEGER, captured_at TEXT,
  PRIMARY KEY (seed, handle, kind)
);
CREATE INDEX IF NOT EXISTS ix_follows_handle ON follows(handle);

CREATE TABLE IF NOT EXISTS accounts (
  handle TEXT PRIMARY KEY, tier INTEGER, cadence_h REAL,
  signal_type TEXT, last_ok TEXT, max_status_id TEXT,
  posts_captured INTEGER DEFAULT 0
);

-- The only table that is NOT derived. Human decisions live here and survive
-- --rebuild, because losing them means re-reviewing everything by hand.
CREATE TABLE IF NOT EXISTS review (
  status_id TEXT PRIMARY KEY,
  decision TEXT,                 -- keep | reject | later
  relevance INTEGER,             -- 1-5, the operator's own ranking
  reason TEXT,
  reviewed_at TEXT DEFAULT (datetime('now')),
  promoted INTEGER DEFAULT 0     -- handed to the next pipeline stage yet?
);

-- External-content FTS: rows live in `posts`, so a MATCH returns real values
-- instead of the NULLs a contentless table hands back.
-- Analyst output from the retired propose/approve flow (2026-09-08). Kept
-- because it holds real decisions and dropping it would destroy them; nothing
-- writes to it now. NOT derived —
-- like `review`, these survive --rebuild, because they are the judgment the
-- deterministic stages cannot produce.
--
-- An opportunity is something a reader could ACT on: a named pool, a rate, a
-- weighting, a mechanism. Protocol traction ("we passed $80M volume") is context
-- and belongs in a story, never here.
CREATE TABLE IF NOT EXISTS opportunities (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  kind TEXT,                     -- yield | spot | airdrop | exploit-adjacent | infra
  mechanics TEXT NOT NULL,       -- how it works, AS POSTED
  why TEXT,                      -- why it is interesting
  risk TEXT NOT NULL,            -- never null: no risk stated = not an opportunity
  verification TEXT,             -- what was checked, and against what
  verdict TEXT,                  -- confirmed | inflated | unverified | contradicted
  confidence TEXT,               -- low | medium | high
  -- proposed -> (admin approves) -> open. Nothing an analyst writes is
  -- live until a human says so; `v_opportunities` shows only approved rows.
  status TEXT DEFAULT 'proposed',  -- proposed | open | acted | expired | killed
  approved_at TEXT, approved_by TEXT, rejected_reason TEXT,
  source_ids TEXT,               -- JSON array of status_id
  entities TEXT,                 -- JSON array
  created_at TEXT DEFAULT (datetime('now')),
  story_id INTEGER REFERENCES stories(id)
);
CREATE INDEX IF NOT EXISTS ix_opp_status ON opportunities(status);

-- A story is the thesis that connects several posts: the thing the ranker can
-- never see because it scores one row at a time. "Robinhood Chain tokenised
-- equities as meme base pairs, so LP the stock side" is a story; the individual
-- posts under it are evidence.
CREATE TABLE IF NOT EXISTS stories (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  thesis TEXT NOT NULL,          -- the mechanism, not the mood
  catalyst TEXT,                 -- what is driving it now
  counter TEXT,                  -- the case against. Required before it ships.
  status TEXT DEFAULT 'proposed',  -- proposed | open | playing-out | dead
  approved_at TEXT, approved_by TEXT, rejected_reason TEXT,
  source_ids TEXT,               -- JSON array of status_id
  entities TEXT,
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);

CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
  text, handle, content='posts', content_rowid='rowid'
);
"""

VIEWS = """



DROP VIEW IF EXISTS v_search;
CREATE VIEW v_search AS
  SELECT p.status_id, p.handle, p.posted_at, p.categories,
         substr(p.text,1,240) AS excerpt, p.url
  FROM posts_fts f JOIN posts p ON p.rowid = f.rowid;

-- ── Social / entity graph ────────────────────────────────────────────────
-- Edges are DERIVED from what was captured, so they cannot assert anything a
-- human did not approve: an opportunity or story only contributes edges once
-- its status leaves 'proposed'.

DROP VIEW IF EXISTS v_graph_edges;
CREATE VIEW v_graph_edges AS
  -- who talks about what
  -- `author` = a handle we crawl (it has posts). `people` = merely mentioned by
  -- someone. They looked identical in the graph, so clicking a mentioned handle
  -- opened a posts filter that could only ever be empty.
  SELECT p.handle AS source, e.display AS target, 'covers' AS kind,
         count(*) AS weight,
         CASE WHEN e.type = 'people' AND EXISTS (
                SELECT 1 FROM posts p2 WHERE lower(p2.handle) = lower(e.display))
              THEN 'author' ELSE e.type END AS target_type
  FROM posts p JOIN note_entities e USING (status_id)
  -- Drop the self-loop. Rows captured before the self-mention fix list the
  -- author in their own `people` bucket, which produced a 38x "@x covers @x"
  -- edge that dominated the graph and meant nothing.
  WHERE lower(e.display) <> lower(p.handle)
  GROUP BY p.handle, e.display
  UNION ALL
  -- who quotes whom. A quote is an endorsement; a self-quote is not, so it is
  -- excluded — one account amplifying itself is one voice, not two.
  SELECT p.handle, p.quoted_handle, 'quotes', count(*),
         CASE WHEN EXISTS (SELECT 1 FROM posts p2
                           WHERE lower(p2.handle) = lower(p.quoted_handle))
              THEN 'author' ELSE 'people' END
  FROM posts p
  WHERE p.quoted_handle IS NOT NULL
    AND lower(p.quoted_handle) <> lower(p.handle)
  GROUP BY p.handle, p.quoted_handle
  UNION ALL
  -- typed relations (deploys_on, offers_yield, depends_on, ...). These carry a
  -- predicate and a confidence, which the derived "covers" edges cannot, so
  -- they are the higher-quality half of the graph.
  --
  -- Reads `note_relations`, which is the note's own edges. There used to be a
  -- separate `relations` TABLE here, loaded from the same vault/relations.jsonl
  -- — measured on the server: 5 rows in each, identical. One file, two
  -- destinations, and the graph could only ever read one of them.
  -- target_type resolves the object's REAL entity type instead of the literal
  -- 'relation'. Hardcoding it split every entity that appeared in both a
  -- `covers` edge and a typed relation into TWO nodes — $PUMP was drawn once as
  -- a token and once as a "relation", in different colours, at different
  -- positions. Fall back to 'literal' for an object that is a date or a number.
  SELECT r.subject, r.object, r.predicate, count(*),
         coalesce((SELECT e.type FROM note_entities e
                    WHERE e.display = r.object OR e.key = r.object LIMIT 1),
                  'literal')
  FROM note_relations r
  WHERE r.subject IS NOT NULL AND r.object IS NOT NULL
    AND lower(r.subject) <> lower(r.object)
  GROUP BY r.subject, r.object, r.predicate
;

DROP VIEW IF EXISTS v_graph_nodes;
CREATE VIEW v_graph_nodes AS
  -- `weight` is how often the entity was the SUBJECT or ACTOR of a post, not
  -- how often it was named. A token 40 accounts mention in passing is not more
  -- important than one a post is actually about, and every node being the same
  -- size hid that distinction completely.
  SELECT id, type, max(weight) AS weight, max(resolved_by) AS resolved_by
  FROM (
    -- A SOURCE is not always an account. `covers` and `quotes` start at a
    -- crawled handle, but a typed relation starts at whatever the subject is —
    -- an address, a token, a protocol. Typing every source 'author' drew
    -- 0x434b… and $PAIR twice, once as an author and once as their real type.
    SELECT e.source AS id,
           CASE WHEN EXISTS (SELECT 1 FROM posts p
                              WHERE lower(p.handle) = lower(e.source))
                THEN 'author'
                ELSE coalesce((SELECT n.type FROM note_entities n
                                WHERE n.display = e.source OR n.key = e.source
                                LIMIT 1), 'literal') END AS type,
           (SELECT count(*) FROM posts p WHERE lower(p.handle) = lower(e.source))
             AS weight,
           'capture' AS resolved_by
    FROM v_graph_edges e
    UNION ALL
    SELECT e.target, e.target_type,
           coalesce((SELECT sum(f.as_subject) FROM v_entity_freq f
                      WHERE f.display = e.target), 0),
           coalesce((SELECT max(f.resolved_by) FROM v_entity_freq f
                      WHERE f.display = e.target), 'derived')
    FROM v_graph_edges e
  ) GROUP BY id, type;

-- Two entities named by the SAME post, where 2+ DIFFERENT accounts said so.
-- This is the corroboration edge the entity layer was built for and the graph
-- could not show: `covers` only ever links an account to a thing, so two things
-- that always travel together had no edge between them.
DROP VIEW IF EXISTS v_graph_cooccurrence;
CREATE VIEW v_graph_cooccurrence AS
  SELECT a AS source, b AS target, 'co-occurs' AS kind,
         distinct_sources AS weight, b_type AS target_type,
         posts, distinct_sources
  FROM v_entity_cooccurrence
  WHERE distinct_sources >= 2
  ORDER BY distinct_sources DESC, posts DESC;

-- Shared subjects: two accounts covering the same entity. This is the actual
-- social signal — accounts that independently land on the same protocol are
-- worth more than accounts that merely mention each other.
-- Clicking a mentioned handle should show the PERSON: who talked about them,
-- what was said, and when. The raw entity row answers with a status_id,
-- which is a join key, not an answer.
DROP VIEW IF EXISTS v_mentions;
CREATE VIEW v_mentions AS
  SELECT e.display AS subject, e.type AS subject_type,
         p.handle AS mentioned_by, p.posted_at,
         substr(p.text, 1, 240) AS excerpt, p.url, p.shot, p.status_id
  FROM note_entities e JOIN posts p USING (status_id)
  ORDER BY p.posted_at DESC;








DROP VIEW IF EXISTS v_accounts;
CREATE VIEW v_accounts AS
  SELECT a.handle, a.tier, a.cadence_h, a.last_ok,
         count(p.status_id) AS captured,
         sum(CASE WHEN r.decision = 'keep' THEN 1 ELSE 0 END) AS kept,
         max(p.posted_at) AS last_post
  FROM accounts a
  LEFT JOIN posts p ON '@' || lower(a.handle) = lower(p.handle)
  LEFT JOIN review r ON r.status_id = p.status_id
  GROUP BY a.handle ORDER BY kept DESC, captured DESC;

-- The point of the follow graph is not the raw list, it is the OVERLAP. An
-- account followed by 6 of the roster is a consensus source; one followed by a
-- single account is a personal follow and says nothing. Deliberately kept out
-- of v_graph_edges: ~2,600 follow edges would swamp the few dozen post-derived
-- ones and make the graph page unreadable.
DROP VIEW IF EXISTS v_cofollows;
CREATE VIEW v_cofollows AS
  SELECT f.handle, count(DISTINCT f.seed) AS followed_by,
         group_concat(DISTINCT f.seed) AS seeds,
         max(f.verified) AS verified,
         min(f.bio) AS bio,
         max(f.captured_at) AS last_seen
  FROM follows f
  -- Exclude accounts we already crawl: they are in the roster, not candidates.
  WHERE NOT EXISTS (SELECT 1 FROM accounts a
                     WHERE lower(a.handle) = lower(replace(f.handle, '@', '')))
  GROUP BY lower(f.handle)
  HAVING count(DISTINCT f.seed) >= 2
  ORDER BY followed_by DESC, f.handle;

-- Coverage, so a partly-swept roster is visible rather than looking like a
-- roster of accounts that follow nobody.
DROP VIEW IF EXISTS v_follow_coverage;
CREATE VIEW v_follow_coverage AS
  SELECT a.handle, a.tier,
         (SELECT count(*) FROM follows f
           WHERE lower(f.seed) = '@' || lower(a.handle)) AS follows_captured,
         (SELECT max(captured_at) FROM follows f
           WHERE lower(f.seed) = '@' || lower(a.handle)) AS crawled_at
  FROM accounts a
  ORDER BY crawled_at IS NULL DESC, crawled_at, a.handle;
"""


def _b(v) -> int | None:
    return None if v is None else int(bool(v))


def upsert_post(cur, p: dict) -> None:
    m = p.get("metrics") or {}
    sid = str(p.get("status_id") or "")
    if not snowflake.is_snowflake(sid):
        return
    # Named columns, NOT `INSERT INTO posts VALUES (...)`. The positional form
    # broke the moment the table grew note columns, and it broke silently —
    # every insert raised and the ingest loop counted it as a skipped row.
    CAPTURE_COLS = (
        "status_id", "url", "handle", "display_name", "verified", "posted_at",
        "captured_at", "run_id", "source", "text", "text_len", "truncated",
        "expanded", "is_repost", "is_quote", "is_pinned", "quoted_handle",
        "has_media", "screenshot", "replies", "reposts", "likes", "views",
        "evidence", "categories", "usd_magnitude", "links", "mentions", "shot",
    )
    cur.execute(
        f"INSERT INTO posts ({','.join(CAPTURE_COLS)}) VALUES "
        f"({','.join(':' + c for c in CAPTURE_COLS)}) "
        "ON CONFLICT(status_id) DO UPDATE SET "
        "  text=excluded.text, text_len=excluded.text_len,"
        "  truncated=excluded.truncated, expanded=excluded.expanded,"
        "  evidence=COALESCE(excluded.evidence, posts.evidence),"
        "  categories=COALESCE(excluded.categories, posts.categories),"
        "  screenshot=COALESCE(excluded.screenshot, posts.screenshot),"
        "  shot=COALESCE(excluded.shot, posts.shot)", {
        "status_id": sid, "url": p.get("url"), "handle": p.get("handle"),
        "display_name": p.get("display_name"), "verified": _b(p.get("verified")),
        "posted_at": p.get("posted_at"), "captured_at": p.get("captured_at"),
        "run_id": p.get("run_id"), "source": p.get("source"),
        "text": p.get("text") or "", "text_len": len(p.get("text") or ""),
        "truncated": _b(p.get("truncated")), "expanded": _b(p.get("expanded")),
        "is_repost": _b(p.get("is_repost")), "is_quote": _b(p.get("is_quote")),
        "is_pinned": _b(p.get("is_pinned")), "quoted_handle": p.get("quoted_handle"),
        "has_media": _b(p.get("has_media")), "screenshot": p.get("screenshot"),
        "replies": m.get("replies"), "reposts": m.get("reposts"),
        "likes": m.get("likes"), "views": m.get("views"),
        "evidence": p.get("evidence"),
        "categories": ",".join(p.get("categories") or []),
        "usd_magnitude": p.get("usd_magnitude"),
        "links": json.dumps(p.get("links") or []),
        "mentions": json.dumps(p.get("mentions") or []),
        # A MARKDOWN image, not the {"img": …} json-html shape.
        #
        # datasette-pretty-json and datasette-json-html both hook render_cell,
        # and the first non-None result wins — pretty-json got there first and
        # printed the JSON instead of drawing the picture, so every screenshot
        # silently became a blob of text. Measured: <img> count 0 on every page.
        # Markdown routes it to datasette-render-markdown, which is the only
        # renderer that claims this column, so nothing races for it.
        # Raw <img> with an explicit width, not `![](…)` markdown. The markdown
        # form emits style="max-width:100%", and 100% of a narrow table cell is
        # a thumbnail — the picture was unreadable. bleach lets this through
        # because extra_tags/extra_attrs in the Datasette metadata name `img`
        # and its attributes. Wrapped in a link so a click opens it full size.
        "shot": (f'<a href="/shots/{p["screenshot"][4:]}" target="_blank">'
                 f'<img src="/shots/{p["screenshot"][4:]}" alt="screenshot" '
                 f'width="420"></a>'
                 if (p.get("screenshot") or "").startswith("raw/") else None),
    })
    # Capture-side entities go into the SAME table the model writes, tagged
    # source='regex' and canonicalised by the same function. There used to be a
    # separate `entities` table holding raw names, which is how the graph ended
    # up with two nodes for one contract address in different cases.
    ent = p.get("entities") or {}
    regex_ents: list[dict] = []
    for bucket, names in ent.items():
        if bucket not in vocab.ENTITY_BUCKETS:
            continue
        for n in names or []:
            if not n:
                continue
            e = vault_lib._bare(bucket, n)
            key = vault_lib.entity_key(bucket, e)
            if not key:
                continue
            regex_ents.append({"type": bucket, "key": key,
                               "display": vault_lib.entity_display(bucket, e),
                               "role": None, "attrs": {}, "source": "regex"})
    if regex_ents:
        # Model rows win: a resolved entity with a role beats a regex hit with
        # none, so a regex duplicate of an already-resolved (type, key) is
        # dropped rather than doubling the entity.
        row = cur.execute("SELECT note_entities FROM posts WHERE status_id=?",
                          (sid,)).fetchone()
        existing = json.loads(row[0]) if row and row[0] else []
        have = {(x.get("type"), x.get("key")) for x in existing
                if x.get("source") == "model"}
        merged = [x for x in existing if x.get("source") == "model"]
        merged += [x for x in regex_ents if (x["type"], x["key"]) not in have]
        cur.execute("UPDATE posts SET note_entities=? WHERE status_id=?",
                    (json.dumps(merged), sid))


# The column list `upsert_post` writes positionally. Kept next to the check that
# uses it so the two cannot drift.
def _schema_posts_columns() -> tuple[str, ...]:
    """The columns `posts` is SUPPOSED to have, read from this file's own DDL.

    Was the integer 29, compared against `len(live_columns)`. That number was
    written before the note columns were merged into `posts` (2026-09-08) and
    never updated, so from that day every single `index build` saw 38 != 29,
    declared drift, and rebuilt the whole index — 149 times in the log before
    anyone noticed, because a rebuild is correct, just wasteful. Worse, the
    message was permanent, so a REAL drift would have looked like the usual
    noise.

    Deriving it from SCHEMA means the check cannot go stale again: the DDL is
    the one definition, exactly as lib/extract.js is the one extractor.
    """
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(SCHEMA)
        return tuple(r[1] for r in db.execute("PRAGMA table_info(posts)"))
    finally:
        db.close()


POSTS_COLUMNS = _schema_posts_columns()


def schema_is_stale(db_path: Path) -> str | None:
    """Does the existing posts table match the schema this code writes?

    `upsert_post` uses a POSITIONAL `INSERT INTO posts VALUES (…)`, so a table
    left over from an older schema has the wrong arity and every insert raises
    — and the ingest loop below used to swallow that, so a build against a stale
    database reported `posts: 0, rows_read: 0` and exited 0. That is the
    green-status-hiding-a-dead-system failure, and on the server `index build`
    runs without `--rebuild` after every capture, so it would have been silent.
    Detect it and rebuild rather than trusting the operator to pass a flag.
    """
    if not db_path.exists():
        return None
    db = sqlite3.connect(db_path)
    try:
        cols = [r[1] for r in db.execute("PRAGMA table_info(posts)")]
    except sqlite3.Error:
        return None
    finally:
        db.close()
    if not cols:
        return None
    # Compare the column SETS, not their lengths. A count cannot tell "the
    # notes layer added its columns" from "this database predates a migration",
    # and it reports drift for a table that is merely a different shape than
    # the constant somebody last edited.
    for gone in ("score", "rank", "summary", "actionability", "falsifiers"):
        if gone in cols:
            return f"posts still carries the removed `{gone}` column"
    have, want = set(cols), set(POSTS_COLUMNS)
    missing = want - have
    if missing:
        return (f"posts is missing {len(missing)} column(s) this build writes: "
                f"{', '.join(sorted(missing))}")
    extra = have - want
    if extra:
        return (f"posts carries {len(extra)} column(s) this build does not "
                f"write: {', '.join(sorted(extra))}")
    return None


def build(vault: Path, rebuild: bool) -> dict:
    # The vault is runtime data and is no longer checked in, so the FIRST build
    # on a fresh deploy runs against a directory that does not exist yet.
    # sqlite3.connect on a missing parent raises "unable to open database file",
    # which is what a clean clone hit before this line.
    vault.mkdir(parents=True, exist_ok=True)
    db_path = vault / "index.db"

    stale = schema_is_stale(db_path)
    if stale and not rebuild:
        print(f"schema drift: {stale} — rebuilding in place (index.db is "
              f"derived from the JSONL; review/opportunities/stories are not "
              f"dropped, so no decision is lost)", file=sys.stderr)
        rebuild = True

    db = sqlite3.connect(db_path)

    if rebuild:
        # DROP the derived objects IN PLACE. Do NOT unlink the file.
        #
        # Unlinking is what this did until 2026-09-08, and it silently froze the
        # UI: `alpha-ui` holds an open descriptor, so after a rebuild Datasette
        # went on serving the DELETED inode. Measured — the same query over HTTP
        # returned 0 rows before restarting the service and 3 after, with no
        # error anywhere. Every figure in the UI was stuck at the last restart.
        #
        # Dropping in place also removes the need to copy `review`,
        # `opportunities` and `stories` out and back: they are simply not in the
        # drop list, so the human decisions never move.
        cur = db.cursor()
        derived_views = [r[0] for r in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='view'")]
        for v in derived_views:
            cur.execute(f"DROP VIEW IF EXISTS {v}")
        for t in ("posts_fts", "posts_fts_data", "posts_fts_idx",
                  "posts_fts_docsize", "posts_fts_config",
                  "posts", "accounts", "follows"):
            cur.execute(f"DROP TABLE IF EXISTS {t}")
        # RETIRED tables. Removing a table from SCHEMA is NOT enough: the
        # existing one is then in neither the create list nor the drop list, so
        # it survives every rebuild as an orphan holding rows nothing writes and
        # nothing reads. `entities` sat at 203 stale rows while note_entities
        # held the live 221, and `relations` held 5 that were byte-identical to
        # note_relations — same subjects, same source_ids, same file. Datasette
        # listed both, so the UI offered two answers to one question.
        for t in ("entities", "relations", "note_entities", "note_quantities",
                  "note_relations", "note_labels", "note_links", "note_chunks"):
            cur.execute(f"DROP TABLE IF EXISTS {t}")
        db.commit()


    db.executescript(SCHEMA)
    # The note tables must exist before the posts loop: upsert_post writes
    # capture-side entities straight into note_entities now, so creating them
    # later (in notes_index.ingest) left every insert with no table.
    cur = db.cursor()

    # Capture writes raw rows; `categories`/`evidence`/`usd_magnitude` come from
    # classification. Run it here so the index is complete no matter which point
    # of the pipeline fed it, and so Datasette can always facet.
    #
    # Classification only. Scoring and ranking were removed on 2026-09-08 — they
    # produced a number nobody could explain (top rank in one 24h window was a
    # 425-view promo; a first-party PR post reached 93.55 because a hex address
    # in its text read as onchain evidence) and downstream readers treated it as
    # a verdict. Classification labels; it does not order.
    from classify import classify as _classify

    n_posts = 0
    n_failed = 0
    first_error = None
    for f in sorted(vault.glob("raw/*/candidates*.jsonl")) + \
             sorted(vault.glob("queue*.jsonl")):
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            try:
                p = json.loads(line)
                if "evidence" not in p:
                    p = _classify(p)
                upsert_post(cur, p)
                n_posts += 1
            except (json.JSONDecodeError, sqlite3.Error, KeyError) as e:
                # COUNT the failures. Swallowing them silently is how a build
                # against a stale schema reported zero posts and exited 0.
                n_failed += 1
                if first_error is None:
                    first_error = f"{type(e).__name__}: {e}"
                continue
    if n_failed:
        print(f"WARNING: {n_failed} row(s) failed to index "
              f"(first: {first_error})", file=sys.stderr)

    # follow graph. Append-only JSONL with repeats across sweeps, so the table
    # is keyed (seed, handle, kind) and re-ingest is idempotent.
    fol = vault / "graph" / "follows.jsonl"
    if fol.exists():
        cur.execute("DELETE FROM follows")
        for line in fol.read_text().splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            cur.execute("""INSERT OR REPLACE INTO follows
                (seed,handle,kind,display_name,bio,verified,captured_at)
                VALUES (?,?,?,?,?,?,?)""",
                        (r.get("seed"), r.get("handle"), r.get("kind"),
                         r.get("display_name") or r.get("name"), r.get("bio"),
                         1 if r.get("verified") else 0, r.get("captured_at")))

    # roster + capture state
    try:
        import yaml
        acc = yaml.safe_load((vault.parent / "config" / "accounts.yaml").read_text())
        import hwm
        st = hwm.load(vault)
        # Reconcile, do not just upsert. INSERT OR REPLACE adds and updates but
        # never deletes, so an account removed from accounts.yaml stayed in this
        # table indefinitely — @spotonchain survived its own removal, and
        # v_accounts / v_follow_coverage kept reporting a handle the crawler no
        # longer visits. The table is derived from the roster; make it say so.
        roster = {str(a["handle"]).lstrip("@").lower()
                  for a in (acc.get("accounts") or [])}
        cur.execute("DELETE FROM accounts")
        # Follow edges are keyed by seed, and a seed that left the roster is no
        # longer one of "our" accounts, so its co-follows must not keep voting
        # in v_cofollows. The JSONL keeps the raw record either way — it is
        # append-only on purpose — this only scopes what the index believes.
        if roster:
            marks = ",".join("?" * len(roster))
            cur.execute("DELETE FROM follows "
                        f"WHERE lower(replace(seed,'@','')) NOT IN ({marks})",
                        tuple(roster))
        for a in acc.get("accounts") or []:
            h = str(a["handle"]).lstrip("@")
            rec = (st.get("accounts") or {}).get("@" + h.lower(), {})
            # posts_captured was declared but never written, so INSERT OR
            # REPLACE reset it to its DEFAULT 0 on every rebuild — the column
            # read 0 for every account while the index held 86 posts. Count it
            # here. The join needs the '@' and lower(): the roster stores
            # `0xKarim`, posts store `@0xKarim`, and v_accounts already
            # normalises the same way.
            cur.execute("""INSERT OR REPLACE INTO accounts
                (handle,tier,cadence_h,signal_type,last_ok,max_status_id,
                 posts_captured)
                VALUES (?,?,?,?,?,?,
                        (SELECT count(*) FROM posts
                          WHERE lower(handle) = '@' || lower(?)))""",
                        (h, a.get("tier"), a.get("cadence_h"),
                         ",".join(a.get("signal_type") or []),
                         rec.get("last_ok"), rec.get("max_status_id"), h))
    except Exception:
        pass

    cur.execute("INSERT INTO posts_fts(posts_fts) VALUES('rebuild')")
    db.executescript(VIEWS)

    # Notes live in the SAME file as posts. Datasette serves exactly one
    # database and cannot join across two, so a separate notes.db would have
    # meant no `posts LEFT JOIN notes` — and that join is the coverage view.
    # Both are derived from the JSONL, so building them together also means a
    # `--rebuild` can never leave Datasette showing posts with notes missing.
    try:
        import notes_index
        n_counts = notes_index.ingest(db, vault)
    except Exception as e:                    # never let notes break the index
        print(f"WARNING: note tables not built: {type(e).__name__}: {e}",
              file=sys.stderr)
        n_counts = {}
    db.commit()
    stats = {
        "posts": cur.execute("SELECT count(*) FROM posts").fetchone()[0],
        "entities": cur.execute(
            "SELECT count(*) FROM note_entities").fetchone()[0],
        "relations": cur.execute(
            "SELECT count(*) FROM note_relations").fetchone()[0],
        "accounts": cur.execute("SELECT count(*) FROM accounts").fetchone()[0],
        "reviewed": cur.execute("SELECT count(*) FROM review").fetchone()[0],
        "rows_read": n_posts, "rows_failed": n_failed,
        "noted_posts": n_counts.get("noted_posts", 0),
        "note_entities": n_counts.get("note_entities", 0),
    }
    db.close()
    return stats


def review(vault: Path, status_id: str, decision: str, relevance: int | None,
           reason: str) -> int:
    db = sqlite3.connect(vault / "index.db")
    db.execute("""INSERT INTO review (status_id,decision,relevance,reason)
                  VALUES (?,?,?,?)
                  ON CONFLICT(status_id) DO UPDATE SET
                    decision=excluded.decision, relevance=excluded.relevance,
                    reason=excluded.reason, reviewed_at=datetime('now')""",
               (status_id, decision, relevance, reason))
    db.commit()
    db.close()
    print(f"{status_id}: {decision}" + (f" ({relevance}/5)" if relevance else ""))
    return 0


def add_story(vault: Path, **kw) -> int:
    db = sqlite3.connect(vault / "index.db")
    cur = db.execute(
        """INSERT INTO stories (title,thesis,catalyst,counter,source_ids,entities)
           VALUES (?,?,?,?,?,?)""",
        (kw["title"], kw["thesis"], kw.get("catalyst"), kw.get("counter"),
         json.dumps(kw.get("source_ids") or []),
         json.dumps(kw.get("entities") or [])))
    db.commit()
    sid = cur.lastrowid
    db.close()
    print(f"story #{sid}: {kw['title']}")
    return sid


def add_opportunity(vault: Path, **kw) -> int:
    if not kw.get("risk"):
        sys.exit("risk is required — an opportunity with no stated risk is a "
                 "pitch, not an opportunity")
    db = sqlite3.connect(vault / "index.db")
    cur = db.execute(
        """INSERT INTO opportunities
           (title,kind,mechanics,why,risk,verification,verdict,confidence,
            source_ids,entities,story_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (kw["title"], kw.get("kind"), kw["mechanics"], kw.get("why"), kw["risk"],
         kw.get("verification"), kw.get("verdict"), kw.get("confidence"),
         json.dumps(kw.get("source_ids") or []),
         json.dumps(kw.get("entities") or []), kw.get("story_id")))
    db.commit()
    oid = cur.lastrowid
    db.close()
    print(f"opportunity #{oid}: {kw['title']}  [{kw.get('verdict','?')}]")
    return oid


def decide(vault: Path, table: str, ident: str, action: str,
           who: str, reason: str) -> int:
    """Admin gate. Only this promotes a proposal to live.

    Approving also rebuilds the wiki/social graph, because the graph asserts
    relationships and must not claim anything a human has not signed off.
    """
    if table not in ("opportunities", "stories"):
        sys.exit("table must be opportunities or stories")
    db = sqlite3.connect(vault / "index.db")
    where, args = ("1=1", []) if ident == "all" else ("id = ?", [ident])
    if action == "approve":
        cur = db.execute(
            f"""UPDATE {table} SET status='open',
                approved_at=datetime('now'), approved_by=?
                WHERE status='proposed' AND {where}""", [who] + args)
    else:
        cur = db.execute(
            f"""UPDATE {table} SET status='killed', rejected_reason=?
                WHERE status='proposed' AND {where}""", [reason or "rejected"] + args)
    db.commit()
    n = cur.rowcount
    db.close()
    print(f"{action}{'d' if action.endswith('e') else 'ed'} {n} {table} row(s)")
    if action == "approve" and n:
        print("  now live in v_opportunities / v_stories, and in the graph at /graph")
        # No rebuild step: the graph is a SQL VIEW over the same tables, so it
        # reflects the approval the moment the row's status changes. The old
        # markdown graph needed regenerating; a view does not.
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--rebuild", action="store_true")
    r = sub.add_parser("review")
    r.add_argument("status_id")
    r.add_argument("decision", choices=["keep", "reject", "later"])
    r.add_argument("--relevance", type=int, choices=[1, 2, 3, 4, 5])
    r.add_argument("--reason", default="")
    o = sub.add_parser("opportunity", help="write one back (JSON on stdin)")
    st = sub.add_parser("story", help="write one back (JSON on stdin)")
    ap_ = sub.add_parser("approve", help="promote proposals to live (admin gate)")
    ap_.add_argument("table", choices=["opportunities", "stories"])
    ap_.add_argument("id", help="row id, or 'all'")
    ap_.add_argument("--by", default="admin")
    rj = sub.add_parser("reject", help="kill a proposal")
    rj.add_argument("table", choices=["opportunities", "stories"])
    rj.add_argument("id")
    rj.add_argument("--reason", default="")
    s = sub.add_parser("stats")
    for p in (b, r, s, o, st, ap_, rj):
        p.add_argument("--vault", default=str(LIB.parent / "vault"))
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()

    if a.cmd == "build":
        print(json.dumps(build(vault, a.rebuild), indent=1))
        print(f"\ndatasette {vault/'index.db'} --open")
        return 0
    if a.cmd == "review":
        return review(vault, a.status_id, a.decision, a.relevance, a.reason)
    if a.cmd in ("approve", "reject"):
        return decide(vault, a.table, a.id, a.cmd, getattr(a, "by", "admin"),
                      getattr(a, "reason", ""))
    if a.cmd in ("opportunity", "story"):
        payload = json.load(sys.stdin)
        fn = {"opportunity": add_opportunity, "story": add_story,
              }[a.cmd]
        for row in (payload if isinstance(payload, list) else [payload]):
            fn(vault, **row)
        return 0

    db = sqlite3.connect(vault / "index.db")
    for q, label in [("SELECT count(*) FROM posts", "posts"),
                     ("SELECT count(*) FROM stories", "stories"),
                     ("SELECT count(*) FROM v_proposed", "AWAITING REVIEW"),
                     ("SELECT count(*) FROM opportunities WHERE status='open'",
                      "approved opportunities"),
                     ("SELECT count(*) FROM review WHERE decision='keep'", "kept"),
                     ("SELECT count(*) FROM v_unreviewed", "unreviewed"),
                     ("SELECT count(*) FROM v_promote", "ready to promote")]:
        print(f"  {label:<18} {db.execute(q).fetchone()[0]}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
