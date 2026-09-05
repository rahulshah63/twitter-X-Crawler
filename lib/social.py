#!/usr/bin/env python3
"""Build the social-graph layer of the wiki from the vault ledger.

The per-post notes are the sources layer. This is the layer above: who the
accounts are, what they cover, who they point at, and — the part that actually
compounds — how often their posts survive the rubric.

    python build_social_graph.py --vault ./alpha-vault

Reads:  posts.jsonl (kept notes), rejected.jsonl, accounts.seed.yaml (optional)
Writes: wiki/social-graph.md, wiki/accounts/<handle>.md, wiki/index.md rows
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

# Credibility is earned from the reject log, not asserted. An account needs a
# minimum sample before the keep-rate means anything.
MIN_SAMPLE = 4


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def slug(handle: str) -> str:
    return handle.lstrip("@").lower()


def grade(keep_rate: float | None, n: int) -> str:
    if n < MIN_SAMPLE or keep_rate is None:
        return "untested"
    if keep_rate >= 0.6:
        return "high"
    if keep_rate >= 0.3:
        return "medium"
    return "low"


def build(vault: Path) -> None:
    kept = load_jsonl(vault / "posts.jsonl")
    rejected = load_jsonl(vault / "rejected.jsonl")

    seed = {}
    seed_path = vault / "accounts.seed.yaml"
    if seed_path.exists() and yaml:
        seed = {slug(k): v for k, v in (yaml.safe_load(seed_path.read_text()) or {}).items()}

    accounts: dict[str, dict] = defaultdict(lambda: {
        "handle": None, "display_name": None, "verified": False,
        "kept": 0, "rejected": 0, "signals": Counter(), "domains": Counter(),
        "confidence_mix": Counter(), "notes": [], "first_seen": None, "last_seen": None,
    })

    # edges between accounts, and account -> subject affiliations
    edges: Counter = Counter()          # (src, dst, kind) -> weight
    affiliations: Counter = Counter()   # (handle, entity, bucket) -> weight

    for p in kept:
        h = slug(p["handle"])
        a = accounts[h]
        a["handle"] = p["handle"]
        a["display_name"] = a["display_name"] or p.get("display_name")
        a["verified"] = a["verified"] or bool(p.get("verified"))
        a["kept"] += 1
        a["signals"].update(p.get("signal_type") or [])
        a["confidence_mix"][p.get("confidence", "?")] += 1
        a["notes"].append((p.get("posted_at") or "", p["summary"], p["note"]))
        for ts in (p.get("posted_at"),):
            if ts:
                a["first_seen"] = min(a["first_seen"] or ts, ts)
                a["last_seen"] = max(a["last_seen"] or ts, ts)

        ent = p.get("entities") or {}
        for bucket in ("protocols", "orgs", "chains", "tokens"):
            for e in ent.get(bucket) or []:
                a["domains"][e] += 1
                affiliations[(h, e, bucket)] += 1

        if p.get("quoted_handle"):
            edges[(h, slug(p["quoted_handle"]), "amplifies")] += 1
        for m in p.get("mentions") or []:
            if slug(m) != h:
                edges[(h, slug(m), "mentions")] += 1

    for r in rejected:
        h = slug(r.get("handle") or "@unknown")
        accounts[h]["handle"] = accounts[h]["handle"] or r.get("handle")
        accounts[h]["rejected"] += 1

    # ---- derive stats -----------------------------------------------------
    for h, a in accounts.items():
        n = a["kept"] + a["rejected"]
        a["sample"] = n
        a["keep_rate"] = (a["kept"] / n) if n else None
        a["credibility"] = seed.get(h, {}).get("credibility") or grade(a["keep_rate"], n)
        a["seed"] = seed.get(h, {})

    ranked = sorted(accounts.items(),
                    key=lambda kv: (-(kv[1]["keep_rate"] or 0), -kv[1]["kept"]))

    # Accounts our tracked accounts point at, that we have never captured.
    # Weight each inbound pointer by the credibility of whoever pointed.
    CRED_W = {"high": 3, "medium": 2, "low": 0, "untested": 1}
    discovered: dict[str, dict] = defaultdict(
        lambda: {"weight": 0, "from": Counter(), "kinds": Counter()})
    for (src, dst, kind), w in edges.items():
        if dst in accounts and (accounts[dst]["kept"] or accounts[dst]["rejected"]):
            continue                     # already tracked
        d = discovered[dst]
        d["weight"] += w * CRED_W.get(accounts.get(src, {}).get("credibility", "untested"), 1)
        d["from"][src] += w
        d["kinds"][kind] += w
    discovered_ranked = sorted(discovered.items(), key=lambda kv: -kv[1]["weight"])

    wiki = vault / "wiki"
    (wiki / "accounts").mkdir(parents=True, exist_ok=True)

    # ---- account pages ----------------------------------------------------
    for h, a in accounts.items():
        if not a["kept"] and not a["rejected"]:
            continue
        lines = [
            "---",
            f"type: account",
            f"handle: {a['handle']}",
            f"display_name: {json.dumps(a['display_name'] or '')}",
            f"verified: {str(a['verified']).lower()}",
            f"credibility: {a['credibility']}",
            f"posts_kept: {a['kept']}",
            f"posts_rejected: {a['rejected']}",
            f"keep_rate: {round(a['keep_rate'], 2) if a['keep_rate'] is not None else 'null'}",
            f"first_seen: {a['first_seen'] or 'null'}",
            f"last_seen: {a['last_seen'] or 'null'}",
            f"covers: [{', '.join(sorted(d for d, _ in a['domains'].most_common(8)))}]",
            f"updated: {datetime.now(timezone.utc).date().isoformat()}",
            "---",
            "",
            f"# {a['handle']}" + (f" — {a['display_name']}" if a['display_name'] else ""),
            "",
            f"**Credibility: {a['credibility']}** "
            f"({a['kept']} kept / {a['sample']} captured"
            + (f", {a['keep_rate']:.0%} keep rate" if a["keep_rate"] is not None else "")
            + ")." + ("" if a["sample"] >= MIN_SAMPLE else
                      f" Sample below {MIN_SAMPLE} — treat as untested."),
            "",
        ]
        if a["seed"].get("note"):
            lines += ["## Who they are", "", a["seed"]["note"], ""]
        if a["signals"]:
            lines += ["## Signal mix", "",
                      "| Signal | Count |", "|---|---|"]
            lines += [f"| {s} | {c} |" for s, c in a["signals"].most_common()]
            lines.append("")
        if a["domains"]:
            lines += ["## Covers", "",
                      ", ".join(f"[[{d}]] ({c})" for d, c in a["domains"].most_common(12)), ""]
        out = [(s, t, n) for s, t, n in edges.items() if s[0] == h] if False else \
              [(dst, kind, w) for (src, dst, kind), w in edges.items() if src == h]
        if out:
            lines += ["## Points at", "", "| Account | Kind | Times |", "|---|---|---|"]
            lines += [f"| [[@{d}]] | {k} | {w} |" for d, k, w in
                      sorted(out, key=lambda x: -x[2])]
            lines.append("")
        inb = [(src, kind, w) for (src, dst, kind), w in edges.items() if dst == h]
        if inb:
            lines += ["## Pointed at by", "", "| Account | Kind | Times |", "|---|---|---|"]
            lines += [f"| [[@{s}]] | {k} | {w} |" for s, k, w in
                      sorted(inb, key=lambda x: -x[2])]
            lines.append("")
        if a["notes"]:
            lines += ["## Captured posts", ""]
            lines += [f"- `{ts[:10]}` [{summ}](../../{note})"
                      for ts, summ, note in sorted(a["notes"], reverse=True)]
            lines.append("")
        (wiki / "accounts" / f"{h}.md").write_text("\n".join(lines))

    # ---- the map ----------------------------------------------------------
    m = ["---", "type: map", "title: Social graph",
         f"accounts: {len(accounts)}", f"edges: {len(edges)}",
         f"updated: {datetime.now(timezone.utc).date().isoformat()}", "---", "",
         "# Social graph", "",
         "Accounts observed in the feed, sized by how often their posts survive the",
         "rubric. Credibility is *earned* — it comes from the keep rate against the",
         "reject log, not from follower count or a checkmark.", "",
         "```mermaid", "graph LR"]

    shown = [h for h, a in ranked if a["kept"] or a["rejected"]]
    for h in shown:
        a = accounts[h]
        label = f"{a['handle']}<br/>{a['kept']}/{a['sample']}"
        m.append(f'    {h.replace("-", "_")}["{label}"]:::{a["credibility"]}')
    for h, _ in discovered_ranked:
        m.append(f'    {h.replace("-", "_")}["@{h}<br/><i>untracked</i>"]:::discovered')
    for (src, dst, kind), w in sorted(edges.items(), key=lambda kv: -kv[1]):
        if src in shown and (dst in shown or dst in discovered):
            arrow = "==>" if kind == "amplifies" else "-->"
            m.append(f'    {src.replace("-", "_")} {arrow}|{kind} x{w}| {dst.replace("-", "_")}')
    # subject nodes: what the cluster is actually about
    top_subjects = Counter()
    for (h, e, bucket), w in affiliations.items():
        top_subjects[e] += w
    for e, _ in top_subjects.most_common(6):
        node = "S_" + "".join(c if c.isalnum() else "_" for c in e)
        m.append(f'    {node}(["{e}"]):::subject')
        for (h, ent, bucket), w in affiliations.items():
            if ent == e and h in shown:
                m.append(f'    {h.replace("-", "_")} -.->|covers| {node}')
    m += [
        "    classDef high fill:#0b5d3b,stroke:#0f8a58,color:#fff",
        "    classDef medium fill:#7a5c00,stroke:#c69200,color:#fff",
        "    classDef low fill:#5d1f1f,stroke:#a33,color:#fff",
        "    classDef untested fill:#333,stroke:#666,color:#ccc",
        "    classDef subject fill:#1f3a5d,stroke:#3d7ab8,color:#fff",
        "    classDef discovered fill:#2a2a3d,stroke:#8a7ac8,color:#ccc,"
        "stroke-dasharray: 5 3",
        "```", "",
        "## Accounts by keep rate", "",
        "| Account | Cred | Kept | Captured | Keep rate | Covers |",
        "|---|---|---|---|---|---|",
    ]
    for h, a in ranked:
        if not (a["kept"] or a["rejected"]):
            continue
        kr = f"{a['keep_rate']:.0%}" if a["keep_rate"] is not None else "—"
        m.append(f"| [[@{h}]] | {a['credibility']} | {a['kept']} | {a['sample']} | {kr} | "
                 f"{', '.join(d for d, _ in a['domains'].most_common(3)) or '—'} |")

    if discovered_ranked:
        m += ["", "## Discovered accounts", "",
              "Pointed at by accounts already tracked, but never captured — these are",
              "source-list expansion candidates. Weight counts inbound pointers scaled by",
              "the credibility of whoever pointed, so a mention from a high-band account",
              "counts for more than three from an untested one.", "",
              "| Account | Weight | Pointed at by | Kinds |", "|---|---|---|---|"]
        for h, d in discovered_ranked:
            src = ", ".join(f"@{s}" for s, _ in d["from"].most_common(3))
            kinds = ", ".join(f"{k} x{v}" for k, v in d["kinds"].most_common())
            m.append(f"| @{h} | {d['weight']} | {src} | {kinds} |")

    m += ["", "## Reading this", "",
          "- **Green** accounts have earned it over a real sample — read them first.",
          "- **Grey** are untested: fewer than "
          f"{MIN_SAMPLE} captures, so the keep rate is noise.",
          "- **Red** accounts post a lot that scores well and survives nothing. Candidates",
          "  for a source-list cull, or for raising `--min-score` on their posts.",
          "- Thick `amplifies` edges show who is recycling whom. A cluster that only",
          "  points inward is an echo, not independent confirmation — treat two posts",
          "  from a tight cluster as one source.", ""]

    (wiki / "social-graph.md").write_text("\n".join(m))
    print(f"wrote {wiki/'social-graph.md'}  ({len(shown)} tracked, "
          f"{len(discovered_ranked)} discovered, {len(edges)} edges)")
    print(f"wrote {len(list((wiki/'accounts').glob('*.md')))} account pages")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="./alpha-vault")
    args = ap.parse_args()
    build(Path(args.vault).expanduser())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
