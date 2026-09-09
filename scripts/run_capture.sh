#!/usr/bin/env bash
# Stage 1 only: capture into queue.jsonl. Writes no notes, calls no model.
#
# Everything references/scheduling.md claimed already existed and did not:
# a lockfile, startup jitter, active hours, a consecutive-failure counter with
# auto-disable, a capture.log line `alpha status` can grep, and — the one that
# actually mattered — a PRE-FLIGHT CHECK on .capture.disabled. Nothing read that
# file before a run, so the auto-disable it implements has never once stopped a
# run from starting.
set -uo pipefail                      # NOT -e: the exit code is the signal

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VAULT="${VAULT:-$ROOT/vault}"
LOG="$VAULT/capture.log"; ERR="$VAULT/capture.err"
LOCK="$VAULT/.capture.lock"; FAILS="$VAULT/.capture.failures"
DISABLED="$VAULT/.capture.disabled"
ACTIVE_HOURS="${ACTIVE_HOURS:-}"      # e.g. 6-23; empty = always
# Jitter must stay well inside the run interval. At a 10-minute cadence a
# 15-minute sleep left the oneshot service permanently `activating`, which
# blocks its OWN timer from ever scheduling again — the crawl stops with every
# unit still reporting healthy. systemd's RandomizedDelaySec already spreads the
# start; this is a second, smaller nudge.
JITTER_MAX="${JITTER_MAX:-120}"
MAX_FAIL="${MAX_FAIL:-5}"
MAX_MINUTES="${MAX_MINUTES:-90}"
WINDOW_HOURS="${WINDOW_HOURS:-10}"
# A pooled cycle sweeps every DUE account rather than a fixed slice, so it can
# run long. It must still finish inside the timer interval: a oneshot that is
# still active when its timer fires blocks its own next scheduling, which is the
# same failure as JITTER_MAX near the interval and looks completely healthy from
# systemctl. Keep this comfortably under 10 minutes.
POOL_MAX_MINUTES="${POOL_MAX_MINUTES:-8}"

# Pool mode is opt-in AND requires the config to exist; either alone is a
# misconfiguration that should fall through to the single-session path rather
# than fail the run.
POOL=0
if [[ -f "$ROOT/config/sessions.yaml" ]] && [[ "${USE_POOL:-0}" == "1" ]]; then
  POOL=1
fi
STALE_MIN=$(( MAX_MINUTES + 20 ))

mkdir -p "$VAULT/state"
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >> "$LOG"; }

# Notify on EVERY exit, not just the successful one. The failures worth waking
# up for — a challenge, a dead session — used to `exit` before the notify at the
# bottom of this script was ever reached, so the alerting was silent in exactly
# the cases it existed for.
finish() {
  local code=$1 why="${2:-}"
  [[ -n "$why" ]] && ALPHA_ALERT="$why" "$ROOT/bin/alpha" notify run --force >>"$LOG" 2>&1 || true
  exit "$code"
}

# 1. pre-flight — the guard that did not exist
if [[ -f "$DISABLED" ]]; then
  reason="$(head -c 120 "$DISABLED" 2>/dev/null | tr -d '\n')"
  log "skip: disabled ($reason)"
  # Alert once an hour rather than every 10 minutes: a disabled crawl needs a
  # human, and six identical pings an hour is how a channel gets muted.
  stamp="$VAULT/.disabled_notified"
  if [[ ! -f "$stamp" ]] || [[ -n "$(find "$stamp" -mmin +60 2>/dev/null)" ]]; then
    touch "$stamp"
    finish 0 "DISABLED — capture refused. $reason"
  fi
  exit 0
fi
rm -f "$VAULT/.disabled_notified" 2>/dev/null

