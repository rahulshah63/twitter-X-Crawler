#!/usr/bin/env python3
"""Write one analyzed post to the vault, and keep the ledgers in sync.

Claude produces the analysis (the judgment part); this script only handles the
mechanical write so that every note comes out with identical structure. Feed it
a JSON object on stdin that merges the captured candidate with the analysis
fields from references/output-schema.md.

    cat analyzed.json | ./bin/alpha note

**Hand-writing the markdown is the bug this file exists to prevent.** A pass in
September 2026 wrote thirteen notes directly with a heredoc and drifted on the
first try: `actionability: ignore` (not a valid value), no ledger rows, no
relations. All of it would have been caught here in one line.
The rule is: the model emits JSON, this renders it.

Schema v2 adds sub-entities, quantities and the extra label axes. v1 payloads
still render — every v2 block is omitted when its field is absent.
"""

from __future__ import annotations

import argparse
import ast
import fcntl
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vocab  # noqa: E402

REQUIRED = ["status_id", "url", "handle", "signal_type",
            "summary", "abstract", "why_it_matters", "actionability"]

# `text` is required UNLESS the post is image-only. X allows a post that is
# nothing but a picture, and 2 of 284 captured posts are exactly that — a chart
# from @pendle_fi and one from @Tree_of_Alpha. Both have a screenshot, so the
# content is there and the model can read it; but `text` was in REQUIRED and an
# empty string is falsy, so they failed validation and could never be noted.
# Worse, the repair loop retried them: `text` is MECHANICAL, so the model cannot
# supply it and the retries could not succeed. 6 calls, 0 notes.

# `summary` (the H1) and `abstract` (## Summary) are the two fields NO code
# produces — nothing in the pipeline can write them, and the model supplies both.
# So they get the only checks a rule can honestly make: long enough to be a
# sentence, and not a slice of the post. Everything else about their quality is
# the skill's job, because "a claim, not a topic" is not machine-checkable.
MIN_SUMMARY = 40
MIN_ABSTRACT = 120

# The heading and the field now agree. It was "What would falsify this" with a
# field called `falsifiers`; the heading was renamed on 2026-09-07 and the field
# followed on 2026-09-08, because a field name that disagrees with the heading it
# renders is a trap for the next person writing a payload.
UNSPOKEN_HEADING = "Unspoken truth"


# ── scalar rendering ──────────────────────────────────────────────────────

def yaml_scalar(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    # A dict or list renders as JSON, which is a subset of YAML flow syntax —
    # str() on a dict emits Python repr with single quotes and is not parseable.
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    s = str(v)
    # `,[]{}` matter because almost every scalar here sits inside a flow mapping,
    # where an unquoted comma ends the entry. A qualifier reading
    # "asserted by the issuer, not read from a chain" silently truncated once.
    if any(c in s for c in ':#\n",[]{}') or s.strip() != s or s == "":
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


def yaml_inline_map(d: dict) -> str:
    # Empty strings are dropped as well as None: the model fills unknown
    # sub-fields with "", and `chain: ""` reads as a fact about the chain.
    inner = ", ".join(f"{k}: {yaml_scalar(v)}"
                      for k, v in d.items() if v is not None and v != "")
    return "{" + inner + "}"


# ── entity normalisation ──────────────────────────────────────────────────
# Normalisation is the whole game: `Aave`, `aave` and `AAVE protocol` become
# three unconnected nodes and the graph is then useless. The `key` computed here
# is what every join in the note tables uses; `name` is only for display.

def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).strip().lower()).strip("-")


def entity_key(bucket: str, e: dict) -> str:
    if bucket in ("tokens", "stocks"):
        return "$" + str(e.get("symbol") or e.get("name") or "").lstrip("$").upper()
    if bucket == "people":
        n = str(e.get("handle") or e.get("name") or "")
        return n.lower() if n.startswith("@") else _slug(n)
    if bucket == "contracts":
        a = str(e.get("address") or e.get("name") or "")
        if ":" in a:                       # chain-qualified, e.g. ethereum:0xabc
            chain, _, addr = a.partition(":")
            return f"{_slug(chain)}:{addr.lower()}"
        return a.lower()
    return _slug(e.get("name") or "")


