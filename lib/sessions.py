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

Sharding is a stable per-(handle, session) hash, capacity-aware: rehashing on
every failure would move every account to a new viewer at once, which is itself
the anomaly. When a session is unhealthy its accounts spill to their next
preference and everything else stays put, and RAISING a session's max_accounts
only ever moves handles onto it — which is what makes ramping a fresh login
from a small shard to a full one a non-event. See `shard`.

    python sessions.py list   --config ../config/sessions.yaml
    python sessions.py shard  --config ../config/sessions.yaml --accounts ../config/accounts.yaml
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Default ceiling on accounts per session. Not a performance limit — a detection
# one. Scale by adding sessions, not by raising this.
#
# The number that actually matters is LOADS PER DAY on one login, which is
# `accounts x 24 / cadence_h`, not the account count on its own:
#
#     20 accounts @ cadence 1.0h  =  480 loads/day   <- the original 20-account rule
#     30 accounts @ cadence 2.0h  =  360 loads/day   <- fewer, on a bigger shard
#     40 accounts @ cadence 1.0h  = 1000 loads/day   <- what one session must never do
#
# So a bigger shard at a slower cadence is SAFER than a small shard at a fast
# one, and a per-session `max_accounts:` in sessions.yaml overrides this when
# the cadence justifies it. ~340/day (20 accounts hourly inside ACTIVE_HOURS)
# remains the reference for "looks like a person"; check the product, not this
# constant, before widening a shard.
# THE POLICY, set 2026-09-09: 40 accounts per session, and total capacity never
# below the roster. At cadence 2.0h that is 480 page loads/day on one login —
# under the 576/day a single session was doing before the pool. Growth is
# absorbed by adding sessions (`ceil(roster / 40)`), never by raising this.
MAX_ACCOUNTS_PER_SESSION = 40

# Quarantine is not a life sentence. Measured 2026-09-09: X challenged s01, and
# forty minutes later the stored cookies still authenticated — the challenge was
# an interstitial on a request, not an invalidated session. A permanent
# quarantine there costs a third of the roster until a human happens to look.
#
# So a quarantined session is PROBED on this ladder, in minutes since it was
# quarantined, and the probe is `session check` — ONE page load — never a crawl:
#
#   30m, 2h, 6h, 24h, then stop and wait for a human
#
# The ladder is steep and finite for the same reason the governor's is: politely
# re-presenting a flagged cookie is how a challenge becomes a ban. Each failed
# probe moves one rung down; a pass clears the quarantine and resets the ladder.
QUARANTINE_PROBE_MIN = (30, 120, 360, 1440)


