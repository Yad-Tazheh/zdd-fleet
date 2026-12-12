# Shared config loader and helpers for boss/*.sh scripts.

# Load ~/.config/zdd-fleet/boss.env (or $FLEET_BOSS_ENV) without overriding env vars already set.
load_boss_env() {
  local f="${FLEET_BOSS_ENV:-}"
  if [[ -z $f && -n ${HOME:-} ]]; then
    f="$HOME/.config/zdd-fleet/boss.env"
  fi
  [[ -n $f && -f $f ]] || return 0
  local line k v
  while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}
    [[ $line =~ ^[[:space:]]*(#|$) ]] && continue
    if [[ $line =~ ^[[:space:]]*(export[[:space:]]+)?(FLEET_[A-Z0-9_]+)[[:space:]]*=[[:space:]]*(.*)$ ]]; then
      k=${BASH_REMATCH[2]}
      v=${BASH_REMATCH[3]}
      v=${v#"${v%%[![:space:]]*}"}
      v=${v%"${v##*[![:space:]]}"}
      if [[ $v =~ ^\"([^\"]*)\"([[:space:]]*(#.*)?)?$ ]]; then
        v=${BASH_REMATCH[1]}
      elif [[ $v =~ ^\'([^\']*)\'([[:space:]]*(#.*)?)?$ ]]; then
        v=${BASH_REMATCH[1]}
      else
        v=${v%%[[:space:]]#*}
        v=${v%"${v##*[![:space:]]}"}
      fi
      [[ -n ${!k:-} ]] || export "$k=$v"
    fi
  done < "$f"
}

# Prefix $1 with $FLEET_ORG/ when it has no slash and FLEET_ORG is set.
qualify_repo() {
  local r=$1
  if [[ -n $r && $r != */* && -n ${FLEET_ORG:-} ]]; then
    printf '%s/%s\n' "$FLEET_ORG" "$r"
  else
    printf '%s\n' "$r"
  fi
}

find_python() {
  if command -v python3 >/dev/null 2>&1; then
    printf 'python3\n'
  elif command -v python >/dev/null 2>&1; then
    printf 'python\n'
  else
    echo "python3 or python is required" >&2
    return 1
  fi
}
