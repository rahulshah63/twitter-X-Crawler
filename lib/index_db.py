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
import sqlite3
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB))
import snowflake  # noqa: E402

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
  score INTEGER, rank REAL, evidence TEXT, categories TEXT,
  usd_magnitude INTEGER, links TEXT, mentions TEXT,
  -- Rendered as an inline <img> by datasette-json-html. Stored on `posts`
  -- rather than only on the views, because the raw table with facets is a
  -- perfectly good way to browse and a bare file path is not viewable.
  shot TEXT
);
CREATE INDEX IF NOT EXISTS ix_posts_handle   ON posts(handle);
CREATE INDEX IF NOT EXISTS ix_posts_posted   ON posts(posted_at);
CREATE INDEX IF NOT EXISTS ix_posts_rank     ON posts(rank DESC);

CREATE TABLE IF NOT EXISTS entities (
  status_id TEXT, bucket TEXT, name TEXT,
  PRIMARY KEY (status_id, bucket, name)
);
CREATE INDEX IF NOT EXISTS ix_ent_name ON entities(name);

CREATE TABLE IF NOT EXISTS relations (
  subject TEXT, predicate TEXT, object TEXT,
  source_id TEXT, source_url TEXT, confidence TEXT, observed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_rel_subject ON relations(subject);
CREATE INDEX IF NOT EXISTS ix_rel_object  ON relations(object);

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
CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
  text, handle, content='posts', content_rowid='rowid'
);
"""

VIEWS = """
DROP VIEW IF EXISTS v_triage;
CREATE VIEW v_triage AS
  SELECT p.status_id, p.handle, p.posted_at, p.rank, p.score, p.evidence,
         p.categories, p.likes, p.views, p.truncated, p.expanded,
         substr(p.text, 1, 240) AS excerpt, p.url,
         p.shot, p.screenshot,
         r.decision, r.relevance, r.reason
  FROM posts p LEFT JOIN review r USING (status_id)
  ORDER BY (r.decision IS NULL) DESC, p.rank DESC;

DROP VIEW IF EXISTS v_unreviewed;
CREATE VIEW v_unreviewed AS
  SELECT * FROM v_triage WHERE decision IS NULL;

DROP VIEW IF EXISTS v_promote;
CREATE VIEW v_promote AS
  SELECT p.* FROM posts p JOIN review r USING (status_id)
  WHERE r.decision = 'keep' AND r.promoted = 0;

DROP VIEW IF EXISTS v_search;
CREATE VIEW v_search AS
  SELECT p.status_id, p.handle, p.posted_at, p.rank, p.categories,
         substr(p.text,1,240) AS excerpt, p.url
  FROM posts_fts f JOIN posts p ON p.rowid = f.rowid;

DROP VIEW IF EXISTS v_accounts;
CREATE VIEW v_accounts AS
  SELECT a.handle, a.tier, a.cadence_h, a.last_ok,
         count(p.status_id) AS captured,
         sum(CASE WHEN r.decision = 'keep' THEN 1 ELSE 0 END) AS kept,
         round(avg(p.rank), 1) AS avg_rank
  FROM accounts a
  LEFT JOIN posts p ON '@' || lower(a.handle) = lower(p.handle)
  LEFT JOIN review r ON r.status_id = p.status_id
  GROUP BY a.handle ORDER BY kept DESC, captured DESC;
