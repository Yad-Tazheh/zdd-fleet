"""dsh (DeepSeek Harness) backend for the session runner.

dsh headless runs ONE task per process: `dsh --profile P --json [--session-id S] -` reads the
task from stdin, prints NDJSON events and exits (0 = done, 1 = aborted or error). So this
backend starts one dsh process per inbox message and writes the same results.jsonl line the
watcher reads for agy. dsh loads no agy hooks: the systemd sandbox is the only wall, and the
rules are put in front of each new task instead of coming from a SessionStart hook.
"""
import json
import os
import re
import subprocess
import time

from fleet.common import append_jsonl, log
from fleet.tokensaver import (compact_with_stats, output_limit, prefix_enabled,
                              stable_prefix, terse_rules, tokensaver_enabled)

RULES = "/opt/agy-fleet/hooks/RULES-dsh.md"
SESSION_ID_RE = re.compile(r"^session-[A-Za-z0-9-]{1,80}$")
NAME_RE = re.compile(r"^[A-Za-z0-9._/:-]{1,80}$")       # dsh model ids may hold "/" (e.g. ocg/deepseek-flash)
PROVIDER_RE = re.compile(r"^[A-Za-z0-9._-]{1,60}$")


def worker_of(line):
    """Worker an inbox line is meant for. Lines written before dsh existed have no field: agy."""
    try:
        w = json.loads(line).get("worker")
    except (ValueError, AttributeError):
        return "agy"
    return "dsh" if w == "dsh" else "agy"


def worker_file(p):
    return os.path.join(p["session"], "worker")


def current_worker(p):
    try:
        return "dsh" if open(worker_file(p)).read().strip() == "dsh" else "agy"
    except FileNotFoundError:
        return "agy"


def set_worker(p, worker):
    with open(worker_file(p), "w") as f:
        f.write(worker)


def session_file(p):
    return os.path.join(p["session"], "dsh-session.txt")


def pick_model(want, cfg):
    return want if want and want in (cfg.get("dsh_models") or []) else cfg.get("dsh_model") or ""


def write_patch(p, cfg, model):
    """Overlay that only picks provider + model; the provider itself is in the host's profile."""
    path = os.path.join(p["session"], "dsh-model.patch.yml")
    provider = cfg.get("dsh_provider") or ""
    if not (NAME_RE.match(model or "") and PROVIDER_RE.match(provider)):
        raise ValueError("dsh_model / dsh_provider missing or malformed in the session config")
    with open(path, "w", encoding="utf-8") as f:
        f.write('- id: agent-default-model\n  name: "@deepseek-ai/dsh-agent-default-model"\n  config:\n'
                f'    provider: "{provider}"\n    model: "{model}"\n')
    return path


def build_argv(cfg, patch, session_id=""):
    argv = [cfg.get("dsh_bin") or "dsh", "--profile", cfg.get("dsh_profile") or "fleet", "--patch", patch, "--json"]
    if session_id:
        argv += ["--session-id", session_id]
    return argv + ["-"]          # task text comes on stdin


def with_rules(text, rules_path=None, cfg=None):
    try:
        with open(rules_path or RULES, encoding="utf-8") as f:
            rules_text = f.read().rstrip()
    except OSError:
        return text
    terse = terse_rules(cfg)
    if terse and terse in text:
        terse = ""
    if prefix_enabled(cfg):
        return stable_prefix({"rules": rules_text, "terse": terse, "body": text})
    prefix = f"{rules_text}\n\n{terse}" if terse else rules_text
    return prefix + "\n\n---\n\n" + text


class Turn:
    """Collects one dsh run's events into the result line the watcher reads."""

    def __init__(self, cfg=None):
        self.cfg = cfg
        self.session = ""
        self.text = ""
        self.errors = []
        self.final = False
        self.use = {"tokens": 0, "steps": 0, "tools": 0}

    def feed(self, ev):
        kind = ev.get("type")
        if kind == "session":
            sid = ev.get("sessionId")
            self.session = sid if isinstance(sid, str) and SESSION_ID_RE.match(sid) else ""
        elif kind == "text":
            if str(ev.get("text") or "").strip():
                self.text = str(ev["text"]).strip()
        elif kind == "tool_call":
            self.use["tools"] += 1
        elif kind == "status":
            if ev.get("phase") == "step_end":
                tok = (ev.get("usage") or {}).get("totalTokens", 0)
                self.use["tokens"] += tok if isinstance(tok, int) and not isinstance(tok, bool) and tok > 0 else 0
                self.use["steps"] += 1
            reason = ev.get("reason") or {}
            if ev.get("phase") == "turn_end" and reason.get("kind") != "completed":
                err = reason.get("error") or {}
                self.errors.append(f"{err.get('code') or reason.get('kind') or 'error'}: {err.get('message') or ''}".strip())
        elif kind == "final":
            self.final = True
            if str(ev.get("text") or "").strip():
                self.text = str(ev["text"]).strip()
            if (ev.get("reason") or {}).get("kind") not in (None, "completed") and not self.errors:
                self.errors.append(str((ev.get("reason") or {}).get("kind")))

    def result(self, exit_code, stderr_tail=""):
        ok = exit_code == 0 and self.final and not self.errors
        compact_before = 0
        compact_after = 0
        resp = self.text
        if resp and tokensaver_enabled(self.cfg):
            resp, rb, ra = compact_with_stats("", resp, cfg=self.cfg)
            if rb > ra:
                compact_before += rb
                compact_after += ra
        error = ""
        if not ok:
            tail = stderr_tail
            if tail and tokensaver_enabled(self.cfg):
                lim = output_limit(self.cfg)
                tail, eb, ea = compact_with_stats("dsh", tail, limit=lim, cfg=self.cfg)
                if eb > ea:
                    compact_before += eb
                    compact_after += ea
            error = "; ".join(self.errors) or tail.strip()[-600:] or f"dsh exited with code {exit_code}"
        out = {"ts": int(time.time()), "status": "SUCCESS" if ok else "ERROR", "response": resp,
               "error": error, "conversation_id": self.session, "worker": "dsh", **self.use}
        if compact_before > compact_after:
            out["compact_before"] = compact_before
            out["compact_after"] = compact_after
        return out