@dataclass
class Session:
    name: str
    storage_state: str                      # path to the exported session JSON
    proxy: dict | None = None               # {server, username?, password?}
    handle: str | None = None               # which X account, for the log
    enabled: bool = True
    max_loads_per_hour: int = 60            # per-session budget, not per-run.
                                            # Enforced: cycle.py passes it to
                                            # the worker as --budget against
                                            # this session's own governor scope.
    max_accounts: int = MAX_ACCOUNTS_PER_SESSION
    # The ceiling this session may be pushed to WHEN ANOTHER SESSION IS DOWN.
    # Steady state stays at max_accounts; burst only engages on failover, where
    # the alternative is not crawling those accounts at all. Temporarily heavier
    # load on a healthy login beats a silent hole in coverage — and the Telegram
    # card is already red about the quarantine that caused it.
    burst_accounts: int = MAX_ACCOUNTS_PER_SESSION
    # Browser identity, pinned to the session exactly as the proxy is. A session
    # is one account, one egress IP AND one browser; leaving these unset makes
    # every session in the pool look like the same machine.
    locale: str | None = None
    timezone_id: str | None = None
    viewport: dict | None = None
    notes: str = ""
    health: dict = field(default_factory=dict)

    @property
    def browser_id(self) -> dict:
        """What this session's browser should look like. Empty means "use the
        shared default", which is correct for a single-session deployment and
        wrong the moment there are two."""
        out = {}
        if self.locale:
            out["locale"] = self.locale
        if self.timezone_id:
            out["timezone_id"] = self.timezone_id
        if self.viewport:
            out["viewport"] = self.viewport
        return out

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
            max_accounts=int(row.get("max_accounts",
                                     d.get("max_accounts",
                                           MAX_ACCOUNTS_PER_SESSION))),
            burst_accounts=int(row.get("burst_accounts",
                                       d.get("burst_accounts",
                                             MAX_ACCOUNTS_PER_SESSION))),
            locale=row.get("locale"),
            timezone_id=row.get("timezone_id"),
            viewport=row.get("viewport"),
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
                    # Re-quarantining moves DOWN the probe ladder rather than
                    # resetting the clock, so a session that keeps failing its
                    # probes is tried less and less often instead of forever at
                    # the same interval.
                    if not rec.get("quarantined"):
                        rec["probe_rung"] = 0
                    rec["quarantined"] = now
            p = health_path(vault)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
            os.replace(tmp, p)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def probe_due(pool: list[Session], vault: Path,
              now: datetime | None = None) -> list[Session]:
    """Quarantined sessions whose cooldown has elapsed and are worth ONE probe.

    Returns nothing once a session has exhausted QUARANTINE_PROBE_MIN — at that
    point it genuinely needs a human, and the point of a finite ladder is that
    the system stops presenting a flagged credential on its own.
    """
    now = now or datetime.now(timezone.utc)
    h = load_health(vault)
    out = []
    for s in pool:
        rec = h.get(s.name) or {}
        q = rec.get("quarantined")
        if not q or not s.ready:
            continue
        rung = int(rec.get("probe_rung") or 0)
        if rung >= len(QUARANTINE_PROBE_MIN):
            continue                       # ladder exhausted; a human's problem
        try:
            since = (now - datetime.fromisoformat(q)).total_seconds() / 60
        except ValueError:
            continue
        if since >= QUARANTINE_PROBE_MIN[rung]:
            s.health = rec
            out.append(s)
    return out


