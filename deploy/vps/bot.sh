#!/usr/bin/env bash
# Always-on listener for the digest's Telegram buttons (job-hunt-bot.service runs this).
#
# Two jobs, kept apart so a button press never races the daily run:
#   1. LISTEN: `hunt bot poll` in a small container long-polls Telegram, answers each press at once,
#      applies Applied / Not interested (database only) and queues the heavy ones (CV, PDF, cover letter).
#      It never touches the vault. It exits 10 as soon as it queued a press, 0 after a quiet spell.
#   2. WORK: `hunt.sh bot` runs the queued presses. hunt.sh takes the same lock as the daily run and the PDF
#      pass, pulls the vault, acts in a container, then commits and pushes only "Job Hunt/".
#
# Both run in the background and this loop `wait`s on them, so a TERM from systemd is handled at once:
# the poll container is stopped, the work pass is told to stop (hunt.sh stops its own container and keeps the
# lock until it has exited), and this script exits 0 so a normal stop never fires the unit's OnFailure.
# Listening never pauses while a pass runs or backs off, and a press that arrives during a pass gets one
# follow-up pass right after it. A poll or a pass that fails FAIL_LIMIT times in a row ends this script with
# exit 1: systemd restarts it, and a crash loop reaches OnFailure (the Telegram alert).
#
# The deploy key and the lock stay with hunt.sh; this script holds neither.
set -uo pipefail   # no -e on purpose: one failed poll or pass must not end the loop

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HUNT_SH="${JOB_HUNT_HUNT_SH:-$HERE/hunt.sh}"
STATE="${JOB_HUNT_STATE:-/var/lib/job-hunt/state}"
ENV_FILE="${JOB_HUNT_ENV_FILE:-/etc/job-hunt/job-hunt.env}"
IMAGE=job-hunt:latest
NAME=job-hunt-bot-poll
POLL_SECONDS="${POLL_SECONDS:-240}"
POLL_RETRY="${POLL_RETRY:-10}"       # seconds to pause after a failed poll
WORK_RETRY="${WORK_RETRY:-60}"       # seconds before a failed pass is tried again (listening carries on)
FAIL_LIMIT="${FAIL_LIMIT:-3}"        # this many failures in a row end the script with exit 1
STOP_TIMEOUT="${STOP_TIMEOUT:-10}"   # seconds docker gives the poll container to stop

POLL_PID=""
WORK_PID=""
TIMER_PID=""      # a running `sleep` while a failed pass backs off
NEED_WORK=1       # at start, run once: a crash may have left presses queued
POLL_FAILS=0
WORK_FAILS=0

log() { echo "job-hunt[bot-poll] $(date -u +%FT%TZ) $*"; }

# A pause the TERM trap can interrupt (a foreground sleep would defer the trap until it ended).
nap() { sleep "$1" & wait $!; }

stop_children() {
  if [ -n "$POLL_PID" ]; then
    docker stop -t "$STOP_TIMEOUT" "$NAME" >/dev/null 2>&1 || true
  fi
  if [ -n "$WORK_PID" ]; then
    kill -TERM "$WORK_PID" 2>/dev/null || true
    wait "$WORK_PID" 2>/dev/null   # hunt.sh stops its container and keeps the lock until it has exited
  fi
  [ -z "$TIMER_PID" ] || kill "$TIMER_PID" 2>/dev/null || true
}

on_term() {
  log "stopping"
  stop_children
  exit 0
}
trap on_term TERM INT

start_poll() {
  # A container orphaned by a killed poll must not block the name.
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  # Secrets: the env file is mounted read-only as /app/.env, read by python-dotenv, like hunt.sh does.
  docker run --rm --init --name "$NAME" --memory 512m --cpus 0.5 \
    -v "$ENV_FILE":/app/.env:ro \
    -v "$STATE":/app/state \
    "$IMAGE" python -m src.cli hunt bot poll --seconds "$POLL_SECONDS" &
  POLL_PID=$!
}

start_work() {
  # One pass at a time, and none while a failed pass is backing off. NEED_WORK stays set until one starts.
  [ -z "$WORK_PID" ] && [ -z "$TIMER_PID" ] && [ "$NEED_WORK" = 1 ] || return 0
  NEED_WORK=0
  "$HUNT_SH" bot &
  WORK_PID=$!
}

give_up() {
  log "$1; exiting so systemd restarts me (and alerts if it keeps happening)"
  stop_children
  exit 1
}

on_poll_exit() {
  local rc=$1
  POLL_PID=""
  case "$rc" in
    0) POLL_FAILS=0 ;;                           # a quiet spell: poll again
    10) POLL_FAILS=0; NEED_WORK=1 ;;             # a press was queued: run the work
    *)
      POLL_FAILS=$((POLL_FAILS + 1))
      NEED_WORK=1                                # it may have queued something before it failed
      log "poll exited $rc ($POLL_FAILS in a row)"
      [ "$POLL_FAILS" -lt "$FAIL_LIMIT" ] || give_up "poll failed $POLL_FAILS times in a row"
      nap "$POLL_RETRY"
      ;;
  esac
}

on_work_exit() {
  local rc=$1
  WORK_PID=""
  if [ "$rc" -eq 0 ]; then
    WORK_FAILS=0
    return
  fi
  WORK_FAILS=$((WORK_FAILS + 1))
  NEED_WORK=1                                    # the presses stay queued: try again after a pause
  log "work pass exited $rc ($WORK_FAILS in a row)"
  [ "$WORK_FAILS" -lt "$FAIL_LIMIT" ] || give_up "work failed $WORK_FAILS times in a row"
  sleep "$WORK_RETRY" &
  TIMER_PID=$!
}

log "listening"
while true; do
  start_work
  [ -n "$POLL_PID" ] || start_poll
  waiting=("$POLL_PID")
  [ -z "$WORK_PID" ] || waiting+=("$WORK_PID")
  [ -z "$TIMER_PID" ] || waiting+=("$TIMER_PID")
  finished=""
  wait -n -p finished "${waiting[@]}"
  rc=$?
  [ -n "$finished" ] || continue                 # a trap interrupted the wait; the trap itself exits
  if [ "$finished" = "$POLL_PID" ]; then
    on_poll_exit "$rc"
  elif [ "$finished" = "$WORK_PID" ]; then
    on_work_exit "$rc"
  elif [ "$finished" = "$TIMER_PID" ]; then
    TIMER_PID=""
  fi
done