def _clip(s, n=160):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "~"


def format_event(ev):
    """Short line for live.log, or None."""
    t = time.strftime("%H:%M:%S")
    kind = ev.get("type")
    if kind == "session":
        return f"{t} 🚀 dsh session {str(ev.get('sessionId', '?'))[-8:]}"
    if kind == "tool_call":
        inp = ev.get("input") or {}
        return f"{t} 🔧 {ev.get('tool', '?')}: {_clip(inp.get('command') or inp.get('file_path') or json.dumps(inp)[:120])}"
    if kind == "tool_result":
        return f"{t}    {'✅' if ev.get('status') == 'completed' else '❌'}"
    if kind == "final":
        return f"{t} 🏁 {_clip(ev.get('text'), 300)}"
    return None


def run_task(p, cfg, text, fresh, want_model, live, popen=subprocess.Popen):
    """Run one message through dsh and append its result line. Never raises."""
    turn, code, stderr_path = Turn(cfg=cfg), 1, os.path.join(p["session"], "dsh.err")
    try:
        sid = ""
        if fresh:
            try:
                os.remove(session_file(p))
            except FileNotFoundError:
                pass
            text = with_rules(text, cfg=cfg)
        elif os.path.exists(session_file(p)):
            with open(session_file(p)) as f:
                sid = f.read().strip()
            sid = sid if SESSION_ID_RE.match(sid) else ""
        model = pick_model(want_model, cfg)
        argv = build_argv(cfg, write_patch(p, cfg, model), sid)
        env = dict(os.environ, DSH_PERMISSION_MODE="danger-full-access")   # the systemd sandbox is the wall
        live(p, f"{time.strftime('%H:%M:%S')} 📨 dsh task starts (model={model}, {'new' if not sid else 'same'} conversation)")
        with open(stderr_path, "w", encoding="utf-8") as err:
            proc = popen(argv, cwd=p["ws"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                         text=True, bufsize=1, env=env)
            deadline = time.time() + int(cfg.get("dsh_timeout_seconds") or 3 * 3600)
            proc.stdin.write(text)
            proc.stdin.close()
            for line in proc.stdout:
                line = line.rstrip("\n")
                with open(p["raw"], "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                turn.feed(ev)
                if ev.get("type") == "tool_call":
                    append_jsonl(os.path.join(p["session"], "tool-audit.jsonl"),
                                 {"ts": int(time.time()), "tool": ev.get("tool"), "args": ev.get("input"), "worker": "dsh"})
                shown = format_event(ev)
                if shown:
                    live(p, shown)
                if time.time() > deadline:
                    turn.errors.append("timeout: dsh ran past the fleet time limit")
                    proc.kill()
                    break
            code = proc.wait()
        if turn.session:
            with open(session_file(p), "w") as f:
                f.write(turn.session)
    except Exception as e:                      # a broken install must end in an ERROR result, not a hang
        turn.errors.append(f"fleet: {type(e).__name__}: {e}"[:300])
    try:
        tail = open(stderr_path, encoding="utf-8", errors="replace").read()[-2000:]
    except OSError:
        tail = ""
    res = turn.result(code, tail)
    append_jsonl(p["results_log"], res)
    live(p, f"{time.strftime('%H:%M:%S')} ⏹ dsh exited ({code}): {res['status']}")
    return res


def loop(slug, cfg, p, parse_message, live, runner=run_task, once=False):
    """Deliver inbox messages to dsh one by one. Returns when a message is meant for agy:
    the caller exits and systemd restarts the unit, which then starts agy."""
    log("session", f"{slug}: dsh worker ready")
    while True:
        try:
            done = int(open(p["cursor"]).read().strip() or 0)
        except (FileNotFoundError, ValueError):
            done = 0
        try:
            with open(p["inbox"], encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            lines = []
        for i in range(done, len(lines)):
            parsed = parse_message(lines[i])
            if parsed and worker_of(lines[i]) != "dsh":
                set_worker(p, "agy")            # cursor stays: the restarted session delivers this message
                live(p, f"{time.strftime('%H:%M:%S')} ♻️ next message is for agy: restarting")
                return
            # the cursor moves BEFORE the run: a crash must not replay (and pay for) the same task forever
            with open(p["cursor"], "w") as c:
                c.write(str(i + 1))
            if parsed:
                msg, fresh, want = parsed
                runner(p, cfg, str(msg["message"].get("content") or ""), fresh, want, live)
        if once:
            return
        time.sleep(2)
