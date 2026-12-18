#!/bin/sh
# Exit 0 when the dashboard has queued an action (Draft CV, cover letter, Make PDF), 1 otherwise.
# job-hunt-queue.service uses it as ExecCondition, so an empty queue starts no container and commits nothing.
DB="${JOB_HUNT_STATE:-/var/lib/job-hunt/state}/job_hunt/hunt.db"
[ -f "$DB" ] || exit 1
sqlite3 -readonly "$DB" "SELECT 1 FROM bot_actions WHERE state = 'queued' LIMIT 1;" | grep -q 1
