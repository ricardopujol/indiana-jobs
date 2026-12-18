#!/usr/bin/env bash
# Redeploy, on the VPS: fast-forward the code clone, put the private config into it, rebuild the image.
#
# The private config (deploy/vps/private-config.list: hunt.yaml, the brief, the studio list, config.local.yaml, the
# CV wording file, the private prompts) is gitignored, so git never brings it here. It lives in $PRIVATE (root only),
# mirrored by repo-relative path, and comes from the PC with deploy/vps/push-private-config.sh. Edit it on the PC
# and push; an edit made in the clone is replaced on the next deploy. The image bakes /app from the clone
# (`COPY . /app`), so the files must be in the clone before `docker build`.
#
# The first deploy after the config left git: the pull deletes the files git stops tracking, so a listed file git
# still tracks here and $PRIVATE lacks is saved into $PRIVATE first. Not hunt.yaml: the tracked one is the old
# shared file (generic prompts, no allowed links, no home area), so without a pushed one the deploy stops.
# The clone's own deploy.sh is still the old one then (it only pulls and builds), so run the new one from upstream:
#   git -C /opt/job-hunt/cv-pipeline fetch && git -C /opt/job-hunt/cv-pipeline show origin/develop:deploy/vps/deploy.sh | bash
# The list is read from upstream too, so this works before the clone has it.
#
# Nothing is built unless every listed entry and every file hunt.yaml points at (prompt_file, brief_file,
# studios_file) is there: the running image stays the last good one.
set -euo pipefail

REPO="${JOB_HUNT_REPO:-/opt/job-hunt/cv-pipeline}"
PRIVATE="${JOB_HUNT_PRIVATE_DIR:-/etc/job-hunt/private}"
LIST_PATH=deploy/vps/private-config.list
HUNT=config/job_hunt/hunt.yaml
FIX="on the PC, run deploy/vps/push-private-config.sh, then run this again. Nothing was built."

die() {
  echo "deploy: $*" >&2
  exit 1
}

private_paths() {
  # Upstream's list (what the pull brings), else the clone's.
  { git -C "$REPO" show "@{upstream}:$LIST_PATH" 2>/dev/null || cat "$REPO/$LIST_PATH"; } \
    | sed -e 's/\r$//' -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' | grep -v '^$'
}

safe_entry() {
  # A repo-relative path that stays inside the repo: no leading /, no "." or ".." part, no backslash.
  case "$1" in
    /* | *\\* | . | .. | ./* | ../* | */. | */.. | */./* | */../*) return 1 ;;
  esac
  return 0
}

tracked() {
  git -C "$REPO" ls-files --error-unmatch -- "$1" >/dev/null 2>&1
}

mkdir -p "$PRIVATE"
chmod 700 "$PRIVATE" 2>/dev/null || true

git -C "$REPO" fetch --quiet
mapfile -t PATHS < <(private_paths)
[ "${#PATHS[@]}" -gt 0 ] || die "no $LIST_PATH upstream or in $REPO; nothing was pulled or built."
for rel in "${PATHS[@]}"; do
  safe_entry "$rel" || die "$LIST_PATH has an entry that leaves the repo: $rel. Nothing was pulled or built."
done

# 1. First deploy after the config left git: save what only the clone has, and only what git still tracks here
#    (an installed copy is untracked, so a file removed from $PRIVATE never comes back from the clone).
if [ ! -e "$PRIVATE/$HUNT" ] && tracked "$HUNT"; then
  die "$HUNT is not in $PRIVATE, and the clone's is the old tracked one (generic prompts, no allowed links): $FIX"
fi
for rel in "${PATHS[@]}"; do
  tracked "$rel" || continue
  if [ -e "$REPO/$rel" ] && [ ! -e "$PRIVATE/$rel" ]; then
    mkdir -p "$(dirname "$PRIVATE/$rel")"
    cp -a "$REPO/$rel" "$PRIVATE/$rel"
    echo "deploy: saved $rel from the clone into $PRIVATE"
  fi
  # The pull is about to delete it; a hand edit would make the pull refuse. Its content is in $PRIVATE now.
  git -C "$REPO" checkout -- "$rel"
done

# 2. Update the code (already fetched).
git -C "$REPO" merge --ff-only --quiet "@{upstream}"

# 3. The clone gets exactly $PRIVATE's copy of each entry (a folder is replaced whole, never copied into itself).
for rel in "${PATHS[@]}"; do
  rm -rf "${REPO:?}/$rel"
  if [ -e "$PRIVATE/$rel" ]; then
    mkdir -p "$(dirname "$REPO/$rel")"
    cp -a "$PRIVATE/$rel" "$REPO/$rel"
  fi
done

# 4. Everything the image needs is there, or no build.
for rel in "${PATHS[@]}"; do
  [ -e "$REPO/$rel" ] || die "$rel is missing in $PRIVATE and in the clone. $FIX"
done
while IFS= read -r ref; do
  [ -n "$ref" ] || continue
  case "$ref" in /*) path="$ref" ;; *) path="$REPO/$ref" ;; esac
  [ -f "$path" ] || die "$HUNT points at $ref, which is missing. $FIX"
done < <(sed -n -E 's/^[[:space:]]*(prompt_file|brief_file|studios_file):[[:space:]]*["'"'"']?([^"'"'"'#]*[^"'"'"'#[:space:]])["'"'"']?.*$/\2/p' \
           "$REPO/$HUNT")

docker build -t job-hunt:latest "$REPO"
