#!/usr/bin/env python3
"""agy PreToolUse gate (runs as agyw).

This is a CONVENIENCE layer, not a security wall: Phase-0 tests showed agy can disable
any hook through a hooks.json it can write. Real walls: systemd sandbox, no-sudo user,
bot with triage-only GitHub access. This gate turns server-change attempts into clean
approval requests instead of failed commands, and keeps agy inside its workspace.

Output contract (agy hooks): {"decision": "allow"|"deny", "reason": "..."}
Never "ask"/"force_ask": nobody can answer prompts in headless mode.
"""
import json
import os
import posixpath
import re
import sys
import uuid

STATE_ROOT = os.environ.get("AGY_FLEET_STATE", "/var/lib/agy-fleet")

# Programs that change the server when they start a command segment (after ; && || | $( ` ...).
SERVER_CMDS = {
    "sudo", "su", "doas", "pkexec", "apt", "apt-get", "aptitude", "yum", "dnf", "zypper", "snap",
    "flatpak", "crontab", "at", "batch", "iptables", "ip6tables", "nft", "ufw", "firewall-cmd",
    "mount", "umount", "swapon", "swapoff", "modprobe", "insmod", "rmmod", "reboot", "shutdown",
    "poweroff", "halt", "init", "telinit", "kill", "pkill", "killall", "useradd", "usermod",
    "userdel", "groupadd", "groupdel", "passwd", "chpasswd", "visudo", "docker", "podman",
    "kubectl", "tool.sh", "nsenter", "chroot",
}
# Programs that only change the server with certain arguments.
SERVER_SUBCMDS = {
    "systemctl": re.compile(r"\b(start|stop|restart|reload|enable|disable|mask|unmask|daemon-reload|kill|edit|set-property|isolate|reboot|poweroff)\b"),
    "service": re.compile(r"\b(start|stop|restart|reload|force-reload)\b"),
    "dpkg": re.compile(r"(^|\s)(-i|--install|-r|--remove|-P|--purge|--configure)\b"),
    "rpm": re.compile(r"(^|\s)-[iUeF]"),
    "sysctl": re.compile(r"(^|\s)(-w|--write|-p|--load)\b"),
}
# Service paths that are off limits anywhere in a command.
SERVER_PATHS = re.compile(r"/opt/icewarp\b|/var/ossec\b|/etc/wazuh|/usr/share/wazuh")
PIPE_TO_SHELL = re.compile(r"\|\s*(?:\S*/)?(?:ba|z|da|k)?sh\b")
# Paths outside the workspace that must not be written (checked together with a write verb).
PROTECTED_PREFIX = r"(?:/etc|/usr|/opt|/boot|/root|/srv|/lib|/lib64|/bin|/sbin|/home|/var(?!/lib/agy-fleet/ws/))"
WRITE_RE = re.compile(
    r"(?:>>?\s*"
    r"|\b(?:tee(?:\s+-a)?|cp|mv|rm|rmdir|install|truncate|chmod|chown|chgrp|ln|touch|mkdir|rsync)\b[^;&|]*\s"
    r"|\bsed\s+-i\S*[^;&|]*\s"
    r"|\bdd\b[^;&|]*\bof=)"
    + PROTECTED_PREFIX)
TAMPER_RE = re.compile(r"hooks\.json|\.gemini/config|/opt/agy-fleet|/etc/agy-fleet|/etc/sudoers|requests-in/\S*\.\.")
SEGMENT_SPLIT = re.compile(r"\$\(|`|&&|\|\||[;&|(){}\n]")
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$")
WRAPPERS = {"env", "nohup", "nice", "ionice", "timeout", "stdbuf", "time", "command", "exec", "xargs", "busybox"}

PATH_KEYS = ("file", "path", "target", "dir", "cwd")


