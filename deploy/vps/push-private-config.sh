#!/usr/bin/env bash
# On the PC (Git Bash): copy the private config to the VPS, then run deploy.sh there to bake it into the image.
#
#   deploy/vps/push-private-config.sh            # copy the files
#   deploy/vps/push-private-config.sh --dry-run  # list what would be copied, copy nothing
#
# What: every entry of deploy/vps/private-config.list (all gitignored). Each one must be here (the deploy refuses
# to build without it): copy its tracked example first.
# Where: /etc/job-hunt/private on the VPS, by the same repo-relative paths (root only, mode 700). It is a mirror:
# the files go into a fresh folder that then replaces the old one, so a file removed here is removed there too.
# deploy.sh copies that folder into the code clone before each build.
# The host: $JOB_HUNT_VPS (an ssh target such as `root@my-vps` or a Host alias from ~/.ssh/config), else the first
# line of deploy/vps/vps.local (gitignored; one line, the same ssh target). No host is written in tracked files.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
REMOTE_DIR=/etc/job-hunt/private
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

die() {
  echo "push-private-config: $*" >&2
  exit 1
}

safe_entry() {
  # A repo-relative path that stays inside the repo: no leading /, no "." or ".." part, no backslash.
  case "$1" in
    /* | *\\* | . | .. | ./* | ../* | */. | */.. | */./* | */../*) return 1 ;;
  esac
  return 0
}

example_for() {
  # config.local.yaml -> config.local.example.yaml; a folder (prompts) -> its generic copies in src/prompts.
  local rel="$1" base dir
  if [ "$rel" = "config/job_hunt/prompts" ]; then echo "src/prompts (point prompt_file in hunt.yaml at your copies)"; return; fi
  dir="$(dirname "$rel")"; base="$(basename "$rel")"
  case "$base" in
    *.*) echo "$([ "$dir" = . ] || echo "$dir/")${base%.*}.example.${base##*.}" ;;
    *) echo "$rel.example" ;;
  esac
}

HOST="${JOB_HUNT_VPS:-}"
if [ -z "$HOST" ] && [ -f "$HERE/vps.local" ]; then
  HOST="$(sed -e 's/\r$//' -e 's/#.*//' -e 's/[[:space:]]*$//' "$HERE/vps.local" | grep -v '^$' | head -n 1 || true)"
fi
if [ -z "$HOST" ] && [ "$DRY_RUN" = 0 ]; then
  die "no host. Set JOB_HUNT_VPS, or write the ssh target in deploy/vps/vps.local."
fi

mapfile -t ENTRIES < <(sed -e 's/\r$//' -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
                         "$HERE/private-config.list" | grep -v '^$')
[ "${#ENTRIES[@]}" -gt 0 ] || die "deploy/vps/private-config.list is empty."
for rel in "${ENTRIES[@]}"; do
  safe_entry "$rel" || die "private-config.list has an entry that leaves the repo: $rel"
  [ -e "$ROOT/$rel" ] || die "$rel is missing here: copy $(example_for "$rel") to it and fill it in, then push again."
done

printf 'push-private-config: %s\n' "${ENTRIES[@]}"
if [ "$DRY_RUN" = 1 ]; then
  echo "push-private-config: dry run, nothing copied."
  exit 0
fi

tar -C "$ROOT" -cf - -- "${ENTRIES[@]}" \
  | ssh "$HOST" "rm -rf $REMOTE_DIR.new && mkdir -p $REMOTE_DIR.new && chmod 700 $REMOTE_DIR.new \
&& tar -xf - -C $REMOTE_DIR.new --no-same-owner \
&& rm -rf $REMOTE_DIR.old && { [ ! -e $REMOTE_DIR ] || mv $REMOTE_DIR $REMOTE_DIR.old; } \
&& mv $REMOTE_DIR.new $REMOTE_DIR && rm -rf $REMOTE_DIR.old"

echo "push-private-config: $REMOTE_DIR now mirrors this checkout. Now on the VPS: /opt/job-hunt/cv-pipeline/deploy/vps/deploy.sh"
