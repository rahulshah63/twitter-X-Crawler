#!/usr/bin/env bash
# Narrow CLI over the capture roster — config/accounts.yaml, the ONLY file the
# crawler reads. Read-first. Every write is local; `deploy` is a separate,
# deliberate step. Override host/key/user with ALPHA_{HOST,KEY,USER,DIR}.
#
#   ./scripts/roster.sh check  newaccount          does the handle exist on X?
#   ./scripts/roster.sh add    newaccount yield    local edit
#   ./scripts/roster.sh deploy                     ship it, rebuild the index
#
# ONE THING THIS DOES NOT DO: it does not touch CURATED in
# lib/select_accounts.py. That is the generator's source list, and running
# `alpha follows select -o config/accounts.yaml` regenerates this yaml from it,
# silently dropping anything added here. Nothing runs that on a timer, so an
# account added here stays until a human regenerates — but when someone does,
# it disappears with no error and no capture failure. If an account is meant to
# be permanent, add it to CURATED too (`roster.sh curated` prints the snippet).
set -euo pipefail

HOST="${ALPHA_HOST:-44.219.48.165}"
USER_="${ALPHA_USER:-ubuntu}"
KEY="${ALPHA_KEY:-$HOME/.ssh/alpha-lightsail.pem}"
DIR="${ALPHA_DIR:-/opt/alpha-discovery}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
YAML="$ROOT/config/accounts.yaml"
LANES="yield exploit deployment technical narrative"

remote() { ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 \
  -o BatchMode=yes "$USER_@$HOST" "$@"; }

# Exactly how systemd runs it. bin/alpha needs /etc/alpha/alpha.env, which is
# 640 root:ubuntu, so sourcing it by hand works in some shells and not others.
alpha() {
  remote "sudo systemd-run --quiet --wait --pipe --uid=ubuntu \
    --property=EnvironmentFile=/etc/alpha/alpha.env \
    --working-directory=$DIR $DIR/bin/alpha $*"
}

need_key() { [[ -f "$KEY" ]] || { echo "ssh key not found: $KEY (set ALPHA_KEY)" >&2; exit 1; }; }
handles_of() { grep -E '^  - handle:' "$1" | sed 's/.*: //'; }

usage() {
  cat <<'EOF'
roster.sh <cmd> [args]

  READ
    list                    the roster the SERVER is crawling right now
    local                   the roster in this checkout
    diff                    server vs local — run before and after a deploy
    check <handle>...       does the handle exist on X, and how is it spelt?
    status                  is capture healthy, and which accounts are stalest

  WRITE — local only. Nothing reaches the server until `deploy`.
    add <handle> <lane>     lane: yield exploit deployment technical narrative
    remove <handle>
    curated <handle> <lane> print the line to paste into CURATED, so the
                            account survives the next `alpha follows select`

  DEPLOY
    deploy                  copy config/accounts.yaml to the server and rebuild
                            the index. Shows the diff first.

    ssh [cmd...]            a shell (or one command) on the box

The next capture run picks up a new roster on its own — do NOT
`systemctl start alpha-capture` to hurry it, that collides with the timer.
Verify the handle before adding: a dead handle holds a rotation slot forever
and reports kept=0, which looks exactly like a merely quiet account.
EOF
}

cmd="${1:-}"; shift || true
case "$cmd" in

  list)   need_key; remote "grep -E '^  - handle:' $DIR/config/accounts.yaml | sed 's/.*: //'" ;;

  local)  handles_of "$YAML"; echo "--- $(handles_of "$YAML" | wc -l | tr -d ' ') accounts" ;;

  diff)
    need_key
    # Membership is what decides what gets crawled, so compare handle lists
    # rather than bytes: a comment reflow is not a roster change.
    diff <(remote "grep -E '^  - handle:' $DIR/config/accounts.yaml | sed 's/.*: //'" | tr 'A-Z' 'a-z' | sort) \
         <(handles_of "$YAML" | tr 'A-Z' 'a-z' | sort) \
      && echo "server and local agree ($(handles_of "$YAML" | wc -l | tr -d ' ') accounts)" ;;

  check)
    need_key
    [[ $# -gt 0 ]] || { echo "usage: roster.sh check <handle>..." >&2; exit 2; }
    # An unauthenticated GET is enough to separate the three cases that matter:
    # 404 = no such account, 200 = it exists. It cannot see protected or
    # suspended — for those, and for the spelling X actually uses, open the
    # profile. The point is only to catch the typo before it costs a slot.
    for h in "$@"; do
      h="${h#@}"
      code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 \
               -A 'Mozilla/5.0' "https://x.com/$h" || echo 000)
      case "$code" in
        200) echo "EXISTS     @$h   (open https://x.com/$h to confirm the spelling and that it posts)" ;;
        404) echo "NOT_FOUND  @$h   <- do not add this" ;;
        *)   echo "UNKNOWN    @$h   http $code — check by hand: https://x.com/$h" ;;
      esac
    done ;;

  add)
    handle="${1:?usage: roster.sh add <handle> <lane>}"; handle="${handle#@}"
    lane="${2:?lane required — one of: $LANES}"
    HANDLE="$handle" LANE="$lane" LANES="$LANES" python3 - "$YAML" <<'PY'
import os, re, sys
from pathlib import Path

path = Path(sys.argv[1])
handle, lane = os.environ["HANDLE"], os.environ["LANE"]
if lane not in os.environ["LANES"].split():
    sys.exit(f"unknown lane {lane!r} — one of: {os.environ['LANES']}")
