#!/bin/bash
# Create a private org repo that the fleet can work on.
#   new-repo.sh [--org <org>] [-H <host>] [--team <team>] <name> ["description"]
# Defaults for --org and -H come from FLEET_ORG and FLEET_DEFAULT_HOST in ~/.config/zdd-fleet/boss.env.
set -euo pipefail
. "$(dirname "$0")/_config.sh"
. "$(dirname "$0")/_labels.sh"
load_boss_env
ORG="${FLEET_ORG:-}" TEAM="${FLEET_TEAM:-agy-fleet}" HOSTS=() POS=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --org|-O) ORG=${2:-}; shift 2 || exit 2;;
    --host|-H) HOSTS+=("${2:-}"); shift 2 || exit 2;;
    --team) TEAM=${2:-}; shift 2 || exit 2;;
    -h|--help)
      echo "usage: new-repo.sh [--org <org>] [-H <host>] [--team <team>] <name> [\"description\"]"
      exit 0;;
    --) shift; POS+=("$@"); break;;
    -*) echo "unknown arg $1" >&2; exit 2;;
    *) POS+=("$1"); shift;;
  esac
done
NAME=${POS[0]:-} DESC=${POS[1]:-}
if [[ $NAME == */* ]]; then
  ORG=${NAME%%/*}
  NAME=${NAME#*/}
fi
[[ -n $ORG ]] || { echo "need --org <org> or FLEET_ORG in ~/.config/zdd-fleet/boss.env" >&2; exit 2; }
[[ -n $NAME ]] || { echo "need <name>" >&2; exit 2; }
[[ ${#HOSTS[@]} -gt 0 || -z ${FLEET_DEFAULT_HOST:-} ]] || HOSTS=("$FLEET_DEFAULT_HOST")
gh repo create "$ORG/$NAME" --private --add-readme -d "$DESC"
gh api -X PUT "orgs/$ORG/teams/$TEAM/repos/$ORG/$NAME" -f permission=triage
ensure_labels "$ORG/$NAME" "${HOSTS[@]+"${HOSTS[@]}"}"
echo "ready: $ORG/$NAME (team $TEAM = triage)"
