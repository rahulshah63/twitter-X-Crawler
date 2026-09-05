#!/usr/bin/env python3
"""Session pool — N X accounts, each pinned to its own egress IP.

Why a pool at all: 281 accounts at ~19s each is 88 minutes on one session, so an
hourly cadence cannot finish before the next cycle starts. Ten sessions shard it
to ~28 accounts each, 8.8 min per worker, 15% of the hour.

THE INVARIANT THIS FILE EXISTS TO PROTECT — a session must always appear from
the SAME IP. An account that logs in from Frankfurt at 09:00 and Singapore at
10:00 reads as a stolen credential, and X will challenge it far faster than any
amount of scraping would. So proxy is a property of the session, never of the
run, and a session with no proxy configured is pinned to the host's own IP and
must not be mixed with proxied ones on the same account.

Sharding is a stable hash over the FULL pool, not over healthy sessions only:
rehashing on every failure would move every account to a new viewer at once,
which is itself the anomaly. When a session is unhealthy its accounts spill to
the next healthy one and everything else stays put.

    python sessions.py list   --config ../config/sessions.yaml
    python sessions.py shard  --config ../config/sessions.yaml --accounts ../config/accounts.yaml
"""

from __future__ import annotations

import argparse
import json
import os
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# One session covers at most this many accounts. Not a performance limit — a
# detection one. 20 accounts hourly is ~340 profile loads/day per login with
# active hours, which looks like a person; 50 would be ~850, which does not.
# Scale by adding sessions, never by raising this.
MAX_ACCOUNTS_PER_SESSION = 20


@dataclass
class Session:
    name: str
    storage_state: str                      # path to the exported session JSON
    proxy: dict | None = None               # {server, username?, password?}
    handle: str | None = None               # which X account, for the log
    enabled: bool = True
    max_loads_per_hour: int = 60            # per-session budget, not per-run
    notes: str = ""
    health: dict = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.enabled and Path(self.storage_state).expanduser().exists()


def load_pool(cfg: Path) -> list[Session]:
    if not cfg.exists():
        return []
    raw = yaml.safe_load(cfg.read_text()) or {}
    d = raw.get("defaults") or {}
    out: list[Session] = []
    for row in raw.get("sessions") or []:
        row = dict(row)
        proxy = row.get("proxy")
        if isinstance(proxy, str):
            proxy = {"server": proxy}
        if proxy:
            # Credentials belong in the environment, not in a committed config.
            for k, env in (("username", "ALPHA_PROXY_USER"),
                           ("password", "ALPHA_PROXY_PASS")):
                v = proxy.get(k)
                if isinstance(v, str) and v.startswith("$"):
                    proxy[k] = os.environ.get(v[1:], "")
                elif v is None and os.environ.get(f"{env}_{row['name'].upper()}"):
                    proxy[k] = os.environ[f"{env}_{row['name'].upper()}"]
        out.append(Session(
            name=str(row["name"]),
            storage_state=str(row.get("storage_state")
                              or d.get("storage_state_dir", "./secrets")
                              + f"/{row['name']}.session.json"),
            proxy=proxy,
            handle=row.get("handle"),
            enabled=bool(row.get("enabled", True)),
            max_loads_per_hour=int(row.get("max_loads_per_hour",
                                           d.get("max_loads_per_hour", 60))),
            notes=str(row.get("notes", "")),
        ))
    return out


def health_path(vault: Path) -> Path:
    return vault / "state" / "sessions.json"


def load_health(vault: Path) -> dict:
    p = health_path(vault)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}