def normalize_entities(raw: dict | None) -> dict:
    """Accept v1 (list of strings) or v2 (list of objects). Emit v2 objects."""
    out: dict[str, list[dict]] = {}
    raw = raw or {}
    for bucket in vocab.ENTITY_BUCKETS:
        members = []
        for item in (raw.get(bucket) or []):
            e = dict(item) if isinstance(item, dict) else _bare(bucket, item)
            e.setdefault("role", "mentioned")
            e["key"] = entity_key(bucket, e)
            members.append(e)
        out[bucket] = members
    return out


def _bare(bucket: str, s) -> dict:
    s = str(s)
    if bucket in ("tokens", "stocks"):
        return {"symbol": s if s.startswith("$") else "$" + s}
    if bucket == "contracts":
        return {"address": s}
    if bucket == "people":
        return {"handle": s} if s.startswith("@") else {"name": s}
    return {"name": s}


def entity_display(bucket: str, e: dict) -> str:
    if bucket in ("tokens", "stocks"):
        return e.get("symbol") or e["key"]
    if bucket == "contracts":
        return e.get("address") or e["key"]
    if bucket == "people":
        return e.get("handle") or e.get("name") or e["key"]
    return e.get("name") or e["key"]


def entity_index(ents: dict) -> set[str]:
    """Every string a relation is allowed to point at."""
    keys = set()
    for bucket, members in ents.items():
        for e in members:
            keys.add(e["key"])
            keys.add(entity_display(bucket, e))
    return keys


# ── quantities ────────────────────────────────────────────────────────────

_ALLOWED_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
                  ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow,
                  ast.USub, ast.UAdd)


def safe_eval(expr: str):
    """Evaluate a pure-arithmetic string, or return None if it is prose.

    `derived_from` doubles as provenance: "4.7e6/1.02e9" is re-checked against
    the stated value, "the hypurrscan panel" is recorded and left alone.
    """
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            return None
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            return None
    try:
        return eval(compile(tree, "<derived_from>", "eval"), {"__builtins__": {}}, {})
    except Exception:
        return None


def check_quantities(qs: list[dict]) -> list[str]:
    """Re-derive every arithmetic `derived_from` and fail on a mismatch.

    This is the one place the pipeline can catch a made-up number. A note
    claiming a $0.004608 entry from "4.7e6/1.02e9" either survives division or
    it does not.
    """
    errs = []
    for i, q in enumerate(qs):
        where = f"quantities[{i}] ({q.get('kind')})"
        if q.get("kind") not in vocab.QUANTITY_KIND:
            errs.append(vocab.enum_error(where + ".kind", {q.get("kind")},
                                         vocab.QUANTITY_KIND))
        if q.get("unit") not in vocab.UNIT:
            errs.append(vocab.enum_error(where + ".unit", {q.get("unit")}, vocab.UNIT))
        if q.get("value") is None:
            errs.append(f"{where}: value is required")
            continue
        expr = q.get("derived_from")
        if q.get("stated") is False and not expr:
            errs.append(f"{where}: derived quantity needs derived_from "
                        f"(an expression, or where it was read from)")
        if expr:
            got = safe_eval(str(expr))
            if got is not None:
                want = float(q["value"])
                if want == 0 or abs(got - want) / abs(want) > 0.005:
                    errs.append(f"{where}: derived_from '{expr}' = {got:.10g}, "
                                f"but value = {want:.10g} (>0.5% apart)")
    return errs


def _squash(t: str) -> str:
    return " ".join((t or "").split()).lower()


def check_prose(d: dict) -> list[str]:
    """The two fields no code can generate, held to what a rule can verify.

    A summary that restates the post is the failure mode worth catching: it
    costs a reader exactly as much as reading the post and tells them nothing.
    So the H1 must not be a slice of the text, and both fields must be long
    enough to be a claim rather than a label. Neither check can tell a good
    summary from a bad one — that is why the skill exists.
    """
    errs = []
    s = (d.get("summary") or "").strip()
    a = (d.get("abstract") or "").strip()
    text = _squash(d.get("text"))

    if s and len(s) < MIN_SUMMARY:
        errs.append(f"summary is {len(s)} chars — under {MIN_SUMMARY} it is a "
                    f"topic, not a claim. State what the post means, not what "
                    f"it is about.")
    if s and _squash(s) and _squash(s) in text:
        errs.append("summary is a slice of the post text — it must be a claim "
                    "ABOUT the post, not a quote from it.")
    if a and len(a) < MIN_ABSTRACT:
        errs.append(f"abstract is {len(a)} chars — under {MIN_ABSTRACT} it "
                    f"cannot carry the note. Two to four sentences.")
    if a and _squash(a) in text:
        errs.append("abstract is a slice of the post text — paraphrasing the "
                    "post is not a summary of the note.")
    return errs


