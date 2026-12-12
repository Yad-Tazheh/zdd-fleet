#!/bin/bash
# Add one lesson to a repo's .agents/LESSONS.md on its default branch (run as the owner's gh login).
# Fleet workers get this file inside every new task message, so keep each lesson to one short line.
#   fleet-lesson.sh -R <org/repo> "jq is not installed on the workers: guard with command -v"
#   fleet-lesson.sh -R <org/repo> --show
set -euo pipefail
. "$(dirname "$0")/_config.sh"
load_boss_env
REPO="" SHOW=0 TEXT=""
while [[ $# -gt 0 ]]; do
  case $1 in
    -R) REPO=${2:-}; shift 2 || exit 2;; --show) SHOW=1; shift;;
    *) TEXT=$1; shift;;
  esac
done
REPO=$(qualify_repo "$REPO")
[[ -n $REPO ]] || { echo "need -R <org/repo>" >&2; exit 2; }
PY=$(find_python)
FILE=.agents/LESSONS.md
CUR=$(gh api "repos/$REPO/contents/$FILE" 2>/dev/null || true)
SHA=$(printf '%s' "$CUR" | "$PY" -c 'import json,sys
try: print(json.load(sys.stdin).get("sha",""))
except Exception: print("")')
OLD=$(printf '%s' "$CUR" | "$PY" -c 'import json,sys,base64
try: sys.stdout.buffer.write(base64.b64decode(json.load(sys.stdin).get("content","")))
except Exception: pass')
if [[ $SHOW -eq 1 ]]; then printf '%s\n' "${OLD:-(no lessons yet)}"; exit 0; fi
[[ -n $TEXT ]] || { echo "need the lesson text" >&2; exit 2; }
[[ ${#TEXT} -le 200 && $TEXT != *$'\n'* ]] || { echo "one line, max 200 characters" >&2; exit 2; }
[[ -n $OLD ]] || OLD="# Lessons for fleet workers (boss-written, newest last; workers never edit this file)"
NEW=$(printf '%s\n- %s (%s)\n' "$OLD" "$TEXT" "$(date -u +%F)")
[[ ${#NEW} -le 2000 ]] || echo "warning: file is over 2000 characters; workers only get the newest part. Prune old lessons." >&2
ARGS=(-X PUT "repos/$REPO/contents/$FILE" -f "message=chore(agents): lesson for fleet workers"
      -f "content=$(printf '%s' "$NEW" | base64 -w0)")
if [[ -n $SHA ]]; then ARGS+=(-f "sha=$SHA"); fi
gh api "${ARGS[@]}" -q '.commit.sha' | cut -c1-7
