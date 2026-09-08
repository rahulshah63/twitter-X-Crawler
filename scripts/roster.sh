#!/usr/bin/env bash
# Narrow CLI over the capture roster — config/accounts.yaml, the ONLY file the
# crawler reads. Read-first.
#
# TWO WAYS IN, and you need exactly one of them:
#
#   token   export ALPHA_ROSTER_TOKEN=…   no ssh key, no shell on the box.
#           add/remove go straight to the server's yaml through the write API,
#           which rebuilds the index itself. This is what you hand a colleague.
#
#   ssh key ALPHA_KEY=~/.ssh/alpha-lightsail.pem
#           edits this checkout, then `deploy` ships it. This is the path that
#           keeps git and the server in step, so it is the operator's path.
#
# Pick explicitly with ALPHA_MODE=api|ssh; the default is api when a token is
# set, ssh otherwise. `check` needs neither — x.com is public.
#
#   ./scripts/roster.sh check newaccount           404 = do not add it
#   ./scripts/roster.sh add   newaccount yield
#   ./scripts/roster.sh deploy                     (ssh mode only)
#
# THE DRIFT TO KNOW ABOUT: in token mode the server's yaml changes and this
# git repo does not. `pull` (ssh mode) copies the server's roster back so it can
# be committed. And neither mode touches CURATED in lib/select_accounts.py —
# `alpha follows select` regenerates the yaml from CURATED and would drop
# anything added here, with no error. `roster.sh curated` prints the line.
set -euo pipefail

HOST="${ALPHA_HOST:-44.219.48.165}"
USER_="${ALPHA_USER:-ubuntu}"
KEY="${ALPHA_KEY:-$HOME/.ssh/alpha-lightsail.pem}"
DIR="${ALPHA_DIR:-/opt/alpha-discovery}"
API="${ALPHA_API_BASE:-https://44-219-48-165.sslip.io/api}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
YAML="$ROOT/config/accounts.yaml"
LANES="yield exploit deployment technical narrative"
MODE="${ALPHA_MODE:-$([[ -n "${ALPHA_ROSTER_TOKEN:-}" ]] && echo api || echo ssh)}"

remote() { ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 \
  -o BatchMode=yes "$USER_@$HOST" "$@"; }

# Exactly how systemd runs it. bin/alpha needs /etc/alpha/alpha.env, which is
# 640 root:ubuntu, so sourcing it by hand works in some shells and not others.
alpha() {
  remote "sudo systemd-run --quiet --wait --pipe --uid=ubuntu \
    --property=EnvironmentFile=/etc/alpha/alpha.env \
    --working-directory=$DIR $DIR/bin/alpha $*"
}

api() {  # api <METHOD> <path> [json]
  curl -sS -X "$1" "$API$2" \
    -H "Authorization: Bearer ${ALPHA_ROSTER_TOKEN:?ALPHA_ROSTER_TOKEN is not set}" \
    ${3:+-H "Content-Type: application/json" -d "$3"}
}

need_key()  { [[ -f "$KEY" ]] || { echo "ssh key not found: $KEY — set ALPHA_KEY, or use token mode (ALPHA_ROSTER_TOKEN)" >&2; exit 1; }; }
need_ssh()  { [[ "$MODE" == "ssh" ]] || { echo "'$1' needs the ssh key (ALPHA_MODE=ssh). Token mode edits the server directly and has nothing to deploy." >&2; exit 1; }; }
py()        { python3 "$ROOT/lib/roster_edit.py" "$@"; }
handles_of(){ grep -E '^  - handle:' "$1" | sed 's/.*: //'; }

usage() {
  cat <<'EOF'
roster.sh <cmd> [args]        mode: token (ALPHA_ROSTER_TOKEN) or ssh key

  READ
    list                    the roster the SERVER is crawling      both modes
    check <handle>...       does x.com serve this handle?          no creds
    status                  api health + last runs + stalest       both modes
    local                   the roster in this checkout            ssh
    diff                    server vs local                        ssh

  WRITE
    add <handle> <lane>     lane: yield exploit deployment technical narrative
    remove <handle>
                            token mode: applied on the server immediately.
                            ssh mode:   local only, until `deploy`.

  SHIP / RECONCILE          ssh only
    deploy                  copy this checkout's yaml to the server + reindex
    pull                    copy the SERVER's yaml back here, to commit it
    curated <handle> <lane> the CURATED line to paste, so the account
                            survives the next `alpha follows select`
    ssh [cmd...]            a shell (or one command) on the box

The next capture run picks up a new roster on its own — do NOT
`systemctl start alpha-capture` to hurry it, that collides with the timer.
EOF
}