# ── frontmatter ───────────────────────────────────────────────────────────

def build_frontmatter(d: dict, ents: dict) -> str:
    m = d.get("metrics") or {}
    L = []
    add = L.append

    add("---")
    add("# ── identity ──────────────────────────────────────────────")
    add(f"schema: {vocab.SCHEMA_VERSION}")
    add(f"id: x-{d['status_id']}")
    add(f"url: {d['url']}")

    add("")
    add("# ── provenance ────────────────────────────────────────────")
    add(f"captured_at: {d.get('captured_at') or datetime.now(timezone.utc).isoformat()}")
    add(f"posted_at: {yaml_scalar(d.get('posted_at'))}")
    if d.get("run_id"):
        add(f"run_id: {yaml_scalar(d['run_id'])}")
    add("author:")
    add(f"  handle: {yaml_scalar(d['handle'])}")
    add(f"  display_name: {yaml_scalar(d.get('display_name'))}")
    add(f"  verified: {yaml_scalar(bool(d.get('verified')))}")
    if d.get("account_type"):
        add(f"  account_type: {yaml_scalar(d['account_type'])}")
    if d.get("first_party") is not None:
        add(f"  first_party: {yaml_scalar(bool(d['first_party']))}")

    add("")
    add("# ── metrics (as captured; engagement_rate is derived) ──────")
    add("metrics:")
    for k in ("replies", "reposts", "likes", "bookmarks", "views"):
        add(f"  {k}: {yaml_scalar(m.get(k))}")
    add(f"  engagement_rate: {yaml_scalar(engagement_rate(m))}")

    add("")
    add("# ── labels (closed vocabularies — lib/vocab.py) ────────────")
    add(f"signal_type: {yaml_list(d.get('signal_type'))}")
    # Note-level confidence was removed on 2026-09-09 (it measured inverted
    # against human review). Historical notes still carry it, so render it when
    # present and omit the key entirely when it is not — `.get()` alone would
    # have written `confidence: null` into every new note, which is a field
    # someone would go on to query.
    if d.get("confidence"):
        add(f"confidence: {yaml_scalar(d['confidence'])}")
    add(f"actionability: {yaml_scalar(d['actionability'])}")
    if d.get("stance"):
        add(f"stance: {yaml_scalar(d['stance'])}")
    if d.get("horizon"):
        add(f"horizon: {yaml_scalar(d['horizon'])}")
    if d.get("evidence_basis"):
        add(f"evidence_basis: {yaml_list(d['evidence_basis'])}")
    if d.get("quality_flags"):
        add(f"quality_flags: {yaml_list(d['quality_flags'])}")

    add("")
    add("# ── entities (typed; `key` is what joins) ──────────────────")
    add("entities:")
    for bucket in vocab.ENTITY_BUCKETS:
        members = ents.get(bucket) or []
        if not members:
            add(f"  {bucket}: []")
            continue
        add(f"  {bucket}:")
        for e in members:
            add("    - " + yaml_inline_map(_entity_fields(bucket, e)))

    if d.get("quantities"):
        add("")
        add("# ── quantities (stated:false is re-derived by the writer) ──")
        add("quantities:")
        for q in d["quantities"]:
            add("  - " + yaml_inline_map({
                "kind": q.get("kind"), "value": q.get("value"),
                "unit": q.get("unit"), "of": q.get("of"),
                "stated": q.get("stated", True),
                "derived_from": q.get("derived_from"),
                "as_of": q.get("as_of"),
            }))

    add("")
    add("# ── relations (closed predicates; per-edge confidence) ─────")
    add("relations:")
    for r in d.get("relations") or []:
        add("  - " + yaml_inline_map({
            "subject": r["subject"], "predicate": r["predicate"],
            "object": r["object"], "qualifier": r.get("qualifier"),
            "confidence": r.get("confidence"),
        }))

    if d.get("links"):
        add("")
        add("# ── note-to-note links ─────────────────────────────────────")
        add("links:")
        for l in d["links"]:
            add("  - " + yaml_inline_map({"kind": l.get("kind"), "to": l.get("to")}))
    if d.get("cluster"):
        add(f"cluster: {yaml_scalar(d['cluster'])}")

    add("")
    add("# ── trailer ────────────────────────────────────────────────")
    add(f"screenshot: {yaml_scalar(d.get('screenshot_rel') or d.get('screenshot'))}")
    add(f"tags: {yaml_list(d.get('tags'))}")
    add("---")
    return "\n".join(L)