# 2. active hours. Hours are UTC, and the window MAY WRAP MIDNIGHT: this roster
#    is mostly US-based, whose active stretch is roughly 13:00-05:00 UTC, so any
#    useful quiet window has to cross 00:00. The old test was
#    `h < lo || h > hi`, which for a wrapping window like 2-6 skips every hour
#    of the day — the knob could only ever express a daytime window, and
#    ACTIVE_HOURS=6-23 blanked capture over exactly the hours this roster posts
#    most (72 runs skipped in under two days).
if [[ -n "$ACTIVE_HOURS" ]]; then
  h=$(date -u +%-H); lo=${ACTIVE_HOURS%-*}; hi=${ACTIVE_HOURS#*-}
  if (( lo <= hi )); then
    (( h >= lo && h <= hi )) || { log "skip: hour ${h}Z outside ${ACTIVE_HOURS} UTC"; exit 0; }
  else
    (( h >= lo || h <= hi )) || { log "skip: hour ${h}Z outside ${ACTIVE_HOURS} UTC"; exit 0; }
  fi
fi

# 3. lock. flock where available; PID+mtime fallback so a stock macOS box works.
holder=""
[[ -s "$LOCK" ]] && holder="$(head -1 "$LOCK" 2>/dev/null | tr -dc '0-9')"
if [[ -n "$holder" ]] && kill -0 "$holder" 2>/dev/null; then
  if [[ -n "$(find "$LOCK" -mmin +$STALE_MIN 2>/dev/null)" ]]; then
    log "reaping stale lock pid $holder"; kill -TERM "$holder" 2>/dev/null; sleep 1
  else
    log "skip: running pid $holder"; exit 0
  fi
fi
# 9<> opens read-write WITHOUT truncating, so a concurrent starter can still read
# the pid we are about to write.
exec 9<>"$LOCK"
if command -v flock >/dev/null 2>&1; then
  flock -n 9 || { log "skip: already running"; exit 0; }
fi
printf '%s\n' "$$" >&9
trap 'rm -f "$LOCK"' EXIT

# 4. session preflight, with ONE autonomous re-login attempt.
#    Storing credentials here is a deliberate trade: these are burner accounts
#    with no 2FA, so the blast radius of the file is one throwaway login, and the
#    alternative is a human at a browser every time X rotates a session. If the
#    re-login is ALSO refused we stop — a second attempt against a challenge is
#    how a challenge becomes a ban.
CREDS="${CREDS:-$ROOT/secrets/x.creds.json}"
RELOGIN_STAMP="$VAULT/state/.relogin.last"
RELOGIN_COOLDOWN_MIN="${RELOGIN_COOLDOWN_MIN:-60}"
# Under the pool this one check would only ever describe ONE member, and the
# member it describes is whichever $ALPHA_X_STORAGE_STATE happens to point at.
# Per-session health is cycle.py's job: a dead shard fails, is stamped in
# state/sessions.json, and quarantines itself after 3 strikes while the rest of
# the roster keeps being captured. A cycle only reports failure when EVERY shard
# failed, which is what still raises the red alert here.
if (( POOL )); then
  pre=0
  log "pool mode: per-session health via cycle.py (vault/state/sessions.json)"
else
  "$ROOT/bin/alpha" session --quiet >/dev/null 2>&1
  pre=$?
fi

# Do not hammer X's login endpoint. Measured on this host: a re-login attempt
# came back "We've temporarily limited your login. Please try again later." —
# a rate limit on LOGIN itself, not a captcha and not bad credentials. The
# timer fires 6x/hour, so a genuinely dead session used to mean up to 5 login
# attempts inside an hour before the consecutive-failure auto-disable caught
# it, which is precisely how a temporary limit is extended into a long one.
# One attempt per cooldown window; the run still fails and still alerts.
relogin_allowed=1
if [[ -f "$RELOGIN_STAMP" ]]; then
  last=$(cat "$RELOGIN_STAMP" 2>/dev/null || echo 0)
  age_min=$(( ( $(date -u +%s) - ${last:-0} ) / 60 ))
  if (( age_min < RELOGIN_COOLDOWN_MIN )); then
    relogin_allowed=0
    (( pre != 0 )) && log "session dead — re-login on cooldown (${age_min}m of ${RELOGIN_COOLDOWN_MIN}m); not retrying"
  fi
fi

if (( pre != 0 )) && (( relogin_allowed )) && [[ -s "$CREDS" ]]; then
  mkdir -p "$VAULT/state"; date -u +%s > "$RELOGIN_STAMP"
  # Autonomous recovery. `alpha login` writes a Playwright PROFILE, so on a
  # server the profile is then exported to the storage_state the capture
  # actually reads — without that export the login succeeds and the next run
  # still fails, which is exactly what happened here.
  log "session dead — attempting autonomous re-login"
  if "$ROOT/bin/alpha" login --credentials "$CREDS" --keep --timeout 120 \
       >>"$LOG" 2>>"$ERR"; then
    if [[ -n "${ALPHA_X_STORAGE_STATE:-}" ]]; then
      if "$ROOT/bin/alpha" session export -o "$ALPHA_X_STORAGE_STATE" >>"$LOG" 2>&1; then
        log "re-login OK — storage_state refreshed"
      else
        log "re-login OK but EXPORT FAILED — capture will still fail"
      fi
    else
      log "re-login OK"
    fi
  else
    log "re-login FAILED — see $ERR and $ROOT/login-state.png"
  fi
fi

# Only re-verify if a re-login was actually attempted. When the first check
# already passed, this second call could not confirm anything — it could only
# fail, and a transient failure here aborted the run and fired a red alert on a
# session that was fine (observed 06:52Z; the same cookie then passed 8
# consecutive checks).
if (( pre == 0 )); then
  rc=0
else
  "$ROOT/bin/alpha" session --quiet >/dev/null 2>&1
  rc=$?
fi
if (( rc != 0 )); then
  if (( rc == 3 )); then
    echo "challenged $(date -u +%FT%TZ)" > "$DISABLED"
    log "FAILED preflight rc=3 SESSION_CHALLENGED — DISABLED, re-login then rm $DISABLED"
    finish "$rc" "CHALLENGED — X flagged the session. Capture disabled; do not retry."
  fi
  log "FAILED preflight rc=$rc — session dead, run: alpha login"
  finish "$rc" "session dead (rc=$rc) and auto re-login did not recover it"
fi

# 5. jitter, then run
sleep $(( RANDOM % JITTER_MAX ))
t0=$(date +%s)

# LAYER=search  cheap hourly tripwire: 7 batched from: queries cover 25 accounts
#               in 7 page loads. Search is a strict subset of the timeline sweep
#               (5/11 vs 11/11 measured on a gold window) and its index lags
#               newest-first, so it finds most things fast and must not be the
#               only pass.
# LAYER=timeline authoritative sweep, one page load per account. Slower, complete.
# Both share vault/state/hwm.json, so neither re-captures the other's posts.
LAYER="${LAYER:-timeline}"
if [[ "$LAYER" == "search" ]]; then
  VAULT="$VAULT" "$ROOT/bin/alpha" capture --tier 3 \
      --since "$WINDOW_HOURS" >>"$LOG" 2>>"$ERR"
elif (( POOL )); then
  # Multi-session fan-out. Opt-in via USE_POOL=1: `cycle` spawns one worker
  # PROCESS per session, which is the right shape for several logins on several
  # IPs and needless overhead for one. With a single session the direct
  # `timeline` path below does the same work without the subprocess layer.
  #
  # NOTE the knob that changes meaning here. The single-session path below takes
  # a fixed SLICE of the most-overdue accounts, so the revisit interval is
  # roster/(SLICE x 6). A cycle instead takes everything overdue against its own
  # cadence_h, so under the pool CADENCE_H IS THE REVISIT CONTROL and SLICE does
  # nothing. Leaving cadence at the single-session 0.8h would have every session
  # sweep its whole shard every 10 minutes.
  #
  # --headless is required on a server exactly as it is below; without it the
  # workers try to open a display that is not there and every shard fails.
  VAULT="$VAULT" "$ROOT/bin/alpha" cycle --due-only --headless \
      --window-hours "$WINDOW_HOURS" --max-minutes "$POOL_MAX_MINUTES" \
      >>"$LOG" 2>>"$ERR"
else
  # SLICE: take only the N most-overdue accounts per run. The timer fires every
  # 10 minutes, so 20 accounts at 4-per-run means each is visited about every 50
  # minutes for 576 loads/day — a fifth of what visiting all 20 every 10 minutes
  # would cost, and under the governor's rolling-hour ceiling either way.
  # --storage-state is REQUIRED on a server: without it `timeline` falls back to
  # a local Playwright profile that does not exist there, and every run fails in
  # about a second. The env var is set in /etc/alpha/alpha.env.
  VAULT="$VAULT" "$ROOT/bin/alpha" timeline --due-only \
      --limit "${SLICE:-4}" --headless \
      ${ALPHA_X_STORAGE_STATE:+--storage-state "$ALPHA_X_STORAGE_STATE"} \
      --window-hours "$WINDOW_HOURS" --max-minutes "$MAX_MINUTES" \
      >>"$LOG" 2>>"$ERR"
fi
rc=$?; dur=$(( $(date +%s) - t0 ))

# 6. failure counter + auto-disable
n=$(cat "$FAILS" 2>/dev/null || echo 0)
case $rc in
  0) echo 0 > "$FAILS" ;;
  3) echo "challenged $(date -u +%FT%TZ)" > "$DISABLED"
     log "FAILED rc=3 SESSION_CHALLENGED — DISABLED, re-login then rm $DISABLED" ;;
  *) n=$(( n + 1 )); echo "$n" > "$FAILS"
     if (( n >= MAX_FAIL )); then
       echo "$n consecutive failures $(date -u +%FT%TZ)" > "$DISABLED"
       log "FAILED rc=$rc — $n in a row, DISABLED"
     fi ;;
