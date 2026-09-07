#!/usr/bin/env bash
# Daily follow-graph crawl, a slice of the roster per run.
#
# Deliberately NOT bundled into the digest and NOT into capture:
#
#   * a following list needs ~6-8 scrolls, so 40 accounts is 20-40 minutes of
#     wall clock — far past the capture timer's 10-minute window
#   * follow pages rate-limit harder than timelines, and this is the most
#     challenge-prone activity after login itself
#   * follows change slowly, so a full sweep every few days is plenty
#
# 8 accounts/day covers a 40-account roster in 5 days. It shares the X session
# with capture but NOT the page-load governor, so keep the slice small.
set -uo pipefail

ROOT="${ROOT:-/opt/alpha-discovery}"
VAULT="${VAULT:-$ROOT/vault}"
LOG="${LOG:-$VAULT/follows.log}"
ERR="${ERR:-$VAULT/follows.err}"
LOCK="$VAULT/.follows.lock"
SLICE="${FOLLOWS_SLICE:-8}"
MAX_PER_SEED="${FOLLOWS_MAX_PER_SEED:-400}"

log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }

mkdir -p "$VAULT"

# Capture is the priority; never fight it for the session. If it holds its
# lock, come back tomorrow rather than doubling the load on the account.
if [[ -s "$VAULT/.capture.lock" ]] && kill -0 "$(head -1 "$VAULT/.capture.lock" | tr -dc '0-9')" 2>/dev/null; then
  log "skip: capture is running"
  exit 0
fi

# A challenge disables capture; it must disable this too, and for the same
# reason — this is the more provocative of the two.
if [[ -f "$VAULT/.capture.disabled" ]]; then
  log "skip: .capture.disabled is set"
  exit 0
fi

exec 9<>"$LOCK"
if command -v flock >/dev/null 2>&1; then
  flock -n 9 || { log "skip: already running"; exit 0; }
fi
printf '%s\n' "$$" >&9
trap 'rm -f "$LOCK"' EXIT

# Session first. A logged-out crawl writes zeros and looks like a roster of
# private accounts, so do not even start without a confirmed session.
if ! "$ROOT/bin/alpha" session --quiet >/dev/null 2>&1; then
  log "FAILED: session not usable — not crawling"
  exit 2
fi

sleep $(( RANDOM % ${JITTER_MAX:-300} ))

start=$(date +%s)
out=$("$ROOT/bin/alpha" follows capture \
        --roster "$ROOT/config/accounts.yaml" \
        --limit "$SLICE" \
        --max-per-seed "$MAX_PER_SEED" \
        --headless 2>>"$ERR")
rc=$?
dur=$(( $(date +%s) - start ))

echo "$out" >> "$LOG"
edges=$(echo "$out" | sed -n 's/^\([0-9]\+\) edges.*/\1/p' | tail -1)

# Make the sweep queryable. Without this the follows sit in JSONL and every
# follow view reads empty — which is exactly what happened on the first full
# sweep, because capture (the only other caller) was paused for it.
if (( rc == 0 )); then
  "$ROOT/bin/alpha" index build >>"$LOG" 2>&1 \
    || log "warn: index build failed — follows captured but not queryable"
fi

case $rc in
  0) log "ok: rc=0 dur=${dur}s slice=$SLICE edges=${edges:-0}" ;;
  2) log "FAILED rc=2 dur=${dur}s — session died mid-crawl; refused to report zeros" ;;
  *) log "FAILED rc=$rc dur=${dur}s — see $ERR" ;;
esac
exit $rc
