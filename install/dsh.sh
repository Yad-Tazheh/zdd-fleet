#!/bin/bash
# Add the dsh worker (DeepSeek Harness CLI) to a host that already runs the fleet.
# DRY RUN by default: prints every step, changes nothing.
#
#   dsh.sh --provider <id> --base-url <https://host/v1> --key-env <ENV_NAME> \
#          --model <default model> [--models "m1 m2"] [--apply]
#   dsh.sh --uninstall [--apply]
#
# Installs, all under /opt/agy-fleet and root-owned (the worker cannot change them):
#   node/   Node.js (official tarball, sha256-checked; not on the system PATH)
#   dsh/    @deepseek-ai/dsh from npm, pinned
# and writes the worker's dsh profile "fleet" (one OpenAI-style provider) in /home/agyw/.dsh.
# The API key is NOT handled here: the owner types it into /home/agyw/.dsh/.env (step printed at the end).
set -euo pipefail

NODE_VERSION="v24.22.1" DSH_VERSION="0.2.2-rc.3"
PROVIDER="" BASE_URL="" KEY_ENV="" MODEL="" MODELS="" APPLY=0 UNINSTALL=0
while [[ $# -gt 0 ]]; do
  case $1 in
    --provider) PROVIDER=$2; shift 2;; --base-url) BASE_URL=$2; shift 2;; --key-env) KEY_ENV=$2; shift 2;;
    --model) MODEL=$2; shift 2;; --models) MODELS=$2; shift 2;;
    --node-version) NODE_VERSION=$2; shift 2;; --dsh-version) DSH_VERSION=$2; shift 2;;
    --apply) APPLY=1; shift;; --uninstall) UNINSTALL=1; shift;;
    -h|--help)
      echo "Usage: install/dsh.sh --provider <id> --base-url <https://host/v1> --key-env <ENV> --model <m> [--models \"m1 m2\"] [--apply]"
      echo "       install/dsh.sh --uninstall [--apply]"
      exit 0;;
    *) echo "unknown arg $1" >&2; exit 2;;
  esac
done
[[ $(id -u) -eq 0 || $APPLY -eq 0 ]] || { echo "run as root (or without --apply for a dry run)" >&2; exit 1; }
step() { echo "+ $*"; if [[ $APPLY -eq 1 ]]; then "$@"; fi; }
note() { echo "# $*"; }
[[ $APPLY -eq 1 ]] && note "APPLY mode" || note "DRY RUN (add --apply to make changes)"

O=/opt/agy-fleet
DSH_HOME=/home/agyw/.dsh
PROFILE=$DSH_HOME/profiles/fleet

# merge keys into a JSON config file, keeping owner and mode:  set_keys <file> <json object>
set_keys() {
  echo "+ merge into $1: $2"
  [[ $APPLY -eq 1 ]] || return 0
  python3 - "$1" "$2" <<'PY'
import json, os, sys
path, new = sys.argv[1], json.loads(sys.argv[2])
cfg = json.load(open(path, encoding="utf-8"))
for k, v in new.items():
    if v is None:
        cfg.pop(k, None)
    else:
        cfg[k] = v
st = os.stat(path)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(cfg, f)
    f.write("\n")
os.chown(tmp, st.st_uid, st.st_gid)
os.chmod(tmp, st.st_mode & 0o777)
os.replace(tmp, path)
PY
}

if [[ $UNINSTALL -eq 1 ]]; then
  OFF='{"workers": ["agy"], "dsh_provider": null, "dsh_model": null, "dsh_models": null}'
  set_keys /etc/agy-fleet/fleet.json "$OFF"
  set_keys $O/session.json "$OFF"
  step rm -rf $O/node $O/dsh
  note "kept $DSH_HOME (profile, key, dsh sessions). Remove it by hand if you want: rm -rf $DSH_HOME"
  note "then restart the watcher: systemctl restart agy-fleet-watcher"
  exit 0
fi

[[ $PROVIDER =~ ^[A-Za-z0-9._-]{1,60}$ ]] || { echo "bad or missing --provider" >&2; exit 2; }
[[ $BASE_URL =~ ^https://[A-Za-z0-9._:/-]{1,200}$ ]] || { echo "bad or missing --base-url (https only)" >&2; exit 2; }
[[ $KEY_ENV =~ ^[A-Z][A-Z0-9_]{1,60}$ ]] || { echo "bad or missing --key-env" >&2; exit 2; }
[[ $MODEL =~ ^[A-Za-z0-9._/:-]{1,80}$ ]] || { echo "bad or missing --model" >&2; exit 2; }
[[ $NODE_VERSION =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ && $DSH_VERSION =~ ^[A-Za-z0-9._-]{1,40}$ ]] || { echo "bad version" >&2; exit 2; }
MODELS="${MODELS:-$MODEL}"
case " $MODELS " in *" $MODEL "*) ;; *) MODELS="$MODEL $MODELS";; esac
for m in $MODELS; do [[ $m =~ ^[A-Za-z0-9._/:-]{1,80}$ ]] || { echo "bad model name $m" >&2; exit 2; }; done
[[ -d $O/fleet && -f $O/session.json ]] || { echo "the fleet is not installed here (run install.sh first)" >&2; if [[ $APPLY -eq 1 ]]; then exit 1; fi; }
[[ -f $O/fleet/dsh.py && -f $O/bin/dsh ]] || note "WARNING: $O has no dsh backend yet: deploy the fleet code (fleet/ hooks/ bin/) too"

