#!/usr/bin/env python3
"""A narrow write endpoint, so a remote reviewer can propose without a shell.

Datasette is read-only, which is the right default — but it left proposing as a
local-only act. The alternatives were worse: SSH gives a reviewer a shell for
what is a review task, and a generic SQL-write plugin gives them the whole
database. This exposes four verbs and nothing else.

**Two tokens, two powers.** A propose token can only create rows in the
`proposed` state; approving needs the admin token. That is the approval gate
made real rather than conventional — a compromised reviewer token cannot publish
anything, it can only queue work for a human.

    ALPHA_API_TOKEN=…        # propose: stories, opportunities, reviews
    ALPHA_ADMIN_TOKEN=…      # approve / reject
    python api.py --port 8082
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB))
import index_db  # noqa: E402

VAULT = Path(os.environ.get("VAULT", LIB.parent / "vault"))
MAX_BODY = 256 * 1024


def _ok(tok: str | None, env: str) -> bool:
    want = os.environ.get(env, "")
    # compare_digest, not ==, so a wrong token cannot be found character by
    # character from response timing.
    return bool(want) and bool(tok) and hmac.compare_digest(tok, want)


class Handler(BaseHTTPRequestHandler):
    server_version = "alpha-radar"

    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *a):
        # Never log the path with a token in it.
        sys.stderr.write(f"{self.address_string()} {fmt % a}\n")

    def _token(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        return auth[7:] if auth.startswith("Bearer ") else None

    def do_GET(self):
        if self.path.rstrip("/") in ("/health", ""):
            # Report WHETHER each token is configured, never its value. A 401
            # looks the same whether the server holds no token or the caller
            # brought the wrong one, and that ambiguity has already cost a
            # reviewer a whole session diagnosing the server when the fault was
            # a stale credential. `propose: true` here means: the server is
            # armed, so a 401 is yours to fix.
            return self._send(200, {
                "ok": True,
                "auth": {
                    "propose": bool(os.environ.get("ALPHA_API_TOKEN")),
                    "admin": bool(os.environ.get("ALPHA_ADMIN_TOKEN")),
                },
            })
        self._send(404, {"error": "not found"})

    def do_POST(self):
        route = self.path.rstrip("/")
        tok = self._token()

        admin_routes = ("/approve", "/reject")
        needed = "ALPHA_ADMIN_TOKEN" if route in admin_routes else "ALPHA_API_TOKEN"
        # The admin token may do anything a propose token may.
        if not (_ok(tok, needed) or _ok(tok, "ALPHA_ADMIN_TOKEN")):
            return self._send(401, {"error": f"a valid {needed} is required"})

        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self._send(413, {"error": "body too large"})
            payload = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError) as e:
            return self._send(400, {"error": f"bad json: {e}"})

        rows = payload if isinstance(payload, list) else [payload]
        try:
            if route == "/story":
                ids = [index_db.add_story(VAULT, **r) for r in rows]
                return self._send(201, {"created": ids, "status": "proposed"})

            if route == "/opportunity":
                ids = [index_db.add_opportunity(VAULT, **r) for r in rows]
                return self._send(201, {"created": ids, "status": "proposed"})

            if route == "/review":
                for r in rows:
                    index_db.review(VAULT, r["status_id"], r["decision"],
                                    r.get("relevance"), r.get("reason", ""))
                return self._send(201, {"reviewed": len(rows)})

            if route in admin_routes:
                act = route.lstrip("/")
                for r in rows:
                    index_db.decide(VAULT, r["table"], str(r["id"]), act,
                                    r.get("by", "api"), r.get("reason", ""))
                return self._send(200, {act + "d": len(rows)})
        except SystemExit as e:
            # add_opportunity exits when `risk` is missing — that is a client
            # error, not a server crash.
            return self._send(400, {"error": str(e)})
        except (KeyError, TypeError) as e:
            return self._send(400, {"error": f"bad field: {e}"})
        except sqlite3.Error as e:
            return self._send(500, {"error": f"db: {e}"})

        self._send(404, {"error": "unknown route"})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8082)
    ap.add_argument("--vault", default=str(VAULT))
    a = ap.parse_args()
    globals()["VAULT"] = Path(a.vault)
    if not os.environ.get("ALPHA_API_TOKEN"):
        print("ALPHA_API_TOKEN is not set — every write would be refused",
              file=sys.stderr)
        return 1
    print(f"write api on {a.host}:{a.port}  vault={a.vault}")
    HTTPServer((a.host, a.port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