def _entity_fields(bucket: str, e: dict) -> dict:
    common = {"key": e.get("key"), "role": e.get("role")}
    if bucket == "stocks":
        return {"symbol": e.get("key") or e.get("symbol"), "name": e.get("name"),
                "kind": e.get("kind"), "venue": e.get("venue"),
                "wrapper": e.get("wrapper"), **common}
    if bucket == "tokens":
        # Show the canonical ticker, not whatever the model typed. It emitted
        # `symbol: BTC` while the key normalised to `$BTC`, so the note showed
        # two spellings of one entity and a relation naming "BTC" matched the
        # display but not the key.
        return {"symbol": e.get("key") or e.get("symbol"), "name": e.get("name"),
                "kind": e.get("kind"), "chain": e.get("chain"),
                "contract": e.get("contract"), **common}
    if bucket == "protocols":
        return {"name": e.get("name"), "category": e.get("category"),
                "chain": e.get("chain"), **common}
    if bucket == "contracts":
        return {"address": e.get("address"), "kind": e.get("kind"),
                "label": e.get("label"), "chain": e.get("chain"), **common}
    if bucket == "people":
        return {"handle": e.get("handle"), "name": e.get("name"),
                "affiliation": e.get("affiliation"), **common}
    return {"name": e.get("name"), **common}


def engagement_rate(m: dict):
    """The only derived metric a note carries. Deliberately not a score: it is
    one ratio with a stated formula, not a weighted opinion."""
    def num(k):
        v = m.get(k)
        try:
            return float(v) if v not in (None, "") else 0.0
        except (TypeError, ValueError):
            return 0.0
    views = num("views")
    if not views:
        return None
    return round(sum(num(k) for k in ("likes", "reposts", "replies")) / views, 5)


# ── body ──────────────────────────────────────────────────────────────────

def build_body(d: dict) -> str:
    parts = [f"\n# {d['summary']}\n"]
    if d.get("screenshot_rel"):
        parts.append(f"![capture]({d['screenshot_rel']})\n")

    if d.get("abstract"):
        parts.append("## Summary\n")
        parts.append(d["abstract"] + "\n")

    parts.append("## Post\n")
    if (d.get("text") or "").strip():
        parts.append("> " + d["text"].replace("\n", "\n> ") + "\n")
    else:
        # An image-only post. Saying so beats an empty block quote, which reads
        # like the extractor failed.
        parts.append("*No text — this post is the image above.*\n")
    parts.append(f"— [{d['handle']}]({d['url']})\n")

    if d.get("links_out"):
        parts.append("## Referenced sources\n")
        parts.extend(f"- {u}" for u in as_bullets(d["links_out"]))
        parts.append("")

    parts.append("## Why it matters\n")
    parts.append(d["why_it_matters"] + "\n")

    if d.get("verification"):
        parts.append("## How to verify\n")
        parts.extend(f"- {v}" for v in as_bullets(d["verification"]))
        parts.append("")

    if d.get("unspoken_truth"):
        parts.append(f"## {UNSPOKEN_HEADING}\n")
        parts.extend(f"- {f}" for f in as_bullets(d["unspoken_truth"]))
        parts.append("")

    if d.get("follow_ups"):
        parts.append("## Follow-ups\n")
        parts.extend(f"- [ ] {f}" for f in as_bullets(d["follow_ups"]))
        parts.append("")

    return "\n".join(parts)


