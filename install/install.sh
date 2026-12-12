#!/bin/bash
# agy-fleet installer. DRY RUN by default: prints every step, changes nothing.
#
#   install.sh --org <org> --host <host-name> --owner <owner-login> [--bot <bot-login>] \
#              --agy-bin /home/agyw/.local/bin/agy --hide "/opt/private /var/backups" [--apply] [--start]
#   install.sh --uninstall [--purge] [--apply]
#   install.sh --help
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  install.sh --org <org> --host <host-name> --owner <owner-login> [options]
  install.sh --uninstall [--purge] [--apply]

Dry run by default: prints every step and changes nothing.

Required (install):
  --org <org>              GitHub organization or owner of target repos (or FLEET_ORG)
  --host <name>            Worker host label, e.g. worker-1 (label: host:<name>)
  --owner <login>          GitHub login allowed to file tasks and approve plans

Options:
  --bot <login>            Bot GitHub login (omit or match --owner for same-account mode)
  --agy-bin <path>         Path to agy CLI inside the sandbox (default: agy)
  --hide "<paths>"         Space-separated host paths to hide via InaccessiblePaths
  --model <name>           Default agy model (default: gemini-4-hydrogen-high)
  --fleet-repo <org/repo>  Fleet repo to ignore (default: <org>/zdd-fleet)
  --alert-repo <org/repo>  Repo for watchdog alerts (default: <org>/zdd-fleet)
  --alert-issue <num>      Issue number for watchdog alerts (default: 0, log only)
  --apply                  Actually make the changes (requires root)
  --start                  Enable + start watcher and helper (after owner steps)
  --install-python         Let graphify install Python 3.10+ from distro repo if missing
  --uninstall              Stop/disable units, remove units, sudoers, /opt/agy-fleet, agent-watch
  --purge                  With --uninstall: also delete /var/lib/agy-fleet, /etc/agy-fleet, users
  -h, --help               Show this help and exit
EOF
}

HOST="" OWNER="" BOT="" ORG="${FLEET_ORG:-}" AGY_BIN="agy" HIDE="" MODEL=""
FLEET_REPO="" ALERT_REPO="" ALERT_ISSUE=0
APPLY=0 START=0 UNINSTALL=0 PURGE=0 INSTALL_PY=0
SRC="$(cd "$(dirname "$0")/.." && pwd)"
while [[ $# -gt 0 ]]; do
  case $1 in
    --host) HOST=${2:-}; shift 2 || exit 2;; --owner) OWNER=${2:-}; shift 2 || exit 2;;
    --bot) BOT=${2:-}; shift 2 || exit 2;; --org) ORG=${2:-}; shift 2 || exit 2;;
    --agy-bin) AGY_BIN=${2:-}; shift 2 || exit 2;; --hide) HIDE=${2:-}; shift 2 || exit 2;;
    --model) MODEL=${2:-}; shift 2 || exit 2;;
    --fleet-repo) FLEET_REPO=${2:-}; shift 2 || exit 2;;
    --alert-repo) ALERT_REPO=${2:-}; shift 2 || exit 2;;
    --alert-issue) ALERT_ISSUE=${2:-}; shift 2 || exit 2;;
    --apply) APPLY=1; shift;; --start) START=1; shift;; --install-python) INSTALL_PY=1; shift;;
    --uninstall) UNINSTALL=1; shift;; --purge) PURGE=1; shift;;
    -h|--help) usage; exit 0;;
    *) echo "unknown arg $1" >&2; exit 2;;
  esac
done
[[ $(id -u) -eq 0 || $APPLY -eq 0 ]] || { echo "run as root (or without --apply for a dry run)" >&2; exit 1; }

step() { echo "+ $*"; if [[ $APPLY -eq 1 ]]; then "$@"; fi; }
note() { echo "# $*"; }
[[ $APPLY -eq 1 ]] && note "APPLY mode" || note "DRY RUN (add --apply to make changes)"

V=/var/lib/agy-fleet
UNITS=(agy-fleet-watcher.service agy-fleet-helper.service agy-session@.service agy-export@.service)

