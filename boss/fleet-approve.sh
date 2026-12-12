#!/bin/bash
# Approval cards are verified (bot author, layout, sha256 of the shown commands) by fleet_approve.py.
#   fleet-approve.sh show    <org/repo> <issue> <id> [--bot <bot>]   -> text for the owner's card
#   fleet-approve.sh approve <org/repo> <issue> <id> [--bot <bot>]   (ONLY after the owner said yes)
#   fleet-approve.sh reject  <org/repo> <issue> <id>
set -euo pipefail
. "$(dirname "$0")/_config.sh"
load_boss_env
PY=$(find_python)
exec "$PY" "$(dirname "$0")/fleet_approve.py" "$@"