# ── ledgers ───────────────────────────────────────────────────────────────

def update_index(vault: Path, d: dict, rel_path: Path) -> None:
    """Insert a row at the top of index.md.

    Read-modify-write, so it is serialised on a lock file: two notes written
    concurrently would otherwise each read the same index and one would silently
    drop the other's row.
    """
    index = vault / "index.md"
    header = ("# Alpha vault\n\n"
              "| Posted | Author | Signal | Conf | Act | Note |\n"
              "|---|---|---|---|---|---|\n")
    row = (f"| {(d.get('posted_at') or '')[:16]} "
           f"| {d['handle']} "
           f"| {', '.join(d.get('signal_type') or [])} "
           f"| {d.get('confidence') or '—'} "
           f"| {d['actionability']} "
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


def append_ledger(vault: Path, d: dict, ents: dict, rel_path: Path) -> None:
    """One JSON line per kept note. The note tables build from this rather
    than re-parsing frontmatter out of every markdown file."""
    m = d.get("metrics") or {}
    with (vault / "posts.jsonl").open("a") as fh:
        fh.write(json.dumps({
            "schema": vocab.SCHEMA_VERSION,
            "id": f"x-{d['status_id']}",
            "note": rel_path.as_posix(),
            "url": d["url"],
            "handle": d["handle"],
            "display_name": d.get("display_name"),
            "verified": bool(d.get("verified")),
            "account_type": d.get("account_type"),
            "first_party": d.get("first_party"),
            "posted_at": d.get("posted_at"),
            "captured_at": d.get("captured_at"),
            "run_id": d.get("run_id"),
            "metrics": {k: m.get(k) for k in
                        ("replies", "reposts", "likes", "bookmarks", "views")},
            "engagement_rate": engagement_rate(m),
            "signal_type": d.get("signal_type") or [],
            "confidence": d.get("confidence"),
            "actionability": d["actionability"],
            "stance": d.get("stance"),
            "horizon": d.get("horizon"),
            "evidence_basis": d.get("evidence_basis") or [],
            "quality_flags": d.get("quality_flags") or [],
            "entities": {b: [{"key": e["key"], "display": entity_display(b, e),
                              "role": e.get("role")} for e in ents.get(b) or []]
                         for b in vocab.ENTITY_BUCKETS},
            "quantities": d.get("quantities") or [],
            "links": d.get("links") or [],
            "cluster": d.get("cluster"),
            "mentions": d.get("mentions") or [],
            "quoted_handle": d.get("quoted_handle"),
            "tags": d.get("tags") or [],
            "summary": d["summary"],
            "abstract": d.get("abstract"),
            # The full prose, so the database is the complete record and the
            # markdown is a rendering of it rather than the only copy. A RAG
            # system cannot chunk a file it does not have; before this, three
            # of the five prose sections existed nowhere but on disk.
            "post_text": d.get("text"),
            "why_it_matters": d.get("why_it_matters"),
            "verification": as_bullets(d.get("verification")),
            "unspoken_truth": as_bullets(d.get("unspoken_truth")),
            "follow_ups": as_bullets(d.get("follow_ups")),
            "links_out": as_bullets(d.get("links_out")),
        }) + "\n")


def append_entities(vault: Path, d: dict, ents: dict) -> int:
    """Long-form entity rows. One line per (note, entity) so frequency,
    co-occurrence and per-entity history are a GROUP BY, not a parse."""
    n = 0
    with (vault / "entities.jsonl").open("a") as fh:
        for bucket, members in ents.items():
            for e in members:
                fh.write(json.dumps({
                    "source_id": f"x-{d['status_id']}",
                    "observed_at": d.get("posted_at"),
                    "handle": d["handle"],
                    "type": bucket,
                    "key": e["key"],
                    "display": entity_display(bucket, e),
                    "role": e.get("role"),
                    "attrs": {k: v for k, v in e.items()
                              if k not in ("key", "role") and v is not None},
                }) + "\n")
                n += 1
    return n


def append_quantities(vault: Path, d: dict) -> int:
    qs = d.get("quantities") or []
    if not qs:
        return 0
    with (vault / "quantities.jsonl").open("a") as fh:
        for q in qs:
            fh.write(json.dumps({
                "source_id": f"x-{d['status_id']}",
                "observed_at": d.get("posted_at"),
                "handle": d["handle"],
                "kind": q.get("kind"),
                "value": q.get("value"),
                "unit": q.get("unit"),
                "of": q.get("of"),
                "stated": q.get("stated", True),
                "derived_from": q.get("derived_from"),
                "as_of": q.get("as_of"),
            }) + "\n")
    return len(qs)


def append_relations(vault: Path, d: dict) -> int:
    rels = d.get("relations") or []
    if not rels:
        return 0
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
                "qualifier": r.get("qualifier"),
                "source_id": f"x-{d['status_id']}",
                "source_url": d["url"],
                # No fallback to a note-level confidence: that field is gone
                # for new notes, and inheriting it was how an EDGE silently
                # borrowed a note's certainty instead of stating its own.
                "confidence": r.get("confidence"),
                "observed_at": d.get("posted_at"),
            }) + "\n")
    return len(rels)