if [[ $UNINSTALL -eq 1 ]]; then
  step systemctl disable --now agy-fleet-watcher.service agy-fleet-helper.service || true
  step systemctl stop 'agy-session@*.service' || true
  for u in "${UNITS[@]}"; do step rm -f "/etc/systemd/system/$u"; done
  step rm -rf /etc/systemd/system/agy-session@.service.d /etc/systemd/system/agy-export@.service.d
  step systemctl daemon-reload
  step rm -f /etc/sudoers.d/agy-fleet /usr/local/bin/agent-watch /usr/local/bin/agy-watch /usr/local/bin/graphify
  step rm -rf /opt/agy-fleet
  if [[ $PURGE -eq 1 ]]; then
    step rm -rf "$V" /etc/agy-fleet /var/log/agy-fleet
    step userdel -r agyw || true
    step userdel -r agyfleet || true
    step groupdel agyshare || true
  else
    note "kept $V, /etc/agy-fleet, /var/log/agy-fleet and users agyw/agyfleet (use --purge to delete)"
  fi
  exit 0
fi

[[ -n $ORG && -n $HOST && -n $OWNER ]] || { echo "--org, --host and --owner are required (see --help)" >&2; exit 2; }
[[ $ALERT_ISSUE =~ ^[0-9]+$ ]] || { echo "bad --alert-issue" >&2; exit 2; }
FLEET_REPO=${FLEET_REPO:-$ORG/zdd-fleet}
ALERT_REPO=${ALERT_REPO:-$ORG/zdd-fleet}
if [[ -z $BOT || ${BOT,,} == "${OWNER,,}" ]]; then
  BOT=$OWNER
  note "SAME-ACCOUNT mode: the fleet posts as $OWNER and pushes agy/issue-N branches to the org repo."
  note "   Use a FINE-GRAINED token (owner $ORG; Contents, Issues, Pull requests: write). Whoever holds it can approve."
  TOKEN_HINT="fine-grained token of '$OWNER': owner $ORG; Contents/Issues/PRs write; no Workflows/Admin"
else
  TOKEN_HINT="classic PAT of '$BOT', scope: repo"
fi
[[ $HOST =~ ^[a-z0-9-]{1,30}$ ]] || { echo "bad --host" >&2; exit 2; }

note "1. dependencies"
for bin in python3 git gh systemctl; do
  if command -v "$bin" >/dev/null; then note "   found $bin"; else echo "missing $bin" >&2; if [[ $APPLY -eq 1 ]]; then exit 1; fi; fi
done
PY=$(command -v python3 || command -v python || true)
note "   python3 >= 3.8 needed: $(${PY:-false} -c 'import sys;print(sys.version.split()[0])' 2>/dev/null || echo '?')"

note "2. users and group (agyw: runs agy, no sudo, no token; agyfleet: watcher + bot token)"
getent group agyshare >/dev/null || step groupadd --system agyshare
id agyw >/dev/null 2>&1 || step useradd --create-home --shell /bin/bash --groups agyshare agyw
id agyfleet >/dev/null 2>&1 || step useradd --create-home --shell /bin/bash --groups agyshare agyfleet
note "   agyw must NOT be in sudo/wheel/adm:"; id agyw 2>/dev/null | grep -Eq '\b(sudo|wheel|adm|root)\b' && { echo "agyw has admin groups!" >&2; exit 1; } || true

note "3. code -> /opt/agy-fleet (root-owned, read-only for everyone else)"
step mkdir -p /opt/agy-fleet
step cp -r "$SRC/fleet" "$SRC/hooks" "$SRC/bin" /opt/agy-fleet/
step chown -R root:root /opt/agy-fleet
step chmod -R go-w /opt/agy-fleet
step chmod 755 /opt/agy-fleet/bin/fleet-unit /opt/agy-fleet/bin/agent-watch
step ln -sf /opt/agy-fleet/bin/agent-watch /usr/local/bin/agent-watch

note "3b. graphify (code graph for the workers; a fleet dependency)"
GARGS=(); if [[ $APPLY -eq 1 ]]; then GARGS+=(--apply); fi
if [[ $INSTALL_PY -eq 1 ]]; then GARGS+=(--install-python); fi
bash "$SRC/install/graphify.sh" "${GARGS[@]}"

note "4. state folders"
step install -d -m 0755 -o root -g root "$V"
step install -d -m 2770 -o agyfleet -g agyshare "$V/ws" "$V/sessions" "$V/outbox"
step install -d -m 2750 -o agyfleet -g agyshare "$V/mirror"
step install -d -m 0700 -o agyfleet -g agyfleet "$V/watcher"
step install -d -m 3733 -o root -g agyshare "$V/requests-in"   # setgid: per-slug drops get agyshare
step install -d -m 0700 -o root -g root "$V/requests"
step install -d -m 2750 -o root -g agyfleet "$V/results"
step install -d -m 0700 -o root -g root /var/log/agy-fleet

