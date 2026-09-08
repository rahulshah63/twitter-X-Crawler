#!/usr/bin/env python3
"""Add or remove a capture account in config/accounts.yaml. ONE copy.

`config/accounts.yaml` is the only file the crawler reads, so a roster change is
a yaml edit — and there are now two ways to ask for one:

  * `scripts/roster.sh`, over ssh, for whoever holds the key;
  * `POST /roster` on the write API, for whoever does not.

Both go through this module. Two copies of a yaml editor would drift, and the
drift would be invisible: a roster edit produces no error when it goes wrong,
just an account that quietly is not crawled. Same reason `lib/extract.js` is
the only extractor.

    python roster_edit.py list
    python roster_edit.py add <handle> --lane yield
    python roster_edit.py remove <handle>
    python roster_edit.py check <handle>...

This does NOT touch `CURATED` in select_accounts.py. That is the generator's
source list; `alpha follows select -o config/accounts.yaml` rebuilds this file
from it and drops anything added here. Nothing runs that on a timer, so an
account added here is crawled until a human regenerates — at which point it
disappears with no error. Permanent choices belong in CURATED as well.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
YAML = ROOT / "config" / "accounts.yaml"

# The five signal lanes, matching CURATED's keys in select_accounts.py — the
# label is carried into the yaml as `signal_type` and read by the ranking.
LANES = ("yield", "exploit", "deployment", "technical", "narrative")

# Past ~40 the revisit interval (roster / 24 visits an hour) closes on
# window_hours and posts fall out of the window before we look. Load does NOT
# rise with roster size — it is accounts_per_run x runs_per_hour — so the cost
# of going bigger is coverage, not rate limiting, and the fix is to raise
# window_hours to 6 FIRST.
SOFT_CAP = 40

HANDLE_RE = re.compile(r"[A-Za-z0-9_]{1,15}")
BLOCK_RE = re.compile(r"^  - handle: (\S+)\n(?:    .*\n)*", re.M)
COUNT_RE = re.compile(r"^# \d+ accounts \(\d+ curated\)$", re.M)
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"


class RosterError(Exception):
    """A client error: a bad handle, a duplicate, a full roster."""


def handles(text: str) -> list[str]:
    return BLOCK_RE.findall(text)


def load(path: Path = YAML) -> list[dict]:
    """The roster as rows, in file order. Deliberately regex, not a yaml parse:
    this module must run inside the API process, which has PyYAML, and from a
    plain `python3` that may not."""
    out = []
    for b in BLOCK_RE.finditer(path.read_text()):
        row = {"handle": b.group(1)}
        for k, v in re.findall(r"^    (\w+): (.*)$", b.group(0), re.M):
            row[k] = v.strip("[]") if k == "signal_type" else v
        out.append(row)
    return out


def check(handle: str, timeout: int = 20) -> dict:
    """Does x.com serve a profile for this handle?

    404 is the one failure this can see, and it is the one that has actually
    bitten: of 28 candidates checked by hand, 3 were wrong — `@ethena_labs`
    does not exist, `@sparkdotfi` is really `@sparkprotocol`, `@hyperliquidx`
    is `@HyperliquidX`. It CANNOT see suspended, protected or dormant, and it
    is not logged in, so a 200 means "the handle resolves", never "worth a
    slot". Measured from both a laptop and the capture host: @0xKarim 200,
    @ethena_labs 404.
    """
    handle = handle.lstrip("@")
    req = urllib.request.Request(f"https://x.com/{handle}", method="GET",
                                 headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {"handle": handle, "status": r.status, "verdict": "EXISTS"}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"handle": handle, "status": 404, "verdict": "NOT_FOUND"}
        return {"handle": handle, "status": e.code, "verdict": "UNKNOWN"}
    except Exception as e:                       # DNS, TLS, timeout
        return {"handle": handle, "status": None, "verdict": "UNKNOWN",
                "detail": str(e)[:200]}


def add(handle: str, lane: str, *, path: Path = YAML, force: bool = False,
        verify: bool = True) -> dict:
    handle = handle.lstrip("@")
    if not HANDLE_RE.fullmatch(handle):
        raise RosterError(f"{handle!r} is not a valid X handle")
    if lane not in LANES:
        raise RosterError(f"unknown lane {lane!r} — one of: {' '.join(LANES)}")

    text = path.read_text()
    have = handles(text)
    if handle.lower() in (h.lower() for h in have):
        raise RosterError(f"@{handle} is already in the roster")
    if len(have) + 1 > SOFT_CAP and not force:
        raise RosterError(
            f"this would make {len(have) + 1} accounts, past the ~{SOFT_CAP} "
            f"ceiling at window_hours=3. Revisit interval is roster/24 per hour "
            f"and has to stay inside the window, so raise window_hours to 6 in "
            f"the yaml defaults first, then retry with force.")

    checked = None
    if verify:
        checked = check(handle)
        if checked["verdict"] == "NOT_FOUND" and not force:
            raise RosterError(
                f"x.com returns 404 for @{handle} — it does not exist. A dead "
                f"handle holds a rotation slot forever and reports kept=0, "
                f"which looks exactly like a merely quiet account.")

    entry = (f"  - handle: {handle}\n    tier: 1\n"
             f"    cadence_h: 0.8\n    signal_type: [{lane}]\n")
    # The generator emits tier 1 sorted case-insensitively by handle. Insert in
    # that same order, so this file stays comparable with what
    # `alpha follows select` would produce and a diff shows one added block.
    blocks = list(BLOCK_RE.finditer(text))
    at = next((b.start() for b in blocks if b.group(1).lower() > handle.lower()),
              blocks[-1].end())
    n = len(have) + 1
    text = COUNT_RE.sub(f"# {n} accounts ({n} curated)",
                        text[:at] + entry + text[at:], count=1)
    path.write_text(text)
    out = {"op": "add", "handle": handle, "lane": lane, "count": n}
    if checked:
        out["check"] = checked["verdict"]
    return out


def remove(handle: str, *, path: Path = YAML) -> dict:
    handle = handle.lstrip("@")
    text = path.read_text()
    have = handles(text)
    block = next((b for b in BLOCK_RE.finditer(text)
                  if b.group(1).lower() == handle.lower()), None)
    if not block:
        raise RosterError(f"@{handle} is not in the roster")
    n = len(have) - 1
    text = COUNT_RE.sub(f"# {n} accounts ({n} curated)",
                        text[:block.start()] + text[block.end():], count=1)
    path.write_text(text)
    return {"op": "remove", "handle": block.group(1), "count": n}


def apply(op: str, **kw) -> dict:
    """One entry point for the API, so the route stays a dispatch and nothing
    else. `op` is validated here rather than in the handler."""
    if op == "add":
        return add(kw["handle"], kw.get("lane") or "", path=Path(kw.get("path") or YAML),
                   force=bool(kw.get("force")), verify=kw.get("verify", True))
    if op == "remove":
        return remove(kw["handle"], path=Path(kw.get("path") or YAML))
    raise RosterError(f"unknown op {op!r} — add or remove")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--path", default=str(YAML))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add");    p.add_argument("handle"); \
        p.add_argument("--lane", required=True, choices=LANES); \
        p.add_argument("--force", action="store_true"); \
        p.add_argument("--no-verify", action="store_true")
    p = sub.add_parser("remove"); p.add_argument("handle")
    p = sub.add_parser("list");   p.add_argument("--json", action="store_true")
    p = sub.add_parser("check");  p.add_argument("handles", nargs="+")
    a = ap.parse_args()
    path = Path(a.path)

    try:
        if a.cmd == "add":
            r = add(a.handle, a.lane, path=path, force=a.force,
                    verify=not a.no_verify)
            print(f"{path.name}: +@{r['handle']} [{r['lane']}]  "
                  f"({r['count']} accounts)"
                  + (f"  x.com: {r['check']}" if r.get("check") else ""))
        elif a.cmd == "remove":
            r = remove(a.handle, path=path)
            print(f"{path.name}: -@{r['handle']}  ({r['count']} accounts)")
        elif a.cmd == "list":
            rows = load(path)
            if a.json:
                print(json.dumps(rows, indent=2))
            else:
                for r in rows:
                    print(f"{r['handle']:<20} {r.get('signal_type','')}")
                print(f"--- {len(rows)} accounts")
        elif a.cmd == "check":
            worst = 0
            for h in a.handles:
                r = check(h)
                print(f"{r['verdict']:<10} @{r['handle']}   http {r['status']}"
                      + (f"   {r['detail']}" if r.get("detail") else ""))
                if r["verdict"] == "NOT_FOUND":
                    worst = 5
            return worst
    except RosterError as e:
        print(f"roster: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
