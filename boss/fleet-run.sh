#!/bin/bash
# File a fleet task and wait until the worker's turn ends (run as the owner's gh login).
#   fleet-run.sh -R <org/repo> -H <host> -t "title" -f task.md [any fleet-task.sh flag] [--bot <bot>] [--timeout min] [--interval s]
#   fleet-run.sh -R <org/repo> --issue 12 [--bot <bot>] [--timeout min] [--interval s]   (wait on an existing issue)
# Waits for the bot's PR (head agy/issue-<N>) plus a "this turn:" usage comment newer than the start.
# Bot logins: --bot or FLEET_BOT in ~/.config/zdd-fleet/boss.env (comma list); add the helper's login if it posts cards as another user.
# Exit: 0 turn finished, 2 bad args, 3 an approval card waits for the owner, 4 timeout. Never merges or closes.
set -euo pipefail
export PYTHONUTF8=1
. "$(dirname "$0")/_config.sh"
load_boss_env
TIMEOUT=30 INTERVAL=30 ISSUE="" REPO="" PASS=() BOT=${FLEET_BOT:-}
while [[ $# -gt 0 ]]; do
  case $1 in
    --timeout) TIMEOUT=${2:-}; shift 2 || exit 2;; --interval) INTERVAL=${2:-}; shift 2 || exit 2;;
    --issue) ISSUE=${2:-}; shift 2 || exit 2;; --bot) BOT=${2:-}; shift 2 || exit 2;;
    -R) REPO=${2:-}; PASS+=("$1" "$REPO"); shift 2 || exit 2;;
    -R?*) REPO=${1#-R}; PASS+=("$1"); shift;;
    *) PASS+=("$1"); shift;;
  esac
done
REPO=$(qualify_repo "$REPO")
[[ $TIMEOUT =~ ^[0-9]+$ && $INTERVAL =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "--timeout <minutes> and --interval <seconds> must be numbers" >&2; exit 2; }
[[ $REPO =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "need -R <org/repo>" >&2; exit 2; }
[[ -z $ISSUE || $ISSUE =~ ^[0-9]+$ ]] || { echo "--issue takes a number" >&2; exit 2; }
[[ -n $BOT ]] || { echo "need --bot <login> or FLEET_BOT in ~/.config/zdd-fleet/boss.env" >&2; exit 2; }
PY=$(find_python)
START=${FLEET_SINCE:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}   # FLEET_SINCE=2026-11-12T00:00:00Z resumes a wait on an older task
if [[ -z $ISSUE ]]; then
  rc=0; OUT=$(bash "$(dirname "$0")/fleet-task.sh" "${PASS[@]}") || rc=$?
  [[ $rc -eq 0 ]] || exit $rc
  URL=$(printf '%s\n' "$OUT" | tail -n1 | tr -d '\r')
  [[ $URL =~ /issues/([0-9]+)$ ]] || { echo "could not find the issue number in: $OUT" >&2; exit 1; }
  ISSUE=${BASH_REMATCH[1]}
  echo "issue filed: $URL"
else
  echo "waiting on issue: https://github.com/$REPO/issues/$ISSUE"
fi
Q='query($owner:String!,$name:String!,$n:Int!,$head:String!){repository(owner:$owner,name:$name){
 issue(number:$n){comments(last:30){nodes{body createdAt url author{login}}}}
 pullRequests(headRefName:$head,first:5,states:[OPEN,CLOSED,MERGED],orderBy:{field:CREATED_AT,direction:DESC}){nodes{
  url files(first:100){nodes{path additions deletions}} comments(last:30){nodes{body createdAt url author{login}}}}}}}'
# reads one poll's JSON; prints the state on line 1 (wait|pr|done|approval), then what to show for it
EVAL='import json,sys
sys.stdout.reconfigure(newline=chr(10))
start,bots=sys.argv[1],[b.strip().lower() for b in sys.argv[2].split(",") if b.strip()]
try: repo=json.load(sys.stdin)["data"]["repository"]
except Exception: print("error"); sys.exit()
prs=(repo.get("pullRequests") or {}).get("nodes") or []
pr=prs[0] if prs else None
cs=((repo.get("issue") or {}).get("comments") or {}).get("nodes") or []
cs=cs+((pr or {}).get("comments") or {}).get("nodes",[])
cs=sorted((c for c in cs if ((c.get("author") or {}).get("login") or "").lower() in bots
 and (c.get("createdAt") or "")>start and isinstance(c.get("body"),str)),key=lambda c:c["createdAt"])
use=[c for c in cs if "\U0001F4CA this turn:" in c["body"]]
card=[c for c in cs if "\U0001F510" in c["body"] and "/approve " in c["body"]]
if card and (not use or card[-1]["createdAt"]>use[-1]["createdAt"]):
    print("approval"); print(card[-1]["url"]); sys.exit()
if not pr: print("wait"); sys.exit()
if not use: print("pr"); print(pr["url"]); sys.exit()
print("done"); print("PR: "+pr["url"])
fs=(pr.get("files") or {}).get("nodes") or []
for f in fs: print(" %s | +%d -%d" % (f["path"],f["additions"],f["deletions"]))
print(" %d file(s) changed, +%d -%d" % (len(fs),sum(f["additions"] for f in fs),sum(f["deletions"] for f in fs)))
lines=[l.rstrip() for l in use[-1]["body"].rstrip().splitlines()]
print(next(l for l in lines if "\U0001F4CA this turn:" in l))
print("summary (last 15 lines):"); print("\n".join([l for l in lines if "\U0001F4CA this turn:" not in l and l][-15:]))'
STATE=filed SEEN="" FAILED=0 POLLS=0
while :; do
  J=$(gh api graphql -f query="$Q" -f owner="${REPO%%/*}" -f name="${REPO#*/}" -F n="$ISSUE" -f head="agy/issue-$ISSUE" 2>/dev/null || true)
  R=$(printf '%s' "$J" | "$PY" -c "$EVAL" "$START" "$BOT") || R=error
  POLLS=$((POLLS + 1)); [[ ${R%%$'\n'*} != error ]] || FAILED=$((FAILED + 1))
  case ${R%%$'\n'*} in
    approval) echo "approval waiting: ${R#*$'\n'}"; exit 3;;
    pr) STATE="PR open, turn not finished"
        [[ -n $SEEN ]] || { SEEN=1; echo "PR opened: ${R#*$'\n'}"; };;
    done) echo "turn finished"; printf '%s\n' "${R#*$'\n'}"; exit 0;;
  esac
  if (( SECONDS >= TIMEOUT * 60 )); then
    [[ $STATE == filed ]] && STATE="issue #$ISSUE open, no PR yet"
    (( FAILED == 0 )) || STATE+=" ($FAILED of $POLLS polls failed)"
    echo "timeout after $TIMEOUT min: $STATE"; exit 4
  fi
  sleep "$INTERVAL"
done