"""


def _b(v) -> int | None:
    return None if v is None else int(bool(v))


def upsert_post(cur, p: dict) -> None:
    m = p.get("metrics") or {}
    sid = str(p.get("status_id") or "")
    if not snowflake.is_snowflake(sid):
        return
    cur.execute("""INSERT INTO posts VALUES (
        :status_id,:url,:handle,:display_name,:verified,:posted_at,:captured_at,
        :run_id,:source,:text,:text_len,:truncated,:expanded,:is_repost,:is_quote,
        :is_pinned,:quoted_handle,:has_media,:screenshot,:replies,:reposts,:likes,
        :views,:score,:rank,:evidence,:categories,:usd_magnitude,:links,:mentions,
        :shot)
        ON CONFLICT(status_id) DO UPDATE SET
          text=excluded.text, text_len=excluded.text_len,
          truncated=excluded.truncated, expanded=excluded.expanded,
          score=excluded.score, rank=COALESCE(excluded.rank, posts.rank),
          evidence=COALESCE(excluded.evidence, posts.evidence),
          categories=COALESCE(excluded.categories, posts.categories),
          screenshot=COALESCE(excluded.screenshot, posts.screenshot),
          shot=COALESCE(excluded.shot, posts.shot)""", {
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
        "score": p.get("score"), "rank": p.get("rank"),
        "evidence": p.get("evidence"),
        "categories": ",".join(p.get("categories") or []),
        "usd_magnitude": p.get("usd_magnitude"),
        "links": json.dumps(p.get("links") or []),
        "mentions": json.dumps(p.get("mentions") or []),
        "shot": (json.dumps({"img_src": "/shots/" + p["screenshot"][4:],
                             "width": 300})
                 if p.get("screenshot") else None),
    })
    ent = p.get("entities") or {}
    for bucket, names in ent.items():
        for n in names or []:
            cur.execute("INSERT OR IGNORE INTO entities VALUES (?,?,?)",
                        (sid, bucket, n))


def build(vault: Path, rebuild: bool) -> dict:
    db_path = vault / "index.db"
    if rebuild and db_path.exists():
        # Carry the human decisions across; everything else is derived.
        old = sqlite3.connect(db_path)
        try:
            saved = old.execute("SELECT * FROM review").fetchall()
            cols = [d[0] for d in old.execute("SELECT * FROM review LIMIT 0").description]
        except sqlite3.Error:
            saved, cols = [], []
        old.close()
        db_path.unlink()
    else:
        saved, cols = [], []

    db = sqlite3.connect(db_path)
    db.executescript(SCHEMA)
    cur = db.cursor()
    if saved and cols:
        cur.executemany(f"INSERT OR REPLACE INTO review ({','.join(cols)}) "
                        f"VALUES ({','.join('?' * len(cols))})", saved)

    # Capture writes raw rows; `categories`/`evidence`/`rank` come from the
    # deterministic stages. Run them here so the index is complete no matter
    # which point of the pipeline fed it, and so Datasette can always facet.
    from classify import classify as _classify
    from rank import rank_one as _rank

    n_posts = 0
    for f in sorted(vault.glob("raw/*/candidates*.jsonl")) + \
             sorted(vault.glob("queue*.jsonl")):
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            try:
                p = json.loads(line)
                if "evidence" not in p:
                    p = _classify(p)
                if p.get("rank") is None:
                    p["rank"], _ = _rank(p)
                upsert_post(cur, p)
                n_posts += 1
            except (json.JSONDecodeError, sqlite3.Error, KeyError):
                continue

    rel = vault / "relations.jsonl"
    if rel.exists():
        cur.execute("DELETE FROM relations")
        for line in rel.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                cur.execute("INSERT INTO relations VALUES (?,?,?,?,?,?,?)",
                            (r.get("subject"), r.get("predicate"), r.get("object"),
                             r.get("source_id"), r.get("source_url"),
                             r.get("confidence"), r.get("observed_at")))

    # roster + capture state
    try:
        import yaml
        acc = yaml.safe_load((vault.parent / "config" / "accounts.yaml").read_text())
        import hwm
        st = hwm.load(vault)
        for a in acc.get("accounts") or []:
            h = str(a["handle"]).lstrip("@")
            rec = (st.get("accounts") or {}).get("@" + h.lower(), {})
            cur.execute("""INSERT OR REPLACE INTO accounts
                (handle,tier,cadence_h,signal_type,last_ok,max_status_id)
                VALUES (?,?,?,?,?,?)""",
                        (h, a.get("tier"), a.get("cadence_h"),
                         ",".join(a.get("signal_type") or []),
                         rec.get("last_ok"), rec.get("max_status_id")))
    except Exception:
        pass

    cur.execute("INSERT INTO posts_fts(posts_fts) VALUES('rebuild')")
    db.executescript(VIEWS)
    db.commit()
    stats = {
        "posts": cur.execute("SELECT count(*) FROM posts").fetchone()[0],
        "entities": cur.execute("SELECT count(*) FROM entities").fetchone()[0],
        "relations": cur.execute("SELECT count(*) FROM relations").fetchone()[0],
        "accounts": cur.execute("SELECT count(*) FROM accounts").fetchone()[0],
        "reviewed": cur.execute("SELECT count(*) FROM review").fetchone()[0],
        "rows_read": n_posts,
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
    s = sub.add_parser("stats")
    for p in (b, r, s):
        p.add_argument("--vault", default=str(LIB.parent / "vault"))
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()

    if a.cmd == "build":
        print(json.dumps(build(vault, a.rebuild), indent=1))
        print(f"\ndatasette {vault/'index.db'} --open")
        return 0
    if a.cmd == "review":
        return review(vault, a.status_id, a.decision, a.relevance, a.reason)

    db = sqlite3.connect(vault / "index.db")
    for q, label in [("SELECT count(*) FROM posts", "posts"),
                     ("SELECT count(*) FROM review WHERE decision='keep'", "kept"),
                     ("SELECT count(*) FROM v_unreviewed", "unreviewed"),
                     ("SELECT count(*) FROM v_promote", "ready to promote")]:
        print(f"  {label:<18} {db.execute(q).fetchone()[0]}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
