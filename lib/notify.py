#!/usr/bin/env python3
"""Telegram monitor. Reports what the crawl did, and only when it is worth reading.

Every capture reports. A run that found nothing still tells you the crawl is
alive, which is the thing that is otherwise invisible — the timer failed silently
in production once, and no amount of "quiet on success" would have surfaced it.

Failures and recoveries are shouted; ordinary runs are one compact block.

    python notify.py run      # after a capture; reads state/last_run.json
    python notify.py digest   # daily summary
    python notify.py test
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))

import hwm          # noqa: E402


def _roster_handles() -> list[str]:
    """Handles from the yaml, without importing PyYAML. This module runs from
    whatever python systemd hands it, and a missing dependency here would take
    out the ALERTING — the one thing that has to survive everything else."""
    f = ROOT / "config" / "accounts.yaml"
    if not f.exists():
        return []
    return [l.split("- handle:", 1)[1].strip()
            for l in f.read_text().splitlines() if l.strip().startswith("- handle:")]


def _pool_trouble(vault: Path, s: dict) -> tuple[list[str], list[str]]:
    """(quarantined, failed-this-run) session names.

    A pooled cycle exits 0 unless EVERY shard failed — one sick session is
    survivable and is the whole point of the pool. Survivable is not the same as
    unremarkable: a quarantined session stops visiting its shard entirely, and
    with rc=0 and no alert this card was a quiet green "no new posts" while part
    of the roster went dark. Nothing else catches it either — the watchdog
    checks the clock, and the clock keeps ticking.
    """
    failed = [str(sh.get("shard")) for sh in (s.get("shards") or [])
              if int(sh.get("exit") or 0) != 0]
    quarantined = []
    f = vault / "state" / "sessions.json"
    if f.exists():
        try:
            for name, rec in (json.loads(f.read_text()) or {}).items():
                if isinstance(rec, dict) and rec.get("quarantined"):
                    why = rec.get("last_why")
                    quarantined.append(f"{name} ({why})" if why else str(name))
        except (json.JSONDecodeError, AttributeError):
            pass
    return quarantined, failed


def _revisit_line(vault: Path) -> str | None:
    """How long an account waits between visits, MEASURED.

    Asked for directly, and it is the number a growing roster makes dangerous:
    revisit has to stay inside the capture window or posts age out before we
    look, and nothing else in the card would show that happening. The oldest age
    is the cycle time; the median is typical staleness. See hwm.coverage.
    """
    handles = _roster_handles()
    if not handles:
        return None
    c = hwm.coverage(vault, handles)
    if not c["seen"]:
        return None
    window = os.environ.get("WINDOW_HOURS")
    try:
        window_h = float(window) if window else None
    except ValueError:
        window_h = None

    line = (f"🔄 revisit <b>{hwm.fmt_h(c['worst_h'])}</b> oldest · "
            f"{hwm.fmt_h(c['median_h'])} typical")
    if window_h:
        line += f" · window {hwm.fmt_h(window_h)}"
    if c["never"]:
        line += f" · <b>{c['never']} never visited</b>"
    # The whole reason this is on the card. Past the window, a post can be
    # published and expire from view between two visits, and nothing anywhere
    # else reports it — the run still exits 0 and still says "no new posts".
    if window_h and c["worst_h"] and c["worst_h"] > window_h:
        line += (f"\n⚠️ <b>@{_esc(str(c['worst']))} is {hwm.fmt_h(c['worst_h'])} "
                 f"stale, past the {hwm.fmt_h(window_h)} window</b> — raise "
                 f"WINDOW_HOURS or shrink the roster")
    return line

EXIT_MEANING = {
    0: "ok",
    1: "capture error",
    2: "session dead — needs `alpha login`",
    3: "CHALLENGED — capture auto-disabled, do not retry",
    4: "rate limited out",
    5: "selector drift — X changed its DOM",
}


def _targets() -> list[tuple[str, str | None]]:
    """Where to send. `ALPHA_TG_CHAT` takes a comma-separated list, and a group
    topic is addressed as `chat_id:thread_id` — so a DM and a forum topic can
    receive the same alert without duplicating any config.

        ALPHA_TG_CHAT=646202415,-1001234567890:42
    """
    out: list[tuple[str, str | None]] = []
    for part in (os.environ.get("ALPHA_TG_CHAT") or "").split(","):
        part = part.strip()
        if not part:
            continue
        # A supergroup id is negative, so split on the LAST colon only.
        if ":" in part[1:]:
            chat, _, thread = part.rpartition(":")
            out.append((chat, thread))
        else:
            out.append((part, None))
    return out


def send(text: str, silent: bool = False) -> bool:
    """`silent=True` delivers with no sound or vibration.

    The message still arrives and still marks the chat unread — Telegram's own
    mute, not a suppression. Routine traffic uses it; anything that needs a
    human does not. A crawl reporting +3 posts every ten minutes is 144 pings a
    day and trains you to ignore the chat, which is how the one red message
    that mattered gets missed.
    """
    token = os.environ.get("ALPHA_TG_TOKEN")
    targets = _targets()
    if not token or not targets:
        print("ALPHA_TG_TOKEN / ALPHA_TG_CHAT not set; printing instead:\n")
        print(text)
        return False

    ok_any = False
    for chat, thread in targets:
        payload = {"chat_id": chat, "text": text,
                   "parse_mode": "HTML", "disable_web_page_preview": "true"}
        if silent:
            payload["disable_notification"] = "true"
        if thread:
            payload["message_thread_id"] = thread
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=urllib.parse.urlencode(payload).encode())
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.loads(r.read())
            if res.get("ok"):
                ok_any = True
            else:
                print(f"telegram refused {chat}: {res.get('description')}")
        except Exception as e:                   # noqa: BLE001
            # One bad destination must not silence the others — a wrong thread
            # id should not stop the DM that says the crawl is down.
            print(f"telegram send to {chat} failed: {e}")
    return ok_any


def _log_tail(vault: Path, n: int = 40) -> list[str]:
    p = vault / "capture.log"
    return p.read_text().splitlines()[-n:] if p.exists() else []


def _esc(t: str) -> str:
    """Telegram HTML is strict: a stray < or & in post text kills the whole
    message with a 400, so escape anything interpolated from captured data."""
    return (str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _bar(n: int, cap: int = 10) -> str:
    return "▰" * min(n, cap) + "▱" * max(0, min(cap, cap - n))


def run_report(vault: Path, force: bool = False) -> int:
    """One message per capture."""
    f = vault / "state" / "last_run.json"
    if not f.exists():
        print("no last_run.json")
        return 0
    s = json.loads(f.read_text())
    rc = int(s.get("exit", 0))
    posts = int(s.get("posts", 0))
    accts = int(s.get("accounts", 0))
    shots = int(s.get("shots", 0))

    tail = _log_tail(vault, 6)
    recovered = any("re-login OK" in l for l in tail)
    disabled = (vault / ".capture.disabled").exists()
    alert = os.environ.get("ALPHA_ALERT")
    quarantined, shard_fail = _pool_trouble(vault, s)

    if alert:
        head = f"🔴 <b>{_esc(alert)}</b>"
    elif rc != 0:
        head = f"🔴 <b>capture failed</b> · {_esc(EXIT_MEANING.get(rc, f'exit {rc}'))}"
    elif quarantined:
        # Louder than a failed shard: quarantined means it has STOPPED being
        # retried, so those accounts stay uncrawled until a human clears it.
        head = (f"🔴 <b>session quarantined</b> · {_esc(', '.join(quarantined))}"
                f" — its shard is not being crawled")
    elif shard_fail:
        head = (f"🟡 <b>shard failed</b> · {_esc(', '.join(shard_fail))}"
                f" — the rest of the roster still captured")
    elif s.get("recovered_sessions"):
        head = (f"🟡 <b>session recovered</b> · "
                f"{_esc(', '.join(s['recovered_sessions']))} passed its probe "
                f"and is back in the pool")
    elif recovered:
        head = "🟡 <b>session recovered</b> · re-logged in automatically"
    elif posts:
        head = f"🟢 <b>+{posts} post{'s' if posts != 1 else ''}</b>"
    else:
        head = "⚪️ <b>no new posts</b>"

    when = datetime.now(timezone.utc).strftime("%H:%M UTC")
    lines = [head,
             f"<i>{when} · {accts} account{'s' if accts != 1 else ''} · "
             f"{s.get('duration_s', 0)}s</i>", ""]

    stat = [f"📥 posts <b>{posts}</b>", f"📸 shots <b>{shots}</b>"]
    if s.get("expanded"):
        stat.append(f"📖 expanded <b>{s['expanded']}</b>")
    if s.get("skipped"):
        stat.append(f"⏭ skipped {s['skipped']}")
    lines.append(" · ".join(stat))

    spent = int(s.get("budget_spent", 0))
    # Read the ceiling off the run. It was hardcoded to 90, which silently
    # became wrong the moment a pooled session got its own smaller budget.
    cap = int(s.get("budget") or 90) or 90
    lines.append(f"⚡️ budget {_bar(round(spent * 10 / cap))} {spent}/{cap} per hour")

    # OUTSIDE the sqlite block below on purpose: this reads hwm.json, not the
    # index, so a database problem cannot take the coverage warning with it.
    rev = _revisit_line(vault)
    if rev:
        lines.append(rev)
    if s.get("rate_limits"):
        lines.append(f"⚠️ <b>rate limited {s['rate_limits']}×</b> — backing off")

    # Per-shard breakdown, so "which session" never needs a shell to answer.
    if s.get("shards"):
        parts = [f"{'⚠️' if int(sh.get('exit') or 0) else '•'} "
                 f"{_esc(str(sh.get('shard')))} "
                 f"{sh.get('accounts', 0)}a/{sh.get('posts', 0)}p"
                 for sh in s["shards"]]
        lines.append("🧩 " + " · ".join(parts))

    db = vault / "index.db"
    if db.exists():
        con = sqlite3.connect(db)
        try:
            # NOT "unreviewed". That counted posts with no row in `review`,
            # and nothing reviews on the current path — the propose/approve flow
            # is retired — so the number only ever grew and measured the age of
            # the vault rather than anything anyone could act on. Removed
            # 2026-09-09 along with the "awaiting your approval" line.
            #
            # What replaces it is the pipeline's own health: how many captured
            # posts have a note. That SHOULD track `captured` exactly, so a gap
            # is the note pass falling behind and is worth seeing on every card.
            tot = con.execute("SELECT count(*) FROM posts").fetchone()[0]
            noted = con.execute("SELECT count(*) FROM posts "
                                "WHERE note_summary IS NOT NULL").fetchone()[0]
            line = f"🗂 <b>{tot}</b> captured · <b>{noted}</b> noted"
            if tot > noted:
                line += f" · <b>{tot - noted} pending</b>"
            lines += ["", line]
            if posts:
                # THIS RUN's posts, not the top of the whole vault. Ranking the
                # whole backlog meant the same three posts led every
                # notification until somebody cleared them — so "+5 posts"
                # showed five-run-old content and read as if the crawl kept
                # re-capturing the same thing. The `review` join is gone with
                # the rest of that flow; run_id alone is the filter.
                top = con.execute(
                    "SELECT p.handle, substr(p.text, 1, 240), p.url "
                    "FROM posts p WHERE p.run_id = ? "
                    "ORDER BY p.posted_at DESC LIMIT 3",
                    (s.get("run_id") or "",)).fetchall()
                # NO fallback to the queue. Showing the top of the backlog
                # when this run's rows are not indexed yet is what made three
                # consecutive cards list the same posts. An empty preview under
                # an accurate "+N posts" header is honest; a stale one is not.
                if top:
                    lines.append("")
                    for h, ex, url in top:
                        txt = _esc((ex or "").replace("\n", " "))[:85]
                        lines.append(f'• <a href="{url}"><b>{_esc(h)}</b></a>'
                                     f'\n  <i>{txt}…</i>')
        except sqlite3.Error:
            pass
        con.close()

    if disabled:
        lines += ["", "🛑 <b>.capture.disabled is set — every run is refused.</b>",
                  "Confirm the session, then remove the file to resume."]

    ui = os.environ.get("ALPHA_UI_URL", "")
    if ui:
        # Link only to views that EXIST. v_unreviewed and v_proposed went in the
        # 2026-09-08 cleanup, so both of these were 404s served under a green
        # card — the same silent breakage as the queries above, one line lower.
        lines += ["", f'<a href="{ui}/index/v_notes">notes</a> · '
                      f'<a href="{ui}/index/v_note_backlog">backlog</a> · '
                      f'<a href="{ui}/graph">graph</a>']

    # Mute the ordinary result, never a problem. `run_report` carries both the
    # green "+3 posts" and the red "capture failed", so muting the FUNCTION
    # would mute the alert too — the decision belongs to the message.
    routine = not (alert or rc != 0 or recovered or disabled or s.get("rate_limits")
                   or quarantined or shard_fail or s.get("recovered_sessions"))
    send("\n".join(lines), silent=routine)
    return 0


def alert(vault: Path, text: str, key: str = "", once_per_min: int = 0) -> int:
    """A loud one-off message from any pipeline stage.

    `run_capture.sh` had `notify run`; the note pass and the follow sweep had
    NOTHING — a dead LLM key stopped notes while capture stayed green and the
    channel said nothing at all. This is the missing verb.

    `--key` + `--once-per` are not decoration. The note pass fires on every
    capture that lands posts, so a persistent failure (an expired key, a
    provider outage) would ping six times an hour until the channel is muted —
    and a muted channel is how the one message that mattered gets missed. Same
    reasoning as the hourly cap on the `.capture.disabled` alert.
    """
    if key and once_per_min > 0:
        stamp = vault / "state" / f".alert.{re.sub(r'[^A-Za-z0-9_-]', '_', key)}"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        if stamp.exists():
            age_min = (time.time() - stamp.stat().st_mtime) / 60
            if age_min < once_per_min:
                print(f"alert suppressed ({age_min:.0f}m of {once_per_min}m): {text[:80]}")
                return 0
        stamp.touch()
    return 0 if send(text, silent=False) else 1


def clear_alert(vault: Path, key: str) -> int:
    """Forget a key's cooldown, so the next failure alerts immediately. Called
    on success, which is what makes a recovery-then-relapse visible instead of
    being swallowed by a stale cooldown."""
    stamp = vault / "state" / f".alert.{re.sub(r'[^A-Za-z0-9_-]', '_', key)}"
    stamp.unlink(missing_ok=True)
    return 0


def watchdog(vault: Path, stale_min: int = 45) -> int:
    """Alert when the crawl has gone SILENT.

    The failure modes the capture script cannot report on are the ones that stop
    it running at all: a timer stuck at `Trigger: n/a` (seen in production —
    active, enabled, and never firing again), a box that rebooted without the
    units coming back, a full disk, an OOM kill. In every one of those the log
    simply stops, and silence is indistinguishable from "nothing to say".

    So this runs on its own timer and checks the clock, not the exit code.
    """
    log = vault / "capture.log"
    now = datetime.now(timezone.utc)
    if not log.exists():
        send("🔴 <b>alpha-radar watchdog</b>\n\nNo capture.log at all. "
             "Has the crawl ever run on this host?")
        return 1

    age_min = (now.timestamp() - log.stat().st_mtime) / 60
    if age_min <= stale_min:
        print(f"ok — last run {age_min:.0f} min ago")
        return 0

    lines = _log_tail(vault, 3)
    disabled = (vault / ".capture.disabled").exists()
    msg = [f"🔴 <b>crawl is silent</b> — nothing for {age_min:.0f} minutes "
           f"(expected every ~10)", ""]
    if disabled:
        msg.append("`.capture.disabled` is set — every run is being refused.")
    else:
        msg += ["The capture script is not running at all. Check:",
                "• <code>systemctl list-timers alpha-capture.timer</code> — "
                "<code>Trigger: n/a</code> means it will never fire again",
                "• <code>systemctl status alpha-capture</code>",
                "• disk and memory on the box"]
    if lines:
        msg += ["", "last log lines:"] + [f"<code>{l[:110]}</code>" for l in lines]
    send("\n".join(msg))
    return 1


def digest(vault: Path) -> int:
    """Daily: what accumulated, what needs a human, and whether it stayed up."""
    since = datetime.now(timezone.utc) - timedelta(days=1)
    lines = ["📊 <b>alpha-radar · last 24h</b>", ""]

    # Count only the last 24h. The log is append-only and keeps every line, so a
    # tail-500 count reported a debugging session from hours ago as production
    # failures — "12 failed" when the last twelve runs were all fine.
    cutoff = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    tail = [l for l in _log_tail(vault, 2000)
            if l[:20] >= cutoff and l[:2] == "20"]
    ok = sum(1 for l in tail if " ok: " in l)
    bad = sum(1 for l in tail if "FAILED" in l and "re-login FAILED" not in l)
    rec = sum(1 for l in tail if "re-login OK" in l)
    health = "🟢" if bad == 0 else ("🟡" if ok > bad else "🔴")
    lines.append(f"{health} runs <b>{ok}</b> ok · <b>{bad}</b> failed"
                 + (f" · <b>{rec}</b> auto-recovered" if rec else ""))
    rev = _revisit_line(vault)
    if rev:
        lines.append(rev)
    # A quarantine outlives the run that caused it, so the daily digest has to
    # repeat it — otherwise one missed card is the only warning you ever get.
    q, _ = _pool_trouble(vault, {})
    if q:
        lines.append(f"🔴 <b>quarantined: {_esc(', '.join(q))}</b> — not crawled")

    db = vault / "index.db"
    if db.exists():
        con = sqlite3.connect(db)
        try:
            iso = since.isoformat(timespec="seconds")
            new_n = con.execute("SELECT count(*) FROM posts WHERE captured_at > ?",
                                (iso,)).fetchone()[0]
            tot = con.execute("SELECT count(*) FROM posts").fetchone()[0]
            lines.append(f"📥 <b>+{new_n}</b> posts today · {tot} total")

            acct = con.execute(
                "SELECT handle, count(*) c FROM posts WHERE captured_at > ? "
                "GROUP BY handle ORDER BY c DESC LIMIT 5", (iso,)).fetchall()
            if acct:
                lines += ["", "<b>most active</b>"]
                lines += [f"  {_esc(h)} · {c}" for h, c in acct]

            # Roster coverage answers "has it been round everything yet?", which
            # a raw post count cannot: an account with nothing to say looks the
            # same as one never visited.
            cov = con.execute(
                "SELECT sum(last_ok IS NOT NULL), count(*) FROM accounts").fetchone()
            if cov and cov[1]:
                lines.append(f"🔄 roster <b>{cov[0] or 0}/{cov[1]}</b> visited")

            # The review/approval counters went with that flow on 2026-09-09.
            # The daily number that still means something is note coverage and
            # what the notes were ABOUT — an entity leaderboard beats a queue
            # depth nobody is draining.
            noted = con.execute("SELECT count(*) FROM posts "
                                "WHERE note_summary IS NOT NULL").fetchone()[0]
            tot_p = con.execute("SELECT count(*) FROM posts").fetchone()[0]
            lines.append(f"📝 notes <b>{noted}</b>/{tot_p} captured"
                         + (f" · <b>{tot_p - noted} pending</b>" if tot_p > noted else ""))
            # `sources` (distinct handles), not `posts`: it separates a real
            # cluster from one account repeating itself. Column names checked
            # against v_entity_freq — an fetching a wrong name here would raise
            # and be swallowed by the except below, silently dropping the block.
            ents = con.execute(
                "SELECT display, sources FROM v_entity_freq "
                "WHERE sources > 1 ORDER BY sources DESC, posts DESC LIMIT 5"
            ).fetchall()
            if ents:
                lines += ["", "<b>most-covered</b> (distinct sources)"]
                lines += [f"  {_esc(str(n))} · {c}" for n, c in ents]
        except sqlite3.Error:
            pass
        con.close()

    ui = os.environ.get("ALPHA_UI_URL", "")
    if ui:
        # Link only to views that EXIST. v_unreviewed and v_proposed went in the
        # 2026-09-08 cleanup, so both of these were 404s served under a green
        # card — the same silent breakage as the queries above, one line lower.
        lines += ["", f'<a href="{ui}/index/v_notes">notes</a> · '
                      f'<a href="{ui}/index/v_note_backlog">backlog</a> · '
                      f'<a href="{ui}/graph">graph</a>']
    send("\n".join(lines), silent=True)   # a daily summary is never urgent
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "digest", "test", "watchdog",
                                    "alert", "clear-alert"])
    # --text, not a trailing positional: `bin/alpha` injects `--vault` BEFORE the
    # subcommand, and argparse consumes a positional group at the first
    # positional it meets — so `alert` filled `cmd`, the message arrived after
    # the optionals, and argparse called it "unrecognized arguments".
    ap.add_argument("--text", default="", help="alert: the message to send")
    ap.add_argument("--key", default="",
                    help="alert: dedupe key, so one persistent fault does not "
                         "ping every ten minutes")
    ap.add_argument("--once-per", type=int, default=60,
                    help="alert: minutes to suppress a repeat of the same --key")
    ap.add_argument("--vault", default=str(ROOT / "vault"))
    ap.add_argument("--stale-min", type=int, default=45,
                    help="watchdog: alert if the log has not moved in this long")
    ap.add_argument("--force", action="store_true",
                    help="report even an uneventful run")
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()
    if a.cmd == "test":
        return 0 if send("✅ alpha-radar monitor connected") else 1
    if a.cmd == "alert":
        if not a.text.strip():
            print("nothing to say; pass --text", file=sys.stderr)
            return 2
        return alert(vault, a.text.strip(), a.key, a.once_per)
    if a.cmd == "clear-alert":
        return clear_alert(vault, a.key)
    if a.cmd == "watchdog":
        return watchdog(vault, a.stale_min)
    return run_report(vault, a.force) if a.cmd == "run" else digest(vault)


if __name__ == "__main__":
    raise SystemExit(main())
