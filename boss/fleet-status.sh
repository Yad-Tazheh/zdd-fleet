#!/bin/bash
# Open fleet tasks and pending approvals across the org.
#   fleet-status.sh [--org <org> | <org>]   (default: FLEET_ORG from ~/.config/zdd-fleet/boss.env)
set -euo pipefail
. "$(dirname "$0")/_config.sh"
load_boss_env
ORG=""
if [[ ${1:-} == --org ]]; then ORG=${2:-}; else ORG=${1:-}; fi
ORG=${ORG:-${FLEET_ORG:-}}
[[ -n $ORG ]] || { echo "need <org> or FLEET_ORG in ~/.config/zdd-fleet/boss.env" >&2; exit 2; }
BOT_RE='bot|agy'
if [[ -n ${FLEET_BOT:-} ]]; then
  BOT_ALT=$(printf '%s' "$FLEET_BOT" | tr -cd 'A-Za-z0-9,-' | tr ',' '|' | sed 's/^|*//;s/|*$//;s/||*/|/g')
  [[ -z $BOT_ALT ]] || BOT_RE="$BOT_RE|^($BOT_ALT)$"
fi
echo "== open tasks"; gh search issues --owner "$ORG" --label agy-task --state open --json repository,number,title,labels \
  --jq '.[] | "\(.repository.nameWithOwner)#\(.number)  [\([.labels[].name] | join(","))]  \(.title)"'
echo "== waiting for approval"; gh search issues --owner "$ORG" --label needs-approval --state open --json repository,number,title \
  --jq '.[] | "\(.repository.nameWithOwner)#\(.number)  \(.title)"'
echo "== open agy PRs"; gh search prs --owner "$ORG" --state open --json repository,number,title,author \
  --jq ".[] | select(.author.login | test(\"$BOT_RE\"; \"i\")) | \"\(.repository.nameWithOwner)#\(.number)  \(.title)\""
