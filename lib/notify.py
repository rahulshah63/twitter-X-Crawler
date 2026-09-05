#!/usr/bin/env python3
"""Telegram monitor. Reports what the crawl did, and only when it is worth reading.

An hourly "all fine" message trains you to ignore the channel, so this is quiet
by default and loud when something changed:

  * **failure** — always, with the exit code's meaning and what to do
  * **recovery** — always: a session that died and came back is the single most
    useful thing to know, because it means the credentials still work
  * **success** — only if posts were captured, or on the daily digest
  * **opportunities** — when the analyst proposes something awaiting approval

    python notify.py run      # after a capture; reads state/last_run.json
    python notify.py digest   # daily summary
    python notify.py test
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXIT_MEANING = {
    0: "ok",
    1: "capture error",
    2: "session dead — needs `alpha login`",
    3: "CHALLENGED — capture auto-disabled, do not retry",
    4: "rate limited out",
    5: "selector drift — X changed its DOM",
}


def send(text: str) -> bool:
    token = os.environ.get("ALPHA_TG_TOKEN")
    chat = os.environ.get("ALPHA_TG_CHAT")
    if not token or not chat:
        print("ALPHA_TG_TOKEN / ALPHA_TG_CHAT not set; printing instead:\n")
        print(text)
        return False
    data = urllib.parse.urlencode({
        "chat_id": chat, "text": text,
        "parse_mode": "HTML", "disable_web_page_preview": "true",
    }).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read()).get("ok", False)
    except Exception as e:                       # noqa: BLE001
        print(f"telegram send failed: {e}")
        return False


def _log_tail(vault: Path, n: int = 40) -> list[str]:
    p = vault / "capture.log"
    return p.read_text().splitlines()[-n:] if p.exists() else []


def run_report(vault: Path, force: bool = False) -> int:
    """One line per interesting run. Silent on an ordinary empty success."""
    f = vault / "state" / "last_run.json"
    if not f.exists():
        print("no last_run.json")
        return 0
    s = json.loads(f.read_text())
    rc = int(s.get("exit", 0))
    posts = int(s.get("posts", 0))

    tail = _log_tail(vault, 6)
    recovered = any("re-login OK" in l for l in tail)
    disabled = (vault / ".capture.disabled").exists()

    # Quiet unless something happened. An "0 posts, all fine" ping every ten
    # minutes is how a monitoring channel becomes noise you filter out.
    if rc == 0 and posts == 0 and not recovered and not force:
        print("nothing worth reporting")
        return 0

    if rc != 0:
        head = f"🔴 <b>capture failed</b> — {EXIT_MEANING.get(rc, f'exit {rc}')}"
    elif recovered:
        head = "🟡 <b>session recovered</b> — re-logged in automatically"
    else:
        head = "🟢 <b>capture</b>"

    lines = [head, ""]
    lines.append(f"accounts {s.get('accounts', 0)} · posts <b>{posts}</b> · "
                 f"shots {s.get('shots', 0)} · {s.get('duration_s', 0)}s")
    if s.get("expanded"):
        lines.append(f"expanded {s['expanded']} folded post(s)")
    if s.get("rate_limits"):
        lines.append(f"⚠️ rate limits: {s['rate_limits']}")
    lines.append(f"budget {s.get('budget_spent', 0)}/hr")

    db = vault / "index.db"
    if db.exists():
        con = sqlite3.connect(db)
        try:
            q = con.execute("SELECT count(*) FROM v_unreviewed").fetchone()[0]
            pr = con.execute("SELECT count(*) FROM v_proposed").fetchone()[0]
            lines += ["", f"queue {q} unreviewed · <b>{pr} awaiting your approval</b>"
                      if pr else f"queue {q} unreviewed"]
            top = con.execute(
                "SELECT handle, rank, substr(excerpt,1,70) FROM v_unreviewed "
                "ORDER BY rank DESC LIMIT 3").fetchall()
            if top and posts:
                lines.append("")
                for h, rk, ex in top:
                    lines.append(f"• <b>{h}</b> ({rk:.0f}) {ex}…")
        except sqlite3.Error:
            pass
        con.close()

    if disabled:
        lines += ["", "🛑 <b>.capture.disabled is set — every run is refused.</b>",
                  "Confirm the session, then remove it to resume."]

    send("\n".join(lines))
    return 0


def digest(vault: Path) -> int:
    """Daily: what accumulated, and what needs a human."""
    since = datetime.now(timezone.utc) - timedelta(days=1)
    lines = ["📊 <b>alpha-radar — 24h</b>", ""]

    ok = sum(1 for l in _log_tail(vault, 400) if " ok: " in l)
    bad = sum(1 for l in _log_tail(vault, 400) if "FAILED" in l)
    rec = sum(1 for l in _log_tail(vault, 400) if "re-login OK" in l)
    lines.append(f"runs {ok} ok · {bad} failed" + (f" · {rec} auto-recovered" if rec else ""))

    db = vault / "index.db"
    if db.exists():
        con = sqlite3.connect(db)
        try:
            new = con.execute("SELECT count(*) FROM posts WHERE captured_at > ?",
                              (since.isoformat(timespec="seconds"),)).fetchone()[0]
            tot = con.execute("SELECT count(*) FROM posts").fetchone()[0]
            lines.append(f"posts <b>+{new}</b> today · {tot} total")
            acct = con.execute(
                "SELECT handle, count(*) c FROM posts WHERE captured_at > ? "
                "GROUP BY handle ORDER BY c DESC LIMIT 5",
                (since.isoformat(timespec="seconds"),)).fetchall()
            if acct:
                lines += ["", "most active:"]
                lines += [f"• {h} — {c}" for h, c in acct]

            pr = con.execute("SELECT count(*) FROM v_proposed").fetchone()[0]
            live = con.execute("SELECT count(*) FROM v_opportunities").fetchone()[0]
            lines += ["", f"opportunities: <b>{live} live</b> · {pr} awaiting approval"]
            for t, v, c in con.execute(
                    "SELECT title, verdict, confidence FROM v_opportunities LIMIT 3"):
                lines.append(f"• {t} [{v}/{c}]")
        except sqlite3.Error:
            pass
        con.close()

    host = os.environ.get("ALPHA_UI_URL", "")
    if host:
        lines += ["", f'<a href="{host}/index/v_proposed">review queue</a> · '
                      f'<a href="{host}/graph">graph</a>']
    send("\n".join(lines))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "digest", "test"])
    ap.add_argument("--vault", default=str(ROOT / "vault"))
    ap.add_argument("--force", action="store_true",
                    help="report even an uneventful run")
    a = ap.parse_args()
    vault = Path(a.vault).expanduser()
    if a.cmd == "test":
        return 0 if send("✅ alpha-radar monitor connected") else 1
    return run_report(vault, a.force) if a.cmd == "run" else digest(vault)


if __name__ == "__main__":
    raise SystemExit(main())
