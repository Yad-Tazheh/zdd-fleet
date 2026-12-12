# shared: make sure the fleet labels exist in a repo
ensure_labels() {
  local repo=$1
  shift || true
  gh label create agy-task       -R "$repo" -c 5319e7 -d "task for an agy worker" --force >/dev/null
  gh label create agy-taken      -R "$repo" -c 0e8a16 -d "picked up by a worker" --force >/dev/null
  gh label create agy-failed     -R "$repo" -c b60205 -d "worker gave up" --force >/dev/null
  gh label create needs-approval -R "$repo" -c fbca04 -d "server change waits for the owner" --force >/dev/null
  gh label create worker:dsh     -R "$repo" -c d4c5f9 -d "run on the dsh worker instead of agy" --force >/dev/null
  local raw="$*" h
  for h in ${raw//,/ }; do
    [[ -n $h ]] || continue
    gh label create "host:$h" -R "$repo" -c 1d76db -d "runs on $h" --force >/dev/null
  done
}
