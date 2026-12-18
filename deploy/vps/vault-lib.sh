#!/usr/bin/env bash
# Helpers hunt.sh sources. Kept apart so tests can run them for real against throwaway git repos.

# vault_conflicted <vault> <notes dir>: succeeds when git has unmerged paths, or a conflict marker line sits in a file
# of the notes dir (tracked or not). `git pull --rebase --autostash` exits 0 with markers in the file when popping the
# stash conflicts with an upstream edit (-X ours doesn't apply to the pop), and `git add -A` would then commit and
# push them into the owner's notes. Only the two marker lines that end in a space are looked for: a Markdown "=======" or
# "---" line isn't a conflict.
vault_conflicted() {
  [ -z "$(git -C "$1" ls-files -u 2>/dev/null)" ] || return 0
  git -C "$1" grep --untracked -q -E '^(<<<<<<<|>>>>>>>) ' -- "$2" 2>/dev/null
}

# commit_message <mode> <message file>: the commit message for this pass. A bot pass that finished dashboard changes
# finds their words in the file `hunt bot work` wrote ("dashboard saved the cover letter"); anything else gets the
# usual "job-hunt: <mode> <time>".
commit_message() {
  local words=""
  if [ "$1" = bot ] && [ -s "$2" ]; then
    words="$(head -n 1 "$2" | head -c 200 | tr -d '\r\n')"
  fi
  if [ -n "$words" ]; then
    echo "job-hunt: $words"
  else
    echo "job-hunt: $1 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  fi
}