cmd="${1:-}"; shift || true
case "$cmd" in

  check)
    [[ $# -gt 0 ]] || { echo "usage: roster.sh check <handle>..." >&2; exit 2; }
    # Needs no credential at all: an unauthenticated GET separates the case that
    # has actually bitten (404, no such account) from the rest. It cannot see
    # suspended, protected or dormant — open the profile for those.
    py check "$@" ;;

  list)
    if [[ "$MODE" == "api" ]]; then
      # No f-strings and no backslashes: inside a single-quoted shell string a
      # \" stays a literal backslash and python dies with a SyntaxError, which
      # is exactly how this shipped broken the first time.
      api GET /roster | python3 -c 'import json, sys
d = json.load(sys.stdin)
if "accounts" not in d:
    sys.exit("api: " + json.dumps(d))
for a in d["accounts"]:
    print("%-22s %s" % (a["handle"], a.get("signal_type", "")))
print("--- %d accounts (server)" % d["count"])'
    else
      need_key
      remote "grep -E '^  - handle:' $DIR/config/accounts.yaml | sed 's/.*: //'"
    fi ;;

  local)  need_ssh local; py list ;;

  diff)
    need_ssh diff; need_key
    # Membership decides what gets crawled, so compare handle lists rather than
    # bytes: a comment reflow is not a roster change.
    diff <(remote "grep -E '^  - handle:' $DIR/config/accounts.yaml | sed 's/.*: //'" | tr 'A-Z' 'a-z' | sort) \
         <(handles_of "$YAML" | tr 'A-Z' 'a-z' | sort) \
      && echo "server and local agree ($(handles_of "$YAML" | wc -l | tr -d ' ') accounts)" ;;

  add)
    handle="${1:?usage: roster.sh add <handle> <lane>}"; handle="${handle#@}"
    lane="${2:?lane required — one of: $LANES}"
    if [[ "$MODE" == "api" ]]; then
      api POST /roster "{\"op\":\"add\",\"handle\":\"$handle\",\"lane\":\"$lane\"${ALPHA_FORCE:+,\"force\":true}}"
      echo
      echo "applied on the server. This checkout is now behind — whoever holds"
      echo "the key should run: ./scripts/roster.sh pull && git commit"
    else
      py add "$handle" --lane "$lane" ${ALPHA_FORCE:+--force}
      echo
      echo "local only so far. Review, then: ./scripts/roster.sh deploy"
      git -C "$ROOT" --no-pager diff -- config/accounts.yaml
    fi ;;

  remove)
    handle="${1:?usage: roster.sh remove <handle>}"; handle="${handle#@}"
    if [[ "$MODE" == "api" ]]; then
      api POST /roster "{\"op\":\"remove\",\"handle\":\"$handle\"}"
      echo
      echo "applied on the server. Run \`roster.sh pull\` with the key to commit it."
    else
      py remove "$handle"
      echo
      echo "local only so far. Review, then: ./scripts/roster.sh deploy"
      git -C "$ROOT" --no-pager diff -- config/accounts.yaml
    fi ;;

  deploy)
    need_ssh deploy; need_key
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

  pull)
    need_ssh pull; need_key
    # Token-mode edits land on the server only. This is how they get back into
    # git, which is what the plugin installs from.
    scp -i "$KEY" -o StrictHostKeyChecking=accept-new \
      "$USER_@$HOST:$DIR/config/accounts.yaml" "$YAML"
    git -C "$ROOT" --no-pager diff --stat -- config/accounts.yaml
    git -C "$ROOT" diff --quiet -- config/accounts.yaml \
      && echo "already in step with the server" \
      || echo "server roster copied in — review, commit, and push both remotes." ;;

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

  status)
    curl -sS "$API/health" || true; echo
    if [[ "$MODE" == "ssh" ]]; then
      need_key
      echo "--- last 5 runs (read the OUTPUT, not the exit code) ---"
      remote "grep -E '^20' $DIR/vault/capture.log | tail -5"
      # Sorted newest-visit first, so the stale end is where an account that is
      # not being reached shows up — a newly added one clears it within ~2h.
      echo "--- stalest accounts ---"
      alpha "hwm --show" | tail -12
    fi ;;

  ssh)
    need_ssh ssh; need_key
    if [[ $# -eq 0 ]]; then ssh -i "$KEY" -o StrictHostKeyChecking=accept-new "$USER_@$HOST";
    else remote "$@"; fi ;;

  ""|-h|--help|help) usage; echo; echo "mode: $MODE" ;;
  *) echo "unknown command: $cmd" >&2; usage >&2; exit 1 ;;
esac
