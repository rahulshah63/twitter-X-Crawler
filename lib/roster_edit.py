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
import os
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

# Adding an account is NOT refused for being the Nth. It used to be, at 40, and
# that was the wrong shape of guard: roster size is independent of session
# capacity, which is managed by adding sessions, so a hard ceiling here blocked
# a legitimate edit to protect a number the operator can simply raise.
#
# What is real is the coverage cost, so an add is COSTED instead of blocked:
#
#     revisit interval = roster / (accounts_per_run x runs_per_hour)
#
# and that has to stay inside the capture window or a post can be published and
# age out of view between two visits — silently, with the run still exiting 0
# and still reporting "no new posts". `advice()` computes it and every caller
# prints it. Past ADVISE_AT, the message says to raise WINDOW_HOURS.
#
# The window is WINDOW_HOURS in the environment, NOT `defaults.window_hours` in
# the yaml — that key is inert. See config/accounts.yaml.
#
# The authority on what is ACTUALLY happening is neither of these numbers: it is
# the observed revisit interval on every Telegram card (hwm.coverage), which
# reflects failures and starvation that this arithmetic cannot see.
ADVISE_AT = 40                 # where the default 3h window starts to bind
VISITS_PER_HOUR = 24           # SLICE(4) x runs_per_hour(6); see run_capture.sh

# THE POLICY, set 2026-09-09: no session carries more than this, and total
# capacity never falls below the roster — so growth is absorbed by adding
# sessions, never by overloading one or by quietly dropping accounts.
#
# 40 at cadence 2.0h is 480 page loads/day on that login, under the 576/day one
# session was doing before the pool. Raising it is not the way to fit a bigger
# roster; `ceil(roster / 40)` sessions is.
SESSION_CAP = 40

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
    out.update(advice(n))
    return out


def _cadence_h(path: Path = YAML) -> float | None:
    """The cadence the accounts ACTUALLY carry.

    Per-account `cadence_h` wins over `defaults:` in both cycle.py and
    timeline_capture.py, so reading the defaults line would describe a value
    nothing uses. Take the most common per-account value and fall back to
    defaults only when there are no account blocks yet.
    """
    try:
        text = path.read_text()
    except OSError:
        return None
    vals = [float(m) for m in re.findall(r"^    cadence_h:\s*([\d.]+)", text, re.M)]
    if vals:
        return max(set(vals), key=vals.count)
    m = re.search(r"^  cadence_h:\s*([\d.]+)", text, re.M)
    return float(m.group(1)) if m else None


def _pool(cfg: Path | None = None) -> list[tuple[str, int]] | None:
    """[(session, max_accounts)] if a pool is configured here, else None.

    Regex, not PyYAML, for the same reason `load` is: this module runs inside
    the API process AND from a plain python3 that may not have yaml, and an
    advisory must never be the thing that breaks a roster edit.
    """
    cfg = cfg or (ROOT / "config" / "sessions.yaml")
    try:
        text = cfg.read_text()
    except OSError:
        return None
    m = re.search(r"^defaults:.*?^(?=\S)", text, re.M | re.S)
    dflt = SESSION_CAP
    if m:
        d = re.search(r"^  max_accounts:\s*(\d+)", m.group(0), re.M)
        if d:
            dflt = int(d.group(1))
    body = text[text.index("sessions:"):] if "sessions:" in text else ""
    blocks = re.split(r"^  - name:", body, flags=re.M)[1:]
    out = []
    for b in blocks:
        name = b.split("\n", 1)[0].strip().strip('"')
        if re.search(r"^    enabled:\s*false", b, re.M):
            continue
        c = re.search(r"^    max_accounts:\s*(\d+)", b, re.M)
        out.append((name, int(c.group(1)) if c else dflt))
    return out or None