def mark(vault: Path, name: str, *, ok: bool, why: str = "", loads: int = 0) -> None:
    """Record a session's outcome. Challenged sessions are disabled until a human
    clears them — retrying a challenged account is how a challenge becomes a ban."""
    import fcntl
    d = vault / "state"
    d.mkdir(parents=True, exist_ok=True)
    lk = d / ".sessions.lock"
    lk.touch(exist_ok=True)
    with lk.open("r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            state = load_health(vault)
            rec = state.setdefault(name, {})
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            rec["loads_total"] = int(rec.get("loads_total") or 0) + loads
            if ok:
                rec.update(last_ok=now, fail_streak=0, last_why="")
                rec.pop("quarantined", None)
            else:
                rec["fail_streak"] = int(rec.get("fail_streak") or 0) + 1
                rec.update(last_fail=now, last_why=why)
                if why == "SESSION_CHALLENGED" or rec["fail_streak"] >= 3:
                    rec["quarantined"] = now
            p = health_path(vault)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
            os.replace(tmp, p)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def usable(pool: list[Session], vault: Path) -> list[Session]:
    h = load_health(vault)
    out = []
    for s in pool:
        s.health = h.get(s.name, {})
        if s.ready and not s.health.get("quarantined"):
            out.append(s)
    return out


def shard(handles: list[str], pool: list[Session], vault: Path
          ) -> dict[str, list[str]]:
    """Assign accounts to sessions by stable hash over the full pool.

    Stability matters twice: the same target keeps seeing the same viewer, and a
    single sick session displaces only its own share instead of reshuffling all
    281 assignments at once.
    """
    live = usable(pool, vault)
    if not live:
        return {}
    capacity = len(live) * MAX_ACCOUNTS_PER_SESSION
    if len(handles) > capacity:
        print(f"WARNING: {len(handles)} accounts but only {len(live)} session(s) "
              f"= capacity {capacity}. Add a session or shorten the whitelist; "
              f"raising the per-session ceiling is how an account gets challenged.",
              file=__import__("sys").stderr)
    live_names = {s.name for s in live}
    order = [s.name for s in pool]           # full pool = stable modulus
    buckets: dict[str, list[str]] = {s.name: [] for s in live}
    for h in handles:
        i = zlib.crc32(h.lower().encode()) % len(order)
        for step in range(len(order)):        # spill to the next healthy session
            name = order[(i + step) % len(order)]
            if name in live_names:
                buckets[name].append(h)
                break
    return buckets


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "shard"])
    ap.add_argument("--config", default=str(ROOT / "config" / "sessions.yaml"))
    ap.add_argument("--accounts", default=str(ROOT / "config" / "accounts.yaml"))
    ap.add_argument("--vault", default=str(ROOT / "vault"))
    a = ap.parse_args()

    vault = Path(a.vault).expanduser()
    pool = load_pool(Path(a.config).expanduser())
    if not pool:
        print(f"no sessions in {a.config}", flush=True)
        return 1
    h = load_health(vault)

    if a.cmd == "list":
        print(f"{'session':<14} {'handle':<18} {'state':<8} {'proxy':<26} status")
        print("-" * 88)
        for s in pool:
            rec = h.get(s.name, {})
            st = ("quarantined" if rec.get("quarantined")
                  else "ok" if s.ready else "no-state")
            proxy = (s.proxy or {}).get("server", "— host IP —")
            print(f"{s.name:<14} {str(s.handle or '?'):<18} "
                  f"{'yes' if Path(s.storage_state).expanduser().exists() else 'MISSING':<8} "
                  f"{proxy:<26} {st}"
                  + (f"  ({rec.get('last_why')})" if rec.get("last_why") else ""))
        live = usable(pool, vault)
        print(f"\n{len(live)}/{len(pool)} usable")
        return 0

    acc = yaml.safe_load(Path(a.accounts).expanduser().read_text()) or {}
    handles = [str(x["handle"]) for x in (acc.get("accounts") or [])]
    buckets = shard(handles, pool, vault)
    if not buckets:
        print("no usable sessions", flush=True)
        return 1
    for name, hs in buckets.items():
        print(f"{name:<14} {len(hs):>4} accounts   {', '.join(hs[:4])}"
              + (" ..." if len(hs) > 4 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