esac

s=$(cat "$VAULT/state/last_run.json" 2>/dev/null | tr -d '\n')
[[ -z "$s" ]] && s=$(cat "$VAULT/state/last_cycle.json" 2>/dev/null | tr -d '\n')
if (( rc == 0 )); then log "ok: rc=0 dur=${dur}s $s"; else log "FAILED rc=$rc dur=${dur}s fails=$n $s"; fi

# 7. retention, inside the lock so it cannot race a capture
# Rebuild the index, or Datasette serves a stale DB for ever. Nothing else did
# this: the UI unit runs datasette directly and never builds, so every figure in
# the UI was only current because a human had run `index build` by hand. The
# build is derived entirely from the JSONL and preserves the non-derived tables
# (review / opportunities / stories), so it is safe to run every cycle.
(( rc == 0 )) && "$ROOT/bin/alpha" index build >>"$LOG" 2>&1
(( rc == 0 )) && "$ROOT/bin/alpha" prune --keep-days "${KEEP_DAYS:-14}" >>"$LOG" 2>&1

# 7b. Signal the note pass. Touching this file is the ONLY thing capture does
# about notes: alpha-notes.path watches it and systemd starts the service, so
# the model runs the moment posts land WITHOUT capture waiting on an API call.
# "No model runs in the crawl" survives — the crawl only writes a filename.
#
# Only when the run actually captured something. A trigger on an empty run
# would spend a wake-up to discover there is nothing to do.
if (( rc == 0 )); then
  captured=$(python3 -c "import json,sys;print(json.load(open('$VAULT/state/last_run.json')).get('posts',0))" 2>/dev/null || echo 0)
  if [[ "${captured:-0}" -gt 0 ]]; then
    mkdir -p "$VAULT/state"
    printf '{"run_id":%s,"posts":%s,"at":"%s"}\n' \
      "$(python3 -c "import json;print(json.dumps(json.load(open('$VAULT/state/last_run.json')).get('run_id')))" 2>/dev/null || echo null)" \
      "$captured" "$(date -u +%FT%TZ)" > "$VAULT/state/notes-trigger"
    log "notes: triggered ($captured new post(s))"
  fi
fi

# 8. tell Telegram. Quiet on an uneventful run, loud on failure or recovery, so
#    the channel stays worth reading.
if (( rc == 0 )); then
  # --force: report EVERY capture. A run that found nothing still proves the
  # crawl is alive, and that is exactly what a silently dead timer hides.
  "$ROOT/bin/alpha" notify run --force >>"$LOG" 2>&1 || true
else
  ALPHA_ALERT="capture exited $rc" "$ROOT/bin/alpha" notify run --force >>"$LOG" 2>&1 || true
fi
exit $rc