note "1. Node.js $NODE_VERSION -> $O/node (private to the fleet)"
case $(uname -m) in x86_64) ARCH=x64;; aarch64) ARCH=arm64;; *) echo "unsupported CPU $(uname -m)" >&2; exit 1;; esac
TAR="node-$NODE_VERSION-linux-$ARCH.tar.xz"
if [[ -x $O/node/bin/node && $($O/node/bin/node -v 2>/dev/null) == "$NODE_VERSION" ]]; then
  note "   already there"
else
  echo "+ download https://nodejs.org/dist/$NODE_VERSION/$TAR, check it against SHASUMS256.txt, unpack"
  if [[ $APPLY -eq 1 ]]; then
    T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
    curl -fsSL --retry 3 -o "$T/$TAR" "https://nodejs.org/dist/$NODE_VERSION/$TAR"
    curl -fsSL --retry 3 -o "$T/SHASUMS256.txt" "https://nodejs.org/dist/$NODE_VERSION/SHASUMS256.txt"
    (cd "$T" && grep " $TAR\$" SHASUMS256.txt | sha256sum -c -)
    rm -rf $O/node.new && mkdir -p $O/node.new
    tar -xJf "$T/$TAR" -C $O/node.new --strip-components=1 --no-same-owner
    rm -rf $O/node && mv $O/node.new $O/node
  fi
fi

note "2. dsh $DSH_VERSION -> $O/dsh (npm, pinned)"
if [[ -f $O/dsh/node_modules/@deepseek-ai/dsh/package.json ]] && grep -q "\"version\": \"$DSH_VERSION\"" $O/dsh/node_modules/@deepseek-ai/dsh/package.json; then
  note "   already there"
else
  step mkdir -p $O/dsh
  step env PATH="$O/node/bin:$PATH" npm install --prefix $O/dsh --no-audit --no-fund --omit=dev "@deepseek-ai/dsh@$DSH_VERSION"
fi
step chown -R root:root $O/node $O/dsh
step chmod -R go-w $O/node $O/dsh
step chmod 755 $O/bin/dsh

note "3. dsh profile 'fleet' for the worker ($PROFILE)"
MODEL_YAML=""
for m in $MODELS; do MODEL_YAML+="          - id: \"$m\""$'\n'"            name: \"$m\""$'\n'"            contextWindow: 1000000"$'\n'"            input:"$'\n'"              - text"$'\n'; done
PATCH=$(cat <<YAML
# written by install/dsh.sh; the fleet picks the model per task with a --patch overlay
- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: "$PROVIDER"
    model: "$MODEL"
- id: llm-pi-ai
  name: "@deepseek-ai/dsh-llm-pi-ai"
  config:
    providers:
      "$PROVIDER":
        apiKeyEnv: $KEY_ENV
        api: openai-completions
        baseURL: $BASE_URL
        models:
$MODEL_YAML
YAML
)
PKG='{"name": "dsh-profile-fleet", "private": true, "dependencies": {}, "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless"]}}}'
echo "$PATCH"
step install -d -m 0700 -o agyw -g agyw $DSH_HOME
step install -d -m 0755 -o agyw -g agyw $DSH_HOME/profiles $PROFILE
if [[ $APPLY -eq 1 ]]; then
  printf '%s\n' "$PKG" > $PROFILE/package.json
  printf '[]\n' > $PROFILE/cordis.yml
  printf '%s\n' "$PATCH" > $PROFILE/cordis.patch.yml
  chown agyw:agyw $PROFILE/package.json $PROFILE/cordis.yml $PROFILE/cordis.patch.yml
fi

note "4. fleet config: this host now takes worker:dsh tasks"
MODELS_JSON=$(python3 -c 'import json,sys;print(json.dumps(sys.argv[1].split()))' "$MODELS")
ON="{\"workers\": [\"agy\", \"dsh\"], \"dsh_provider\": \"$PROVIDER\", \"dsh_model\": \"$MODEL\", \"dsh_models\": $MODELS_JSON}"
set_keys /etc/agy-fleet/fleet.json "$ON"
set_keys $O/session.json "$ON"

note "5. owner step (Claude does not handle keys): put the API key where only the worker reads it"
cat <<EOF
   install -m 600 -o agyw -g agyw /dev/stdin $DSH_HOME/.env
   then type:  $KEY_ENV=<the key>   and press Enter, Ctrl+D
   The worker itself can read this key (like agy's sign-in), so use a low-value key.
   Check (prints the key's length only):  awk -F= '/^$KEY_ENV=/{print length(\$2)}' $DSH_HOME/.env
   Then:  systemctl restart agy-fleet-watcher
EOF
note "done. Undo: $0 --uninstall --apply"
