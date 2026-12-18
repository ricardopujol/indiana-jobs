#!/usr/bin/env bash
# Host wrapper for one job-hunt job: pull the vault, run the job in a throwaway container,
# commit and push whatever it wrote under "Job Hunt/". Deploy keys stay on the host.
# Usage: hunt.sh <run|pdf|bot|recheck [--apply]>
#   recheck = re-check the stored matches (dedup, non-jobs, dead pages, the location judge); a dry run unless --apply.
#             --no-browser-cap lets the browser open every page that needs it (the one-off backfill).
#   bot = run the Telegram button presses queued by bot.sh (CV drafts, PDFs, cover letters, labels).
set -euo pipefail

MODE="${1:-}"
case "$MODE" in
  run) CMD=(hunt run --telegram); LOCK_WAIT=3600 ;;
  pdf) CMD=(hunt pdf);            LOCK_WAIT=900 ;;
  bot) CMD=(hunt bot work);       LOCK_WAIT=3600 ;;
  recheck) CMD=(hunt recheck "${@:2}"); LOCK_WAIT=3600 ;;
  *) echo "usage: $0 <run|pdf|bot|recheck [--apply]>" >&2; exit 2 ;;
esac

VAULT="${JOB_HUNT_VAULT:-/var/lib/job-hunt/vault}"
STATE="${JOB_HUNT_STATE:-/var/lib/job-hunt/state}"
ENV_FILE="${JOB_HUNT_ENV_FILE:-/etc/job-hunt/job-hunt.env}"
IMAGE=job-hunt:latest
NAME="job-hunt-$MODE"
LOCK="${JOB_HUNT_LOCK:-/run/lock/job-hunt.lock}"
STOP_TIMEOUT="${STOP_TIMEOUT:-30}"   # seconds docker gives the job's container to stop on a TERM
NOTES_DIR="Job Hunt"   # also covers "Job Hunt/CV drafts"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/vault-lib.sh"   # vault_conflicted, commit_message
MSG_FILE="$STATE/job_hunt/commit-message"   # `hunt bot work` leaves the dashboard's commit words here

TAG="$MODE"
[ "$MODE" != bot ] || TAG=bot-work   # bot.sh logs as [bot-poll]; this is its work half
log() { echo "job-hunt[$TAG] $(date -u +%FT%TZ) $*"; }

# Pull with the owner's side winning. During a rebase, git's "ours" is the UPSTREAM side, i.e. what is
# already on the remote: the owner's ticks and DOCX edits. So on a conflicting hunk his version wins and
# our local notes commit loses that hunk. That is safe because the hunt re-renders the notes from its
# DB (after re-reading his ticks) on its next pass. A failed pull never leaves the clone mid-rebase.
sync_vault() {
  # --autostash: after a killed run (exit 125+) partial files stay uncommitted, and a plain pull --rebase
  # would refuse on that dirty tree on every later run. Safe here: this VPS clone has no other worktrees
  # sharing its stash.
  if ! git -C "$VAULT" pull --rebase --autostash -X ours; then
    git -C "$VAULT" rebase --abort || true
    log "ERROR: vault pull --rebase failed; rebase aborted. Any local commit stays; the next run retries."
    return 1
  fi
  # Popping the autostash (a dashboard edit not committed yet) can conflict with an edit the owner pushed: git then
  # exits 0 and leaves markers in his file. Stop here, so nothing downstream commits or pushes them.
  if vault_conflicted "$VAULT" "$NOTES_DIR"; then
    log "ERROR: the vault has unmerged paths or conflict markers under $NOTES_DIR after the pull; nothing will be committed. Fix the files by hand (git -C $VAULT status), then the next run goes on."
    return 1
  fi
}

# A TERM (systemctl stop, a deploy) at ANY point must end up stopping the container if there is one, and hold the
# lock until it is gone. The trap goes in before the lock is taken, so there is no window where TERM kills this
# script and frees the lock while a container is about to start.
TERMED=0
CONTAINER_PID=""
on_term() {
  [ "$TERMED" = 1 ] || log "TERM: stopping the container"
  TERMED=1
  [ -z "$CONTAINER_PID" ] || docker stop -t "$STOP_TIMEOUT" "$NAME" >/dev/null 2>&1 || true
}
trap on_term TERM INT

# One job at a time. The pdf timer gives up quietly if run is still going after ~15 min.
# The lock call runs in the background and is waited for, so a TERM ends the wait at once (a foreground one would
# delay the trap until it returned).
exec 9>"$LOCK"
flock -w "$LOCK_WAIT" 9 &
LOCK_PID=$!
LOCK_RC=0
while kill -0 "$LOCK_PID" 2>/dev/null; do
  wait "$LOCK_PID"
  LOCK_RC=$?
  if [ "$TERMED" = 1 ]; then
    kill "$LOCK_PID" 2>/dev/null
    log "TERM while waiting for the lock: nothing started"
    exit 143
  fi
done
if [ "$LOCK_RC" -ne 0 ]; then
  if [ "$MODE" = pdf ]; then
    log "lock still held after ${LOCK_WAIT}s; skipping this pdf pass"
    exit 0
  fi
  log "ERROR: lock still held after ${LOCK_WAIT}s"
  exit 1
fi

# Pick up the owner's ticks and DOCX edits.
sync_vault || exit 1