def advice(n: int) -> dict:
    """The cost of a roster of `n`, as data the caller can print.

    Never a refusal — the operator may grow the roster; they may not be
    surprised by it. WHICH cost depends on how capture is running, and the two
    models have different bottlenecks:

    * **single session** — the timer takes a fixed SLICE of the most-overdue
      accounts, so revisit is `roster / 24 per hour` and grows with the roster.
      The risk is revisit outgrowing the capture window and posts ageing out.
    * **pooled** — a cycle takes everything overdue against `cadence_h`, so
      revisit is FLAT at cadence no matter how big the roster gets. Growth
      instead costs per-session load, and overflow past total capacity is
      simply not visited. Reporting `roster / 24` here would name a number
      nothing computes and send the reader to WINDOW_HOURS, the wrong knob.
    """
    pool = _pool()
    if not pool:
        return _advice_single(n)

    cadence = _cadence_h() or 2.0
    caps = dict(pool)
    capacity = sum(caps.values())
    per_day = {s: round(c * 24 / cadence) for s, c in caps.items()}
    need = -(-n // SESSION_CAP)              # ceil, at the policy cap
    out = {"mode": "pool", "sessions": len(pool), "capacity": capacity,
           "cadence_h": cadence, "revisit_h": cadence,
           "loads_per_day": per_day, "sessions_needed": need}

    if n > capacity:
        out["warning"] = (
            f"{n} accounts against capacity {capacity} "
            f"({', '.join(f'{s}:{c}' for s, c in sorted(caps.items()))}) — "
            f"{n - capacity} would NOT be visited at all. Revisit stays "
            f"{cadence:g}h; this is a capacity problem, not a window one. "
            f"{n} accounts needs {need} session(s) at the {SESSION_CAP}-account "
            f"cap. Add a session (skills/alpha-session), or raise a cap only if "
            f"its loads/day stays in range.")
    elif any(v > SESSION_CAP for v in caps.values()):
        over = {s: c for s, c in caps.items() if c > SESSION_CAP}
        out["warning"] = (
            f"over the {SESSION_CAP}-account policy cap: "
            f"{', '.join(f'{s}={c} ({per_day[s]} loads/day)' for s, c in over.items())}"
            f". Split across {need} session(s) instead.")
    elif n > capacity * 0.85:
        out["warning"] = (
            f"{n} accounts against capacity {capacity} — {capacity - n} slot(s) "
            f"left, and a quarantined session would drop below the roster. "
            f"Plan the next session before the next few additions.")
    return out


def _advice_single(n: int) -> dict:
    revisit = n / VISITS_PER_HOUR
    try:
        window = float(os.environ.get("WINDOW_HOURS") or 0) or None
    except ValueError:
        window = None
    out = {"mode": "single", "revisit_h": round(revisit, 2), "window_h": window}
    if window and revisit >= window:
        out["warning"] = (
            f"{n} accounts is a ~{revisit:.1f}h revisit against a {window:g}h "
            f"window — a post can now be published and age out of view between "
            f"two visits. Raise WINDOW_HOURS in /etc/alpha/alpha.env, or add a "
            f"session so more accounts are visited per hour.")
    elif window and revisit > window * 0.7:
        out["warning"] = (
            f"{n} accounts is a ~{revisit:.1f}h revisit against a {window:g}h "
            f"window — {window - revisit:.1f}h of margin left. Plan to raise "
            f"WINDOW_HOURS before the next few additions.")
    elif not window and n > ADVISE_AT:
        out["warning"] = (
            f"{n} accounts is a ~{revisit:.1f}h revisit. WINDOW_HOURS is not "
            f"set in this environment, so check it on the server: the revisit "
            f"has to stay inside the capture window.")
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
    out = {"op": "remove", "handle": block.group(1), "count": n}
    out.update(advice(n))
    return out


def apply(op: str, **kw) -> dict:
    """One entry point for the API, so the route stays a dispatch and nothing
    else. `op` is validated here rather than in the handler."""
    if op == "add":
        return add(kw["handle"], kw.get("lane") or "", path=Path(kw.get("path") or YAML),
                   force=bool(kw.get("force")), verify=kw.get("verify", True))
    if op == "remove":
        return remove(kw["handle"], path=Path(kw.get("path") or YAML))
    raise RosterError(f"unknown op {op!r} — add or remove")


def _cost(r: dict) -> str:
    """One line naming the model, so nobody reads a pooled roster through the
    single-session formula."""
    if r.get("mode") == "pool":
        loads = ", ".join(f"{s} {v}/day" for s, v in sorted(r["loads_per_day"].items()))
        return (f"({r['count']} accounts / capacity {r['capacity']} across "
                f"{r['sessions']} session(s), revisit {r['revisit_h']:g}h — {loads})")
    return f"({r['count']} accounts, ~{r['revisit_h']:g}h revisit)"


def _warn(r: dict) -> None:
    """To stderr, so a script piping stdout still shows the operator the cost."""
    if r.get("warning"):
        print(f"roster: WARNING — {r['warning']}", file=sys.stderr)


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
            print(f"{path.name}: +@{r['handle']} [{r['lane']}]  {_cost(r)}"
                  + (f"  x.com: {r['check']}" if r.get("check") else ""))
            _warn(r)
        elif a.cmd == "remove":
            r = remove(a.handle, path=path)
            print(f"{path.name}: -@{r['handle']}  {_cost(r)}")
            _warn(r)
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
