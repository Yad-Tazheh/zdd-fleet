#!/bin/bash
# Dispatch a task to a fleet worker by opening an issue (run as the owner's gh login).
#   fleet-task.sh -R <org/repo> -H <host> -t "title" -f task.md [-w "#12"] [-p "exact command"]...
#   -R  <org/repo> (or <repo> when FLEET_ORG is set in ~/.config/zdd-fleet/boss.env)
#   -H  worker host label; default: FLEET_DEFAULT_HOST from boss.env
#   -w  waits-for: the task starts only after that issue is closed / PR merged (repeatable)
#   -p  pre-approved command, run without a card when agy requests EXACTLY this (repeatable)
#   -m  model for this task (a name on the host's allow-list); default: FLEET_DEFAULT_MODEL or host default
#   -W  worker type: agy (default) or dsh (DeepSeek Harness; code-only tasks, no approval cards)
set -euo pipefail
. "$(dirname "$0")/_config.sh"
. "$(dirname "$0")/_labels.sh"
load_boss_env
REPO="" HOST="${FLEET_DEFAULT_HOST:-}" TITLE="" FILE="" MODEL="" WORKER="agy" WAITS=() PRE=()
while getopts "R:H:t:f:w:p:m:W:" o; do case $o in
  R) REPO=$OPTARG;; H) HOST=$OPTARG;; t) TITLE=$OPTARG;; f) FILE=$OPTARG;;
  m) MODEL=$OPTARG;; W) WORKER=$OPTARG;; w) WAITS+=("$OPTARG");; p) PRE+=("$OPTARG");; *) exit 2;; esac; done
REPO=$(qualify_repo "$REPO")
[[ -n $REPO && -n $HOST && -n $TITLE && -f $FILE ]] || { echo "need -R, -H (or FLEET_DEFAULT_HOST), -t, -f" >&2; exit 2; }
[[ $WORKER == agy || $WORKER == dsh ]] || { echo "bad -W worker (agy or dsh)" >&2; exit 2; }
[[ $WORKER == agy || ${#PRE[@]} -eq 0 ]] || { echo "-p needs the agy worker: dsh files no approval requests" >&2; exit 2; }
[[ -n $MODEL || $WORKER != agy ]] || MODEL=${FLEET_DEFAULT_MODEL:-}
# a task without these sections makes the worker explore, which costs tokens (see boss/task-template.md)
for sec in "## Files" "## Done when"; do
  grep -qF "$sec" "$FILE" || echo "warning: task has no '$sec' section (template: boss/task-template.md)" >&2
done
grep -q "^<[^!]" "$FILE" && echo "warning: a line starts with \"<\": unfilled template placeholder?" >&2 || true
ensure_labels "$REPO" "$HOST"
BODY=$(mktemp); cat "$FILE" > "$BODY"
{ echo; for w in "${WAITS[@]}"; do echo "waits-for: $w"; done
  for p in "${PRE[@]}"; do echo "pre-approved: \`$p\`"; done; } >> "$BODY"
LABELS=(-l agy-task -l "host:$HOST")
[[ $WORKER == agy ]] || LABELS+=(-l "worker:$WORKER")
if [[ -n $MODEL ]]; then
  [[ $MODEL =~ ^[A-Za-z0-9._/:-]{1,43}$ ]] || { echo "bad -m model name" >&2; exit 2; }
  gh label create "model:$MODEL" -R "$REPO" -c c5def5 -d "worker model for this task" --force >/dev/null
  LABELS+=(-l "model:$MODEL")
fi
gh issue create -R "$REPO" -t "$TITLE" -F "$BODY" "${LABELS[@]}"
rm -f "$BODY"
