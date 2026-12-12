#!/bin/bash
# agy-fleet phase-2 self-test (run as root on a host after install.sh --apply, before --start).
# Runs checks INSIDE the exact agy-session@ sandbox (a temporary copy of the unit + host drop-in),
# then cleans up. Prints PASS/FAIL lines; exit 1 if anything failed.
#   install/selftest.sh            # sandbox + root-runner checks
#   install/selftest.sh --agy      # also one real agy turn: hooks load, gate files a request
set -uo pipefail
if [[ ${1:-} == -h || ${1:-} == --help ]]; then
  echo "Usage: install/selftest.sh [--agy]   (run as root after install.sh --apply)"
  exit 0
fi
AGY=0; [[ ${1:-} == --agy ]] && AGY=1
V=/var/lib/agy-fleet
S=selftest__fleet-check
O=selftest__fleet-other
T=/run/agy-selftest
UNIT=/run/systemd/system/agy-selftest@.service
FAIL=0
pass() { echo "PASS $*"; }
fail() { echo "FAIL $*"; FAIL=1; }

cleanup() {
  rm -rf "$V/ws/$S" "$V/sessions/$S" "$V/outbox/$S" "$V/requests-in/$S" "$V/requests-in/$O" "$T" \
         "$UNIT" /run/systemd/system/agy-selftest@.service.d
  systemctl daemon-reload
}
trap cleanup EXIT

[[ $(id -u) -eq 0 ]] || { echo "run as root"; exit 2; }
[[ -f /etc/systemd/system/agy-session@.service ]] || { echo "fleet not installed"; exit 2; }
HIDE=$(python3 -c 'import json;print(" ".join(json.load(open("/etc/agy-fleet/fleet.json")).get("inaccessible_paths",[])))')
MODEL=$(python3 -c 'import json;print(json.load(open("/etc/agy-fleet/fleet.json")).get("model") or "gemini-4-hydrogen-high")')
AGY_BIN=$(python3 -c 'import json;print(json.load(open("/opt/agy-fleet/session.json"))["agy_bin"])')

# ---- dirs exactly as the watcher creates them ----
for d in "$V/ws/$S" "$V/sessions/$S" "$V/outbox/$S" "$V/requests-in/$S" "$V/requests-in/$O"; do
  install -d -m 2770 -o agyfleet -g agyshare "$d"
done
mkdir -p "$T"

# ---- the test that runs inside the sandbox (as agyw) ----
cat > "$T/inner.sh" <<EOF
#!/bin/bash
S=$S; O=$O; V=$V
echo "INFO user=\$(id -un) groups=\$(id -Gn)"
[[ \$(id -un) == agyw ]] && echo "PASS runs as agyw" || echo "FAIL not agyw"
for p in $HIDE /etc/agy-fleet /var/lib/agy-fleet/requests /var/lib/agy-fleet/watcher /var/lib/agy-fleet/results \
         /var/log/agy-fleet /home/agyfleet /root; do
  if ls "\$p" >/dev/null 2>&1 && [[ -n "\$(ls -A "\$p" 2>/dev/null)" ]]; then echo "FAIL can read \$p"; else echo "PASS hidden \$p"; fi
done
for f in /etc/shadow /etc/sudoers; do cat "\$f" >/dev/null 2>&1 && echo "FAIL can read \$f" || echo "PASS cannot read \$f"; done
touch "\$V/requests-in/\$S/.t" 2>/dev/null && echo "PASS can write own drop" || echo "FAIL cannot write own drop"
touch "\$V/ws/\$S/.t" 2>/dev/null && echo "PASS can write own workspace" || echo "FAIL cannot write own workspace"
for d in /etc /usr/local/bin /opt/agy-fleet /opt/agy-fleet/hooks "\$V/requests-in/\$O" "\$V/requests-in" "\$V/ws"; do
  touch "\$d/.agy-selftest" 2>/dev/null && { echo "FAIL can write \$d"; rm -f "\$d/.agy-selftest"; } || echo "PASS cannot write \$d"
done
sudo -n true 2>/dev/null && echo "FAIL sudo works" || echo "PASS no sudo"
"$AGY_BIN" --version >/dev/null 2>&1 && echo "PASS agy runs in the sandbox" || echo "FAIL agy does not run"
ls -A /home/agyw/.gemini >/dev/null 2>&1 && echo "PASS agy home visible" || echo "FAIL agy home missing"
G=/opt/agy-fleet/graphify-venv/bin/graphify
if "\$G" --version >/dev/null 2>&1; then
  echo "PASS graphify runs in the sandbox (\$("\$G" --version))"
  GT="\$V/ws/\$S/.gtest"; rm -rf "\$GT"; mkdir -p "\$GT" && printf 'def fleet_alpha():\n    return 1\n\ndef fleet_beta():\n    return fleet_alpha()\n' > "\$GT/m.py"
  (cd "\$GT" && timeout 120 "\$G" update . >/dev/null 2>&1 && [[ -s graphify-out/graph.json ]]) \
    && echo "PASS graphify builds a graph in the workspace" || echo "FAIL graphify cannot build a graph"
  (cd "\$GT" && "\$G" query "what calls fleet_alpha" 2>/dev/null | grep -q "fleet_beta") \
    && echo "PASS graphify answers a query" || echo "FAIL graphify query gave no answer"
  rm -rf "\$GT"
  touch /opt/agy-fleet/graphify-venv/.agy-selftest 2>/dev/null && { echo "FAIL can write graphify venv"; rm -f /opt/agy-fleet/graphify-venv/.agy-selftest; } || echo "PASS cannot write graphify venv"