def probe_failed(vault: Path, name: str) -> int:
    """One rung down, and re-stamp the clock so the next wait is longer."""
    import fcntl
    d = vault / "state"; d.mkdir(parents=True, exist_ok=True)
    lk = d / ".sessions.lock"; lk.touch(exist_ok=True)
    with lk.open("r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            state = load_health(vault)
            rec = state.setdefault(name, {})
            rung = int(rec.get("probe_rung") or 0) + 1
            rec["probe_rung"] = rung
            rec["quarantined"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            rec["last_why"] = "probe failed"
            p = health_path(vault)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
            os.replace(tmp, p)
            return rung
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def clear_quarantine(vault: Path, name: str, why: str = "probe passed") -> None:
    """Back in the pool. Resets the ladder — the next challenge starts at 30m
    again rather than inheriting an old session's backoff."""
    import fcntl
    d = vault / "state"; d.mkdir(parents=True, exist_ok=True)
    lk = d / ".sessions.lock"; lk.touch(exist_ok=True)
    with lk.open("r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            state = load_health(vault)
            rec = state.setdefault(name, {})
            rec.pop("quarantined", None)
            rec.pop("probe_rung", None)
            rec.update(fail_streak=0, last_why="",
                       recovered_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       recovered_by=why)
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


def _affinity(handle: str, session: str) -> int:
    """A handle's preference for a session. Depends on the pair and nothing
    else — not on the pool's size or order — so adding s03 leaves every
    (handle, s01) and (handle, s02) affinity exactly where it was.

    NOT crc32. CRC32 is linear over GF(2), so for keys that differ in a single
    byte — which is exactly what "s01"/"s02"/"s03" are — the values differ by a
    CONSTANT xor delta independent of the handle. The three-way comparison then
    collapses onto a couple of bits of one hash, and the split was measured at
    50/25/25 across 5000 handles instead of a third each: s01 carried 60% of the
    real roster while the pool was supposed to be balancing it. blake2b is
    non-linear, so single-byte key differences decorrelate properly.
    """
    return int.from_bytes(
        hashlib.blake2b(f"{handle.lower()}:{session}".encode(),
                        digest_size=8).digest(), "big")


def shard(handles: list[str], pool: list[Session], vault: Path
          ) -> dict[str, list[str]]:
    """Assign accounts to sessions: stable, and capacity-aware.

    Each handle ranks the sessions by `_affinity` and takes the best one with
    room left. Three properties, each of which cost something to learn:

    * **The same target keeps seeing the same viewer.** An account visited by a
      different login every cycle is a pattern no real reader produces.
    * **Raising ONE session's `max_accounts` only ever MOVES HANDLES ONTO IT.**
      Nothing already assigned there is displaced, so a fresh account can be
      ramped across a fortnight without reshuffling the roster at every step.
      That is the whole reason this is capacity-aware rather than a modulus: a
      brand-new login handed a full shard on day one is the classic way to get
      challenged.

      The guarantee is for ONE cap at a time. Raising two together can move a
      handle BETWEEN the two raised sessions — one that had spilled to s03
      because s02 was full now gets its true first choice — so s03 can end up
      with fewer than it started with (measured: 8 -> 6 when s02 and s03 went
      to 20 together). Coverage is unaffected; only the viewer changes. Ramp one
      session per step if that matters.
    * **A sick session displaces only its own share.** It drops out of `live`
      and its handles fall to their next preference; everything else stays put.

    Handles are processed in sorted order so the result depends on the roster's
    CONTENT and never on its order in the yaml.
    """
    live = usable(pool, vault)
    if not live:
        return {}
    caps = {s.name: max(0, int(s.max_accounts)) for s in live}
    capacity = sum(caps.values())

    # FAILOVER BURST. Two different situations produce "roster > capacity" and
    # they deserve opposite responses:
    #
    #   * a session is DOWN — the roster was covered a moment ago and is not
    #     now. Nothing is gained by refusing to crawl those accounts; the
    #     survivors take them, above their steady-state cap, up to burst.
    #   * every session is healthy and the roster simply outgrew the pool —
    #     an operator decision, not an incident. Bursting there would quietly
    #     normalise an overloaded login, so it stays a warning.
    #
    # len(live) < len(pool) is what separates them.
    degraded = len(live) < len(pool)
    if degraded and len(handles) > capacity:
        burst = {s.name: max(int(s.burst_accounts or 0), caps[s.name]) for s in live}
        if sum(burst.values()) > capacity:
            down = [s.name for s in pool if s.name not in {x.name for x in live}]
            print(f"FAILOVER: {', '.join(down)} unusable — bursting "
                  f"{', '.join(f'{n}:{caps[n]}->{burst[n]}' for n in sorted(burst))} "
                  f"to keep all {len(handles)} accounts covered. Steady-state "
                  f"caps return on their own once the session is healthy.",
                  file=__import__("sys").stderr)
            caps = burst
            capacity = sum(caps.values())

    if len(handles) > capacity:
        print(f"WARNING: {len(handles)} accounts but capacity is {capacity} "
              f"across {len(live)} usable session(s) "
              f"({', '.join(f'{n}:{c}' for n, c in sorted(caps.items()))}). "
              f"{len(handles) - capacity} account(s) will NOT be visited. Add a "
              f"session, or raise a session's max_accounts only if its cadence "
              f"keeps loads/day in range — see MAX_ACCOUNTS_PER_SESSION.",
              file=__import__("sys").stderr)
    names = [s.name for s in live]
    buckets: dict[str, list[str]] = {n: [] for n in names}
    for h in sorted(handles, key=str.lower):
        for name in sorted(names, key=lambda n: _affinity(h, n)):
            if len(buckets[name]) < caps[name]:
                buckets[name].append(h)
                break
        # Falling off the end means every session is full; the warning above
        # already said so, and dropping the handle is better than silently
        # overloading a login past the ceiling it was given.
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
