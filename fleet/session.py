#!/usr/bin/env python3
"""agy session runner for one repo (runs as agyw inside agy-session@<slug>.service).

Keeps ONE agy process open (--input-format stream-json), feeds it the inbox lines the
watcher appends, and writes:
  raw.jsonl      every event (data for the watcher)
  results.jsonl  one line per finished turn
  live.log       readable lines (what `agent-watch` shows)
Phase-0 facts: an errored turn ends the agy process (exit 3), and --conversation <id>
restores memory. So this script exits with agy's code and systemd restarts it.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet.common import load_config, paths, append_jsonl, log, SLUG_RE  # noqa: E402
from fleet.fmt import format_event  # noqa: E402
from fleet import dsh  # noqa: E402

MANAGED_HOOKS = "/opt/agy-fleet/hooks/hooks.json"
GRAPHIFY = "/opt/agy-fleet/graphify-venv/bin/graphify"


def live(p, line):
    with open(p["live"], "a", encoding="utf-8") as f:
        f.write(line + "\n")


def prepare_workspace(p, cfg):
    os.makedirs(os.path.join(p["ws"], ".agents"), exist_ok=True)
    shutil.copyfile(MANAGED_HOOKS, os.path.join(p["ws"], ".agents", "hooks.json"))
    if not os.path.isdir(os.path.join(p["repo"], ".git")):
        subprocess.run(["git", "config", "--global", "--add", "safe.directory", p["mirror"]], check=False)
        subprocess.run(["git", "clone", "--no-hardlinks", p["mirror"], p["repo"]], check=True)
    # agyw has no global git identity; without one the first commit fails
    host = cfg.get("host") or "server"
    subprocess.run(["git", "-C", p["repo"], "config", "user.name", f"agy@{host}"], check=False)
    subprocess.run(["git", "-C", p["repo"], "config", "user.email", f"agy-{host}@agy-fleet.invalid"], check=False)
    live(p, f"{time.strftime('%H:%M:%S')} 🕸️ {refresh_graph(p['repo'])}")


def refresh_graph(repo, graphify=None, timeout=300):
    """Build or refresh the repo's code graph (AST only: no LLM, no key) so agy can query it
    instead of reading files. Never fatal: a worker without a graph still works."""
    graphify = graphify or GRAPHIFY
    if not os.path.exists(graphify):
        return "graphify not installed (run install/graphify.sh)"
    try:
        tracked = subprocess.run(["git", "-C", repo, "ls-files", "--", "graphify-out"],
                                 capture_output=True, text=True, timeout=60).stdout.strip()
        if tracked:
            return "graph is committed in this repo: using it as it is"
        exclude = os.path.join(repo, ".git", "info", "exclude")
        os.makedirs(os.path.dirname(exclude), exist_ok=True)
        have = open(exclude, encoding="utf-8").read() if os.path.exists(exclude) else ""
        if "graphify-out/" not in have.split():
            with open(exclude, "a", encoding="utf-8") as f:
                f.write("\ngraphify-out/\n.graphify_python\n")
        r = subprocess.run([graphify, "update", "."], cwd=repo, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return f"graph refresh failed: {type(e).__name__}"
    if r.returncode != 0:
        return f"graph refresh failed (exit {r.returncode})"
    m = re.search(r"Rebuilt: (\d+) nodes, (\d+) edges", r.stdout + r.stderr)
    return f"code graph ready ({m.group(1)} nodes, {m.group(2)} edges)" if m else "code graph ready"


def build_argv(cfg, conversation):
    argv = [cfg["agy_bin"], "--input-format", "stream-json", "--output-format", "stream-json",
            "--dangerously-skip-permissions", "--model", cfg["model"]]
    if conversation:
        argv += ["--conversation", conversation]
    return argv + ["-p", ""]


def valid_message(line):
    try:
        m = json.loads(line)
    except json.JSONDecodeError:
        return False
    return m.get("event") == "user" and isinstance(m.get("message"), dict)


MODEL_RE = re.compile(r"^[A-Za-z0-9._/:-]{1,80}$")


def parse_message(line):
    """Inbox line -> (message for agy, fresh flag, wanted model), or None if it is not a user message."""
    if not valid_message(line):
        return None
    m = json.loads(line)
    model = m.get("model") if isinstance(m.get("model"), str) and MODEL_RE.match(m.get("model")) else ""
    return {"event": "user", "message": m["message"]}, m.get("fresh") is True, model


def model_file(p):
    return os.path.join(p["session"], "model")


def needs_restart(fresh, want, clean, model):
    """A new task wants an empty conversation; a model change needs a new agy process."""
    return (fresh and not clean) or bool(want and want != model)


def prepare_restart(p, fresh, want):
    if fresh:
        try:
            os.remove(p["conversation"])
        except FileNotFoundError:
            pass
    if want:
        with open(model_file(p), "w") as f:
            f.write(want)


def feeder(proc, p, stop, clean=True, model="", restarting=None):
    """Send new inbox lines to agy, advancing a cursor so nothing is sent twice.
    clean: this agy process has an empty conversation so far. model: the model it runs."""
    while not stop.is_set() and proc.poll() is None:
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
            line = lines[i]
            parsed = parse_message(line)
            if parsed and dsh.worker_of(line) == "dsh":
                # leave the cursor alone: the restarted session runs this message with dsh
                dsh.set_worker(p, "dsh")
                live(p, f"{time.strftime('%H:%M:%S')} ♻️ next message is for dsh: restarting")
                if restarting is not None:
                    restarting.set()
                proc.terminate()
                return
            if parsed:
                msg, fresh, want = parsed
                if needs_restart(fresh, want, clean, model):
                    # leave the cursor alone: the restarted session delivers this message
                    prepare_restart(p, fresh, want)
                    live(p, f"{time.strftime('%H:%M:%S')} ♻️ new task: restarting agy with a fresh conversation"
                            f" (model={want or model})")
                    if restarting is not None:
                        restarting.set()        # the result agy prints while dying is not a task result
                    proc.terminate()
                    return
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                clean = False
                live(p, f"{time.strftime('%H:%M:%S')} 📨 message #{i + 1} sent to agy")
            with open(p["cursor"], "w") as c:
                c.write(str(i + 1))
        time.sleep(2)


def tally(ev, use):
    """Add one stream event to the per-turn usage tally."""
    if ev.get("event") != "step_update":
        return
    su = ev.get("step_update") or {}
    if su.get("state") != "DONE":
        return
    if su.get("step_type") == "agent_response":
        tok = (su.get("usage") or {}).get("total_tokens", 0)
        use["tokens"] += tok if isinstance(tok, int) and tok > 0 else 0
        use["steps"] += 1
    elif su.get("step_type") == "tool":
        use["tools"] += 1


def main(slug):
    if not SLUG_RE.match(slug):
        sys.exit("bad slug")
    cfg = load_config()
    p = paths(slug)
    os.makedirs(p["session"], exist_ok=True)
    prepare_workspace(p, cfg)
    if dsh.current_worker(p) == "dsh":
        dsh.loop(slug, cfg, p, parse_message, live)
        sys.exit(0)                 # a message for agy arrived: systemd restarts the unit
    conv = ""
    if os.path.exists(p["conversation"]):
        conv = open(p["conversation"]).read().strip()
    try:
        want = open(model_file(p)).read().strip()
    except FileNotFoundError:
        want = ""
    model = want if MODEL_RE.match(want) and want in (cfg.get("models") or []) else cfg["model"]
    argv = build_argv(dict(cfg, model=model), conv)
    log("session", f"{slug}: starting agy (conversation={conv or 'new'}, model={model})")
    proc = subprocess.Popen(argv, cwd=p["ws"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    stop, restarting = threading.Event(), threading.Event()
    threading.Thread(target=feeder, args=(proc, p, stop, not conv, model, restarting), daemon=True).start()
    use = {"tokens": 0, "steps": 0, "tools": 0}     # per-turn tally, reported with the result
    for line in proc.stdout:
        line = line.rstrip("\n")
        with open(p["raw"], "a", encoding="utf-8") as f:
            f.write(line + "\n")
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            live(p, f"{time.strftime('%H:%M:%S')} · {line[:200]}")
            continue
        if ev.get("event") == "init" and ev.get("conversation_id") and not restarting.is_set():
            with open(p["conversation"], "w") as f:
                f.write(ev["conversation_id"])
        tally(ev, use)
        if ev.get("event") == "result" and not restarting.is_set():
            r = ev.get("result") or {}
            append_jsonl(p["results_log"], {"ts": int(time.time()), "status": r.get("status"),
                                            "response": r.get("response", ""), "error": r.get("error", ""),
                                            "conversation_id": r.get("conversation_id", ""), **use})
            use = {"tokens": 0, "steps": 0, "tools": 0}
        shown = format_event(ev, slug.split("__", 1)[-1])
        if shown:
            live(p, shown)
    stop.set()
    code = proc.wait()
    how = "a fresh conversation" if restarting.is_set() else "the same conversation"
    live(p, f"{time.strftime('%H:%M:%S')} ⏹ agy exited ({code}); systemd restarts it with {how}")
    sys.exit(code)


if __name__ == "__main__":
    main(sys.argv[1])
