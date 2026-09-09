#!/usr/bin/env bash
# Post-capture note pass: LLM judgment over posts the crawl already captured.
#
# Deliberately NOT inside run_capture.sh:
#
#   * "No model runs in the crawl" is the founding invariant. Capture stays
#     deterministic and cheap; judgment is invoked afterwards, on its own clock.
#   * an API call inside the 10-minute capture window can outlast it, and a
#     oneshot still running when its timer fires blocks its own timer — the
#     same failure as JITTER_MAX near the interval.
#   * this one costs money per post. It needs its own budget and its own
#     failure mode, not capture's.
#
# Idempotent: --new-only skips anything already in posts.jsonl, so a re-run
# after a crash costs nothing and a missed run just catches up.
set -uo pipefail

ROOT="${ROOT:-/opt/alpha-discovery}"
VAULT="${VAULT:-$ROOT/vault}"
LOG="${LOG:-$VAULT/notes.log}"
ERR="${ERR:-$VAULT/notes.err}"
LOCK="$VAULT/.notes.lock"

# Wide on purpose. Every trigger sweeps the window and --new-only drops what is
# already noted, so a missed event (box rebooted, service masked, this pass
# still running) self-heals on the NEXT post to arrive. That is what replaces a
# catch-up timer.
WINDOW="${NOTES_WINDOW:-6 hours}"
LIMIT="${NOTES_LIMIT:-12}"             # hard cap per run — this is the cost dial
REPAIR="${NOTES_REPAIR:-2}"
SLEEP="${NOTES_SLEEP:-1.5}"            # between posts, for rate limits

log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
mkdir -p "$VAULT"


# ── alerting ─────────────────────────────────────────────────────────────
# This stage had NO telegram path at all: a dead LLM key stopped the note pass
# while capture went on reporting green, and nothing anywhere said so. `--key`
# caps a persistent fault at one ping an hour — this runs on every capture that
# lands posts, so an uncapped alert would be six an hour until the channel is
# muted, and a muted channel is how the message that matters gets missed.
ALERT_COOLDOWN_MIN="${ALERT_COOLDOWN_MIN:-60}"
alert()  { VAULT="$VAULT" "$ROOT/bin/alpha" notify alert --key "$1" \
             --once-per "$ALERT_COOLDOWN_MIN" --text "$2" >>"$LOG" 2>&1 || true; }
unalert() { VAULT="$VAULT" "$ROOT/bin/alpha" notify clear-alert --key "$1" \
             >/dev/null 2>&1 || true; }

# ── gates ────────────────────────────────────────────────────────────────
if [[ -e "$VAULT/.capture.disabled" ]]; then
  log "skip: capture is disabled (challenge) — not spending tokens on a stalled crawl"
  exit 0
fi

# mkdir is atomic on every platform; `flock` is not (absent on macOS, where
# `if ! flock -n 9` succeeded and the run reported "already running" — a gate
# that lies about why it skipped is worse than no gate).
LOCKDIR="$VAULT/.notes.lock.d"
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  prev=$(cat "$LOCKDIR/pid" 2>/dev/null | tr -dc '0-9')
  if [[ -n "$prev" ]] && kill -0 "$prev" 2>/dev/null; then
    log "skip: a note pass is already running (pid $prev)"
    exit 0
  fi
  log "warn: clearing a stale lock from pid ${prev:-unknown}"
  rm -rf "$LOCKDIR"; mkdir -p "$LOCKDIR"
fi
echo $$ > "$LOCKDIR/pid"
trap 'rm -rf "$LOCKDIR"' EXIT

if [[ -z "${ALPHA_LLM_MODEL:-}" ]]; then
  log "ERROR: ALPHA_LLM_MODEL is unset — set it in /etc/alpha/alpha.env"
  alert notes-config "🔴 <b>note pass cannot run</b> — ALPHA_LLM_MODEL is unset in /etc/alpha/alpha.env. Capture is unaffected and still green; posts are accumulating unnoted."
  exit 2
fi
# The `fixture` provider replays recorded replies and needs no credential —
# it is how this path is exercised in CI and offline.
if [[ "${ALPHA_LLM_PROVIDER:-openai}" != "fixture" ]] \
   && [[ -z "${ALPHA_LLM_API_KEY:-}${OPENAI_API_KEY:-}${ANTHROPIC_API_KEY:-}${ALPHA_LLM_KEY_FILE:-}" ]]; then
  log "ERROR: no LLM API key in the environment"
  alert notes-config "🔴 <b>note pass cannot run</b> — no LLM API key in the environment. Capture is unaffected and still green; posts are accumulating unnoted."
  exit 2
fi

# ── run ──────────────────────────────────────────────────────────────────
count_notes() { find "$VAULT/posts" -name '*.md' 2>/dev/null | wc -l | tr -d ' '; }
before=$(count_notes)
CAND="$(mktemp)"; trap 'rm -f "$CAND"; rm -rf "$LOCKDIR"' EXIT

"$ROOT/bin/alpha" notes prep --db --window "$WINDOW" --new-only --limit "$LIMIT" \
  > "$CAND" 2>>"$ERR"
n=$(python3 -c "import json,sys;print(len(json.load(open('$CAND'))))" 2>/dev/null || echo 0)

if [[ "$n" -eq 0 ]]; then
  log "ok: nothing new in the last $WINDOW"
  exit 0
fi

trigger=$(cat "$VAULT/state/notes-trigger" 2>/dev/null | tr -d '\n')
log "start: $n candidate(s), model=${ALPHA_LLM_MODEL} provider=${ALPHA_LLM_PROVIDER:-openai} trigger=${trigger:-manual}"
# stderr is TEE'd: the per-post progress belongs in notes.err, but the
# `analysed N/M · T tokens, C from cache` summary is the only record of what a
# run cost and it was going only to the error file, where nobody looks.
"$ROOT/bin/alpha" notes analyze --repair "$REPAIR" --sleep "$SLEEP" --write \
  < "$CAND" >>"$LOG" 2> >(tee -a "$ERR" | grep -E "^analysed " >>"$LOG")
rc=$?

# The note tables are derived; rebuild them every pass so the views are never
# behind. They live in index.db, which Datasette is already serving.
"$ROOT/bin/alpha" notes index >>"$LOG" 2>>"$ERR"
"$ROOT/bin/alpha" notes doctor >>"$LOG" 2>>"$ERR"

# Count before and after rather than `find -newermt`: that flag is GNU-only and
# on a host without it the run reported notes_written=0 while five notes had
# just landed. A wrong zero in the log is the failure this project keeps hitting.
after=$(count_notes)
written=$(( after - before ))
log "done: rc=$rc candidates=$n notes_written=$written notes_total=$after"
if (( rc != 0 )); then
  alert notes-run "🔴 <b>note pass failed</b> · exit $rc · $n candidate(s), $written written. Capture is unaffected. See vault/notes.err"
elif [[ "$written" -eq 0 && "$n" -gt 0 ]]; then
  # Analysed but produced nothing: the model answered and every answer was
  # rejected by the validator, which is a contract problem, not an outage.
  log "WARNING: $n candidates analysed but no note written — check $ERR and vault/notes_skipped.jsonl"
  alert notes-empty "🟡 <b>note pass wrote nothing</b> · $n candidate(s) analysed, 0 notes. Likely validation rejects — see vault/notes_skipped.jsonl"
else
  # Clear the cooldowns on a good pass, so a relapse alerts at once instead of
  # being swallowed by a stale suppression window.
  unalert notes-run; unalert notes-empty; unalert notes-config
fi
exit "$rc"