# ── validation ────────────────────────────────────────────────────────────

# Fields that are lists but that a model reliably returns as a bare string.
LIST_FIELDS = ("signal_type", "evidence_basis", "quality_flags", "tags")


def coerce_lists(d: dict) -> None:
    """`str -> [str]` for every list-valued label, in place, before validation.

    This is the SAME bug the vault writer already carried once: iterating a
    string yields characters, and `as_bullets` exists because
    `for v in d["verification"]` once rendered one bullet per letter. The label
    validator repeated it — a model returning `signal_type: "marketing"` was
    reported as nine unknown values ['a','e','g','i','k','m','n','r','t'], which
    cost a repair round on EVERY post (measured: 3 of 3, ~30% of the token
    bill) and would have written a nine-element list into the note.
    """
    for k in LIST_FIELDS:
        if isinstance(d.get(k), str):
            d[k] = as_bullets(d[k])


def validate(d: dict, ents: dict) -> list[str]:
    """Everything checkable, checked BEFORE any write.

    The vault is append-only, so a note that fails on its last step leaves a
    .md file and a ledger row behind and the cleanup is manual.
    """
    coerce_lists(d)
    errs = []
    missing = [k for k in REQUIRED if not d.get(k)]
    if missing:
        errs.append(f"missing required fields: {', '.join(missing)}")
    if not (d.get("text") or "").strip() and not (d.get("screenshot")
                                                  or d.get("screenshot_rel")):
        errs.append("post has neither text nor a screenshot — there is nothing "
                    "to analyse")

    errs += check_prose(d)

    def enum1(field, value, valid):
        if value is not None and value not in valid:
            errs.append(vocab.enum_error(field, {value}, valid))

    def enumN(field, values, valid):
        bad = {v for v in (values or []) if v not in valid}
        if bad:
            errs.append(vocab.enum_error(field, bad, valid))

    enum1("confidence", d.get("confidence"), vocab.CONFIDENCE)
    enum1("actionability", d.get("actionability"), vocab.ACTIONABILITY)
    enum1("stance", d.get("stance"), vocab.STANCE)
    enum1("horizon", d.get("horizon"), vocab.HORIZON)
    enum1("account_type", d.get("account_type"), vocab.ACCOUNT_TYPE)
    enumN("signal_type", d.get("signal_type"), vocab.SIGNAL_TYPE)
    enumN("evidence_basis", d.get("evidence_basis"), vocab.EVIDENCE_BASIS)
    enumN("quality_flags", d.get("quality_flags"), vocab.QUALITY_FLAG)

    for bucket, members in ents.items():
        for e in members:
            enum1(f"entities.{bucket}.role", e.get("role"), vocab.ENTITY_ROLE)
            if bucket == "tokens":
                enum1("tokens.kind", e.get("kind"), vocab.TOKEN_KIND)
            if bucket == "stocks":
                enum1("stocks.kind", e.get("kind"), vocab.STOCK_KIND)
            if bucket == "protocols":
                enum1("protocols.category", e.get("category"), vocab.PROTOCOL_CATEGORY)
            if bucket == "contracts":
                enum1("contracts.kind", e.get("kind"), vocab.CONTRACT_KIND)
            if not e.get("key"):
                errs.append(f"entities.{bucket}: an entry has no resolvable name")

    errs += check_quantities(d.get("quantities") or [])

    bad_preds = sorted({r.get("predicate") for r in (d.get("relations") or [])
                        if r.get("predicate") not in vocab.PREDICATES})
    if bad_preds:
        errs.append(vocab.enum_error("relations.predicate", bad_preds, vocab.PREDICATES))

    # Referential integrity: an edge pointing at an entity the note never
    # declared is how a graph fills with orphan nodes that no filter reaches.
    known = entity_index(ents)
    for r in d.get("relations") or []:
        for side in ("subject", "object"):
            v = r.get(side)
            if v and str(v) not in known and not _is_literal(v):
                errs.append(f"relations.{side} '{v}' is not in entities — declare "
                            f"it, or make it a literal (a date, a number, a quoted "
                            f"phrase)")

    enumN("links.kind", [l.get("kind") for l in (d.get("links") or [])],
          vocab.LINK_KIND)
    return errs