note "5. config /etc/agy-fleet/fleet.json"
step install -d -m 0750 -o root -g agyfleet /etc/agy-fleet
if [[ -n $PY ]]; then
  CFG=$("$PY" - "$ORG" "$HOST" "$OWNER" "$BOT" "$AGY_BIN" "$FLEET_REPO" "$ALERT_REPO" "$ALERT_ISSUE" "$HIDE" "$MODEL" <<'PY'
import json, sys
org, host, owner, bot, agy_bin, fleet_repo, alert_repo, alert_issue, hide, model = sys.argv[1:11]
d = {
    "org": org,
    "host": host,
    "owner_login": owner,
    "bot_login": bot,
    "agy_bin": agy_bin,
    "fleet_repo": fleet_repo,
    "alert_repo": alert_repo,
    "alert_issue": int(alert_issue),
    "inaccessible_paths": hide.split(),
}
if model:
    d["model"] = model
print(json.dumps(d))
PY
)
  SCFG=$("$PY" -c 'import json,sys;d={"agy_bin":sys.argv[1],"host":sys.argv[2]};sys.argv[3] and d.update(model=sys.argv[3]);print(json.dumps(d))' "$AGY_BIN" "$HOST" "$MODEL")
else
  CFG=$(cat <<JSON
{"org": "$ORG", "host": "$HOST", "owner_login": "$OWNER", "bot_login": "$BOT",
 "agy_bin": "$AGY_BIN", "fleet_repo": "$FLEET_REPO", "alert_repo": "$ALERT_REPO",
 "alert_issue": $ALERT_ISSUE, "inaccessible_paths": []}
JSON
)
  SCFG=$(printf '{"agy_bin": "%s", "host": "%s"}' "$AGY_BIN" "$HOST")
fi
echo "$CFG"
if [[ $APPLY -eq 1 ]]; then printf '%s\n' "$CFG" > /etc/agy-fleet/fleet.json; chown root:agyfleet /etc/agy-fleet/fleet.json; chmod 0640 /etc/agy-fleet/fleet.json; fi
note "   session config (no secrets, readable inside the sandbox): /opt/agy-fleet/session.json = $SCFG"
if [[ $APPLY -eq 1 ]]; then printf '%s\n' "$SCFG" > /opt/agy-fleet/session.json; chmod 0644 /opt/agy-fleet/session.json; fi

note "6. sudoers: agyfleet may ONLY run the fleet-unit wrapper"
SUDO_LINE='agyfleet ALL=(root) NOPASSWD: /opt/agy-fleet/bin/fleet-unit'
echo "$SUDO_LINE"
if [[ $APPLY -eq 1 ]]; then
  printf '%s\n' "$SUDO_LINE" > /etc/sudoers.d/agy-fleet.tmp; chmod 0440 /etc/sudoers.d/agy-fleet.tmp
  visudo -cf /etc/sudoers.d/agy-fleet.tmp && mv /etc/sudoers.d/agy-fleet.tmp /etc/sudoers.d/agy-fleet
fi

note "7. systemd units + host drop-in (hidden paths: ${HIDE:-none})"
for u in "${UNITS[@]}"; do step install -m 0644 "$SRC/install/systemd/$u" "/etc/systemd/system/$u"; done
for t in agy-session@ agy-export@; do
  step install -d -m 0755 "/etc/systemd/system/$t.service.d"
  DROP="[Service]"$'\n'
  for pth in $HIDE; do DROP+="InaccessiblePaths=-$pth"$'\n'; done
  echo "$DROP"
  if [[ $APPLY -eq 1 ]]; then printf '%s' "$DROP" > "/etc/systemd/system/$t.service.d/10-host.conf"; fi
done
step systemctl daemon-reload

note "8. owner steps (Claude does not handle tokens):"
cat <<EOF
   a) bot login for the watcher:   sudo -u agyfleet -i gh auth login      ($TOKEN_HINT)
                                    sudo -u agyfleet -i gh auth setup-git
   b) helper token (same PAT):      install -m 600 -o root /dev/stdin /etc/agy-fleet/helper.token   (paste, Ctrl+D)
   c) agy sign-in for the worker:   sudo -u agyw -i $AGY_BIN       (sign in, then /exit)
   then:  $0 --org "$ORG" --host "$HOST" --owner "$OWNER" --bot "$BOT" --agy-bin "$AGY_BIN" --hide "$HIDE" --apply --start
EOF

if [[ $START -eq 1 ]]; then
  note "9. start"
  [[ -s /etc/agy-fleet/helper.token ]] || { echo "helper token missing (step 8b)" >&2; exit 1; }
  step systemctl enable --now agy-fleet-helper.service agy-fleet-watcher.service
fi
note "done. Live view: agent-watch   Undo: $0 --uninstall --apply"
