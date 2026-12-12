#!/bin/bash
# Install graphify (code knowledge graph) for the fleet's workers. Part of install.sh; can also run alone.
#   graphify.sh [--apply] [--install-python] [--uninstall]
# Dry run by default. graphify lives in a root-owned venv under /opt/agy-fleet, so workers can run it
# but not change it. It needs Python 3.10 to 3.14; --install-python adds one from the distro repo if missing.
set -euo pipefail

GRAPHIFY_VERSION=0.9.107          # pinned; bump on purpose, then rerun with --apply
VENV=/opt/agy-fleet/graphify-venv
LINK=/usr/local/bin/graphify
APPLY=0 INSTALL_PY=0 UNINSTALL=0
while [[ $# -gt 0 ]]; do
  case $1 in
    --apply) APPLY=1; shift;; --install-python) INSTALL_PY=1; shift;; --uninstall) UNINSTALL=1; shift;;
    -h|--help)
      echo "Usage: install/graphify.sh [--apply] [--install-python] [--uninstall]"
      exit 0;;
    *) echo "unknown arg $1" >&2; exit 2;;
  esac
done
[[ $(id -u) -eq 0 || $APPLY -eq 0 ]] || { echo "run as root (or without --apply for a dry run)" >&2; exit 1; }
step() { echo "+ $*"; if [[ $APPLY -eq 1 ]]; then "$@"; fi; }
note() { echo "# $*"; }
[[ $APPLY -eq 1 ]] && note "graphify: APPLY mode" || note "graphify: DRY RUN (add --apply to make changes)"

if [[ $UNINSTALL -eq 1 ]]; then
  step rm -rf "$VENV"
  step rm -f "$LINK"
  exit 0
fi

find_python() {
  local c
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys,venv,ensurepip;sys.exit(0 if (3,10)<=sys.version_info[:2]<=(3,14) else 1)' 2>/dev/null; then
      command -v "$c"; return 0
    fi
  done
  return 1
}

PY=$(find_python || true)
if [[ -z $PY ]]; then
  if command -v dnf >/dev/null; then PKG=(dnf install -y python3.12); else PKG=(apt-get install -y python3-venv); fi
  if [[ $INSTALL_PY -eq 1 ]]; then
    note "no Python 3.10+ with venv found; installing one from the distro repo"
    step "${PKG[@]}"
    PY=$(find_python || true)
  else
    echo "graphify needs Python 3.10 to 3.14 with venv. Run '${PKG[*]}' or pass --install-python." >&2
    if [[ $APPLY -eq 1 ]]; then exit 1; fi
  fi
fi
note "python for graphify: ${PY:-'(after install)'}"

if [[ -x $VENV/bin/graphify ]] && "$VENV/bin/graphify" --version 2>/dev/null | grep -qF "$GRAPHIFY_VERSION"; then
  note "graphify $GRAPHIFY_VERSION already installed"
else
  step rm -rf "$VENV"
  step "${PY:-python3}" -m venv "$VENV"
  step "$VENV/bin/pip" install --quiet --no-input --disable-pip-version-check "graphifyy==$GRAPHIFY_VERSION"
fi
step chown -R root:root "$VENV"
step chmod -R go-w "$VENV"
step ln -sf "$VENV/bin/graphify" "$LINK"
if [[ $APPLY -eq 1 ]]; then
  "$LINK" --version | grep -qF "$GRAPHIFY_VERSION" || { echo "graphify did not install correctly" >&2; exit 1; }
  note "graphify ready: $("$LINK" --version)"
fi