if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
    sys.exit(f"{handle!r} is not a valid X handle")

text = path.read_text()
have = re.findall(r"^  - handle: (\S+)", text, re.M)
if handle.lower() in (h.lower() for h in have):
    sys.exit(f"@{handle} is already in the roster")

# Past ~40 the revisit interval (roster / 24 visits an hour) closes on
# window_hours and posts fall out of the window before we look. Load does NOT
# rise with roster size, so the cost is coverage, not rate limiting — the fix
# is to raise window_hours to 6 in `defaults:` first.
if len(have) + 1 > 40 and os.environ.get("ALPHA_FORCE") != "1":
    sys.exit(f"this would make {len(have)+1} accounts, past the ~40 ceiling at "
             f"window_hours=3. Raise window_hours to 6 in the defaults first, "
             f"then re-run with ALPHA_FORCE=1.")

entry = (f"  - handle: {handle}\n    tier: 1\n"
         f"    cadence_h: 0.8\n    signal_type: [{lane}]\n")

# The generator emits tier 1 sorted case-insensitively by handle. Insert in
# that same order so this file stays byte-comparable with what
# `alpha follows select` would produce, and so a diff shows one added block.
blocks = list(re.finditer(r"^  - handle: (\S+)\n(?:    .*\n)*", text, re.M))
at = next((b.start() for b in blocks if b.group(1).lower() > handle.lower()),
          blocks[-1].end())
text = text[:at] + entry + text[at:]
n = len(have) + 1
text = re.sub(r"^# \d+ accounts \(\d+ curated\)$",
              f"# {n} accounts ({n} curated)", text, count=1, flags=re.M)
path.write_text(text)
print(f"config/accounts.yaml: +@{handle} [{lane}]  ({n} accounts)")
PY
    echo
    echo "local only so far. Review, then: ./scripts/roster.sh deploy"
    git -C "$ROOT" --no-pager diff -- config/accounts.yaml ;;

  remove)
    handle="${1:?usage: roster.sh remove <handle>}"; handle="${handle#@}"
    HANDLE="$handle" python3 - "$YAML" <<'PY'
import os, re, sys
from pathlib import Path

path = Path(sys.argv[1]); handle = os.environ["HANDLE"]
text = path.read_text()
have = re.findall(r"^  - handle: (\S+)", text, re.M)
block = next((b for b in re.finditer(r"^  - handle: (\S+)\n(?:    .*\n)*", text, re.M)
              if b.group(1).lower() == handle.lower()), None)
if not block:
    sys.exit(f"@{handle} is not in the roster")
text = text[:block.start()] + text[block.end():]
n = len(have) - 1
text = re.sub(r"^# \d+ accounts \(\d+ curated\)$",
              f"# {n} accounts ({n} curated)", text, count=1, flags=re.M)
path.write_text(text)
print(f"config/accounts.yaml: -@{handle}  ({n} accounts)")
PY
    echo
    echo "local only so far. Review, then: ./scripts/roster.sh deploy"
    git -C "$ROOT" --no-pager diff -- config/accounts.yaml ;;

  curated)
    handle="${1:?usage: roster.sh curated <handle> <lane>}"; handle="${handle#@}"
    lane="${2:?lane required — one of: $LANES}"
    cat <<EOF
Add "$handle" to the "$lane" list in CURATED, lib/select_accounts.py:

    "$lane": [..., "$handle"],

Without this, \`alpha follows select -o config/accounts.yaml\` regenerates the
yaml from CURATED and drops @$handle — no error, no failed run, it just stops
being crawled.
EOF
    ;;

  deploy)
    need_key
    echo "roster change to deploy:"
    git -C "$ROOT" --no-pager diff -- config/accounts.yaml
    echo
    if [[ "${ALPHA_YES:-0}" != "1" ]]; then
      read -r -p "copy config/accounts.yaml to $HOST and rebuild the index? [y/N] " a
      [[ "$a" == y* || "$a" == Y* ]] || { echo "aborted"; exit 0; }
    fi
    scp -i "$KEY" -o StrictHostKeyChecking=accept-new \
      "$YAML" "$USER_@$HOST:$DIR/config/accounts.yaml"
    # The accounts table is DERIVED from this yaml and reconciled (not merely
    # upserted) on build, so this is what makes a removal actually leave
    # v_accounts and stop its follows voting in v_cofollows.
    alpha "index build"
    echo
    "$0" diff
    echo "the next capture run (<=10 min) uses it. Now commit and push both remotes." ;;

  status)
    need_key
    curl -sS "${ALPHA_DS:-https://44-219-48-165.sslip.io}/api/health" || true; echo
    echo "--- last 5 runs (read the OUTPUT, not the exit code) ---"
    remote "grep -E '^20' $DIR/vault/capture.log | tail -5"
    # Sorted newest-visit first, so the stale end is where an account that is
    # not being reached shows up — a newly added one clears it within ~2h.
    echo "--- stalest accounts ---"
    alpha "hwm --show" | tail -12 ;;

  ssh)
    need_key
    if [[ $# -eq 0 ]]; then ssh -i "$KEY" -o StrictHostKeyChecking=accept-new "$USER_@$HOST";
    else remote "$@"; fi ;;

  ""|-h|--help|help) usage ;;
  *) echo "unknown command: $cmd" >&2; usage >&2; exit 1 ;;
esac