def segments(cmd):
    """Yield (program basename, rest) for each command segment."""
    for seg in SEGMENT_SPLIT.split(cmd):
        words = seg.strip().split()
        # drop VAR=x prefixes and harmless wrappers (plus their flag / number args)
        while words and (ENV_ASSIGN.match(words[0]) or os.path.basename(words[0]) in WRAPPERS
                         or (words[0].startswith("-") and len(words) > 1) or words[0].isdigit()):
            words = words[1:]
        if words:
            yield os.path.basename(words[0]), " ".join(words[1:])


def classify_command(cmd):
    """Return (kind, why). kind: 'allow' | 'request' | 'deny'."""
    if TAMPER_RE.search(cmd):
        return "deny", "touches agy-fleet hook/config files"
    for prog, rest in segments(cmd):
        if prog in SERVER_CMDS:
            return "request", f"server change ({prog})"
        sub = SERVER_SUBCMDS.get(prog)
        if sub:
            m = sub.search(rest)
            if m:
                return "request", f"server change ({prog} {m.group(0).strip()})"
    if SERVER_PATHS.search(cmd):
        return "request", "touches a protected service path"
    if PIPE_TO_SHELL.search(cmd):
        return "request", "pipes into a shell"
    if WRITE_RE.search(cmd):
        return "request", "writes outside the workspace"
    return "allow", ""


def outside_workspace(path, ws):
    # servers are Linux: always use POSIX path rules
    if not path or not isinstance(path, str) or not posixpath.isabs(path):
        return False
    real = posixpath.normpath(path)
    ws = posixpath.normpath(ws)
    return not (real == ws or real.startswith(ws + "/"))


def file_tool_violation(tool_args, ws):
    for key, val in (tool_args or {}).items():
        if any(k in key.lower() for k in PATH_KEYS) and isinstance(val, str):
            if TAMPER_RE.search(val):
                return f"{key} points at agy-fleet hook/config files"
            if outside_workspace(val, ws):
                return f"{key} is outside the workspace ({val})"
    return ""


def file_request(slug, cmd, why, root=STATE_ROOT):
    """Drop a one-command plan request into THIS session's drop folder.
    The helper takes slug from the folder and repo/issue from the watcher; it re-validates all."""
    req = {"cmds": [cmd], "reason": why[:300]}
    name = os.path.join(root, "requests-in", slug, f"{uuid.uuid4().hex}.json")
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(fd, "w", encoding="ascii", errors="replace") as f:
        json.dump(req, f)
    return name


def decide(payload, ws, slug, root=STATE_ROOT, filer=file_request):
    tool = payload.get("toolCall") or {}
    name = tool.get("name", "")
    args = tool.get("args") or {}
    if name == "run_command":
        cmd = str(args.get("CommandLine", ""))
        kind, why = classify_command(cmd)
        if kind == "deny":
            return {"decision": "deny", "reason": f"Blocked: {why}. Do not retry or work around this."}
        if kind == "request":
            try:
                filer(slug, cmd, why, root)
            except Exception as e:
                return {"decision": "deny", "reason": f"Blocked: {why}. Could not file an approval request ({e}). Report this and stop."}
            return {"decision": "deny", "reason": (
                f"Server change needs the owner's approval ({why}). An approval request for this EXACT "
                "command was filed. Do NOT retry it or try variants. Continue with work that does not need it, "
                "or end your turn with 'waiting for approval'. The result will arrive as a new message.")}
        return {"decision": "allow"}
    bad = file_tool_violation(args, ws)
    if bad:
        return {"decision": "deny", "reason": f"Blocked: {bad}. Only edit files inside your workspace ({ws})."}
    return {"decision": "allow"}


def workspace_from(payload):
    hook_dir = os.getcwd()  # agy runs hooks in the folder that holds hooks.json (<ws>/.agents)
    if os.path.basename(hook_dir) == ".agents":
        return os.path.dirname(hook_dir)
    return payload.get("cwd") or hook_dir


def main():
    try:
        payload = json.load(sys.stdin)
        ws = workspace_from(payload)
        out = decide(payload, ws, os.path.basename(os.path.normpath(ws)))
    except Exception as e:  # fail closed
        out = {"decision": "deny", "reason": f"gate error: {e}"}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