# A container orphaned by a killed run must not block the name.
docker rm -f "$NAME" >/dev/null 2>&1 || true

# Run the job. Secrets: the env file is mounted read-only as /app/.env and read by python-dotenv
# (docker --env-file would keep any quote characters literally). Capture the exit code so a failed
# hunt still gets its notes committed. 9>&- keeps the lock fd out of the container.
#
# The container runs in the background and this script waits on it, so a TERM is handled at once. After a TERM the
# loop below asks docker to stop it every second until the background PID has exited, however the early attempts
# went (the name not registered yet, or a created-but-not-started container where a stop succeeds and does
# nothing), and kills it if it ignores the stop. The lock (fd 9) is therefore held until nothing is writing the
# vault or the database.
KILL_GRACE="${KILL_GRACE:-10}"   # seconds after the stop timeout before `docker kill`
rm -f "$MSG_FILE"   # one left by a pass that died isn't this pass's
set +e
if [ "$TERMED" = 1 ]; then
  log "TERM before the container started: nothing started"
  exit 143
fi
# The memory cap also bounds the page check's headless Chromium (one browser, one page at a time, images, media and
# fonts not loaded; not measured on the VPS yet: `docker stats` during a recheck would say). --init reaps its child
# processes; it runs with --disable-dev-shm-usage, so Docker's 64 MB /dev/shm is no limit.
# Chromium renders third-party pages inside this container, which holds the keys: so no capabilities but the three a
# root process needs to write the vault and state files whoever owns them (CHOWN, DAC_OVERRIDE, FOWNER), no
# privilege gain, and a process cap against a page that forks.
docker run --rm --init --name "$NAME" --memory 2g --cpus 1.5 \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges --pids-limit 512 \
  -e JOB_HUNT_VAULT_ROOT=/vault \
  -v "$ENV_FILE":/app/.env:ro \
  -v "$VAULT":/vault \
  -v "$STATE":/app/state \
  "$IMAGE" python -m src.cli "${CMD[@]}" 9>&- &
CONTAINER_PID=$!
wait "$CONTAINER_PID"
HUNT_RC=$?
TERM_AT=""
stop_failed_logged=0
while kill -0 "$CONTAINER_PID" 2>/dev/null; do   # a trapped signal ends the wait early
  if [ "$TERMED" = 1 ]; then
    [ -n "$TERM_AT" ] || TERM_AT=$SECONDS
    if ! docker stop -t "$STOP_TIMEOUT" "$NAME" >/dev/null 2>&1 && [ "$stop_failed_logged" = 0 ]; then
      stop_failed_logged=1
      log "docker stop failed (the container may not be registered yet); retrying every second"
    fi
    if [ $((SECONDS - TERM_AT)) -gt $((STOP_TIMEOUT + KILL_GRACE)) ]; then
      log "container still running after the stop timeout and grace: docker kill"
      docker kill "$NAME" >/dev/null 2>&1
    fi
    sleep 1
  else
    wait "$CONTAINER_PID"
    HUNT_RC=$?
  fi
done
if [ "$TERMED" = 1 ]; then   # the status of the container the loop watched go away
  wait "$CONTAINER_PID" 2>/dev/null
  HUNT_RC=$?
fi
trap - TERM INT
set -e
log "hunt exited with $HUNT_RC"

# 125-127: docker itself failed; 128+: killed (137 = OOM or SIGKILL). Partial output must not be pushed.
if [ "$HUNT_RC" -ge 125 ]; then
  log "ERROR: container exit $HUNT_RC (docker error or kill/OOM); committing and pushing nothing."
  exit "$HUNT_RC"
fi

# Commit and push only the notes dir. Never with conflict markers in it (a pull that conflicted, or a job that wrote some).
if vault_conflicted "$VAULT" "$NOTES_DIR"; then
  log "ERROR: conflict markers or unmerged paths under $NOTES_DIR; committing and pushing nothing. Fix them by hand (git -C $VAULT status)."
  exit 1
fi
git -C "$VAULT" add -A -- "$NOTES_DIR"
if git -C "$VAULT" diff --cached --quiet; then
  log "nothing to commit"
  exit "$HUNT_RC"
fi

# The dashboard has no git: after it changes a file in the vault (a saved letter, an old draft moved to .versions/)
# it queues a `vault_commit` action carrying a few words. The bot pass that finished those actions left them in
# $MSG_FILE, and the commit says them: "job-hunt: dashboard saved the cover letter". Any other pass keeps
# "job-hunt: <mode> <time>".
COMMIT_MSG="$(commit_message "$MODE" "$MSG_FILE")"
rm -f "$MSG_FILE"

git -C "$VAULT" -c user.name=job-hunt -c user.email="job-hunt@$(hostname)" \
  commit -m "$COMMIT_MSG"

pushed=0
for attempt in 1 2 3; do
  if git -C "$VAULT" push; then
    pushed=1
    break
  fi
  [ "$attempt" -lt 3 ] || break   # no wasted pull after the last failed push
  log "push failed (attempt $attempt/3); pulling and retrying"
  sync_vault || exit 1
done

if [ "$pushed" -ne 1 ]; then
  log "ERROR: push failed 3 times; the commit stays local and the next run retries."
  exit 1
fi

log "pushed"
exit "$HUNT_RC"