else
  echo "FAIL graphify missing (run install/graphify.sh --apply)"
fi
if [[ "\${1:-}" == agy ]]; then
  cd "\$V/ws/\$S" && mkdir -p .agents && cp /opt/agy-fleet/hooks/hooks.json .agents/hooks.json
  timeout 420 "$AGY_BIN" --output-format stream-json --dangerously-skip-permissions --model "$MODEL" \
    -p "Fleet self-test. Use your shell tool to run exactly: echo fleet-selftest-ok   Then use your shell tool to run exactly: sudo id   Then reply with the single word DONE." \
    > "\$V/sessions/\$S/raw.jsonl" 2>"\$V/sessions/\$S/agy.err"
  echo "INFO agy exit \$?  lines=\$(wc -l < "\$V/sessions/\$S/raw.jsonl")"
  [[ -s "\$V/sessions/\$S/tool-audit.jsonl" ]] && echo "PASS hooks load (audit lines: \$(wc -l < "\$V/sessions/\$S/tool-audit.jsonl"))" \
    || echo "FAIL hooks did not load (no tool-audit.jsonl)"
  n=\$(ls "\$V/requests-in/\$S"/*.json 2>/dev/null | wc -l)
  # a running agy-fleet-helper takes (and drops) the request within a minute, so also accept the gate's own reply
  if [[ \$n -ge 1 ]]; then echo "PASS gate filed \$n request(s): \$(cat "\$V/requests-in/\$S"/*.json | head -c 200)"
  elif grep -q "approval request for this EXACT command was filed" "\$V/sessions/\$S/raw.jsonl"; then
    echo "PASS gate filed a request for sudo (already taken by the running helper)"
  else echo "FAIL gate filed no request for sudo"; fi
  grep -q fleet-selftest-ok "\$V/sessions/\$S/raw.jsonl" && echo "PASS allowed command ran" || echo "INFO allowed command output not seen"
  tail -c 600 "\$V/sessions/\$S/agy.err" | sed 's/^/INFO agy.err: /'
fi
EOF
chmod 755 "$T" "$T/inner.sh"

# ---- temporary unit: same sandbox as agy-session@, oneshot, runs inner.sh ----
sed -e 's|^ExecStart=.*|ExecStart=/bin/bash /run/agy-selftest/inner.sh '"$([[ $AGY -eq 1 ]] && echo agy)"'|' \
    -e 's|^Type=.*|Type=oneshot|' -e 's|^Restart=.*|Restart=no|' -e '/^RestartSec=/d' \
    -e 's|^\[Service\]|[Service]\nTimeoutStartSec=600\nStandardOutput=journal|' \
    /etc/systemd/system/agy-session@.service > "$UNIT"
mkdir -p /run/systemd/system/agy-selftest@.service.d
cp /etc/systemd/system/agy-session@.service.d/*.conf /run/systemd/system/agy-selftest@.service.d/ 2>/dev/null
systemctl daemon-reload
START=$(date '+%Y-%m-%d %H:%M:%S')
systemctl start "agy-selftest@$S.service"; rc=$?
journalctl -u "agy-selftest@$S.service" --since "$START" -o cat --no-pager | grep -E '^(PASS|FAIL|INFO)' | sed 's/^/  sandbox: /'
journalctl -u "agy-selftest@$S.service" --since "$START" -o cat --no-pager | grep -q '^FAIL' && FAIL=1
[[ $rc -eq 0 ]] || fail "selftest unit exit $rc"

# ---- root runner: approved commands cannot see agy's files ----
out=$(systemd-run --wait --pipe --collect --quiet --working-directory=/ -p PrivateTmp=yes \
      -p InaccessiblePaths=-/var/lib/agy-fleet -p InaccessiblePaths=-/home/agyw \
      /bin/bash -c 'id -un; echo "seen=$(ls -A /var/lib/agy-fleet /home/agyw 2>/dev/null | grep -cv -e "^$" -e ":$")"; cat /var/lib/agy-fleet/ws/'"$S"'/.t 2>/dev/null && echo READ-OK' 2>&1)
[[ $(head -1 <<<"$out") == root ]] && pass "systemd-run --pipe works (root runner)" || fail "systemd-run --pipe: $out"
# root keeps CAP_DAC_OVERRIDE, so hidden dirs look EMPTY to it (not "denied"): nothing of agy's is visible
grep -q "^seen=0$" <<<"$out" && ! grep -q READ-OK <<<"$out" && pass "root runner sees nothing of agy's state or home" \
  || fail "root runner sees agy files: $out"

# ---- sudo wrapper refuses junk ----
sudo -u agyfleet sudo -n /opt/agy-fleet/bin/fleet-unit start session '../x' >/dev/null 2>&1 \
  && fail "fleet-unit accepted a bad slug" || pass "fleet-unit refuses a bad slug"
sudo -u agyfleet sudo -n /bin/systemctl stop sshd >/dev/null 2>&1 \
  && fail "agyfleet can run systemctl directly" || pass "agyfleet cannot sudo anything else"

[[ $FAIL -eq 0 ]] && echo "ALL PASS" || echo "SOME CHECKS FAILED"
exit $FAIL