def _is_literal(v) -> bool:
    s = str(v)
    return bool(re.fullmatch(r"[\d.,$%+-]+|\d{4}-\d{2}-\d{2}.*", s)) or s.startswith('"')


# ── main ──────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./alpha-vault")
    ap.add_argument("--reject", action="store_true",
                    help="log to rejected.jsonl instead of writing a note; "
                         "requires a 'reject_reason' field")
    ap.add_argument("--dry-run", action="store_true",
                    help="validate and print the note; write nothing")
    ap.add_argument("--batch", action="store_true",
                    help="stdin is a JSON array of payloads; all-or-nothing — "
                         "every one is validated before the first is written")
    args = ap.parse_args()

    payload = json.load(sys.stdin)
    vault = Path(args.vault).expanduser()

    if args.reject:
        return do_reject(vault, payload)

    docs = payload if args.batch else [payload]
    if not isinstance(docs, list):
        sys.exit("--batch expects a JSON array")

    prepared = []
    problems = []
    for i, d in enumerate(docs):
        ents = normalize_entities(d.get("entities"))
        errs = validate(d, ents)
        if errs:
            who = d.get("status_id", f"#{i}")
            problems += [f"[{who}] {e}" for e in errs]
        prepared.append((d, ents))

    if problems:
        sys.exit("validation failed — nothing written:\n  " +
                 "\n  ".join(problems))

    if args.dry_run:
        for d, ents in prepared:
            print(build_frontmatter(d, ents) + build_body(d))
        print(f"# dry-run OK — {len(prepared)} note(s) validated, nothing written",
              file=sys.stderr)
        return 0

    vault.mkdir(parents=True, exist_ok=True)
    for d, ents in prepared:
        write_one(vault, d, ents)
    return 0


def do_reject(vault: Path, d: dict) -> int:
    if not d.get("reject_reason"):
        sys.exit("reject requires a 'reject_reason' — the reject log is what "
                 "makes the bar reviewable, so an empty reason is worthless")
    vault.mkdir(parents=True, exist_ok=True)
    with (vault / "rejected.jsonl").open("a") as fh:
        fh.write(json.dumps({
            "status_id": d.get("status_id"),
            "url": d.get("url"),
            "handle": d.get("handle"),
            "text": (d.get("text") or "")[:280],
            "reject_reason": d["reject_reason"],
        }) + "\n")
    print(f"rejected {d.get('status_id')}: {d['reject_reason']}")
    return 0


def write_one(vault: Path, d: dict, ents: dict) -> None:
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
    note_path.write_text(build_frontmatter(d, ents) + build_body(d))
    rel = note_path.relative_to(vault)

    append_ledger(vault, d, ents, rel)
    n_ent = append_entities(vault, d, ents)
    n_qty = append_quantities(vault, d)
    n_rel = append_relations(vault, d)

    lock = vault / ".index.lock"
    lock.touch(exist_ok=True)
    with lock.open("r+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            update_index(vault, d, rel)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)

    print(f"wrote {note_path}  ({n_ent} entities, {n_qty} quantities, {n_rel} relations)")


if __name__ == "__main__":
    raise SystemExit(main())
