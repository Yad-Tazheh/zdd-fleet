#!/usr/bin/env python3
"""agy-fleet root helper: approvals + integrity watchdog (runs as root).

Everything agyw writes is hostile input:
  * requests arrive in requests-in/<slug>/ (each sandboxed session can only write its own
    folder). The slug comes from the folder; repo + issue come from the WATCHER's state,
    never from the request file.
  * a request is a PLAN: 1..20 printable-ASCII commands. Commands that mention any path agy
    can write (workspace, session, home) are refused, so approved content cannot change later.
  * the card shows every command, the count and the full sha256 of the plan. Approval =
    owner comment "/approve <id> <sha16>". The helper runs ITS OWN spooled copy, in order,
    stopping at the first failure, with a fixed env, cwd=/ and a timeout.
Watchdog: any hooks.json in a place agy loads hooks from that differs from the managed copy,
or a plugin carrying hooks -> stop all sessions, write PAUSED, alert the owner.
"""
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet.common import (load_config, paths, run, read_json, write_json_atomic, log, fence,  # noqa: E402
                          parse_preapproved, safe_read, MARK)

MAX_REQ_BYTES = 16384
MAX_CMD = 2000
MAX_CMDS = 20
SHA_SHOWN = 16
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8", "HOME": "/root"}
SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
MANAGED_HOOKS = "/opt/agy-fleet/hooks/hooks.json"
AGYW_HOME = "/home/agyw"
# paths agy can write, plus ways to build paths at run time: refused inside approved commands
# early refusal only; the real wall is the sandbox in sandbox_argv()
AGY_WRITABLE = re.compile(r"agy-fleet|agyw|/tmp|proc/|~|\$HOME|\$\{HOME|\$\(|[<>]\(|`|\beval\b|\bsource\b|(^|[;&|]\s*)\.\s")
REFUSALS_PER_HOUR = 3


def sandbox_argv(cmd):
    """Approved commands run as root, but in a transient unit that cannot see anything agy can
    write (its state, home, and its PrivateTmp under /tmp), so a path trick cannot feed agy's
    content to root. Needs systemd >= 235 (--pipe)."""
    argv = ["systemd-run", "--wait", "--pipe", "--collect", "--quiet", "--working-directory=/",
            "-p", "PrivateTmp=yes", "-p", "RuntimeMaxSec=900",
            "-p", "InaccessiblePaths=-/var/lib/agy-fleet", "-p", "InaccessiblePaths=-/home/agyw"]
    for k, v in SAFE_ENV.items():
        argv.append(f"--setenv={k}={v}")
    return argv + ["/bin/bash", "-c", cmd]


def plan_sha(cmds):
    return hashlib.sha256("\n".join(cmds).encode("ascii")).hexdigest()


def valid_text(s, limit):
    """Printable ASCII only (no control, bidi or other unicode tricks), bounded length."""
    return isinstance(s, str) and 0 < len(s) <= limit and all(0x20 <= ord(ch) <= 0x7E for ch in s)


def validate_plan(req):
    """Return (cmds, reason) or raise ValueError with a short reason."""
    if not isinstance(req, dict):
        raise ValueError("not an object")
    cmds = req.get("cmds")
    if isinstance(req.get("cmd"), str) and cmds is None:
        cmds = [req["cmd"]]
    if not (isinstance(cmds, list) and 1 <= len(cmds) <= MAX_CMDS):
        raise ValueError("cmds must be a list of 1..20 commands")
    for c in cmds:
        if not valid_text(c, MAX_CMD):
            raise ValueError("commands must be printable ASCII, max 2000 chars, no newlines")
        if "````" in c:
            raise ValueError("commands may not contain four backticks")
        if AGY_WRITABLE.search(c):
            raise ValueError("a command mentions agy's files or /tmp, or builds a path at run time")
    reason = req.get("reason") or "-"
    if not valid_text(reason, 300):
        raise ValueError("bad reason")
    return cmds, reason


def read_request_safely(slug_dir, name, spool_dir):
    """Move one dropped file into the root-only spool, then parse it. Returns dict or None."""
    if not re.fullmatch(r"[0-9a-f]{32}\.json", name):
        try:
            os.unlink(os.path.join(slug_dir, name))
        except OSError:
            pass
        return None
    src = os.path.join(slug_dir, name)
    dst = os.path.join(spool_dir, "in-" + name)
    try:
        st = os.lstat(src)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_REQ_BYTES:
            os.unlink(src)
            return None
        os.rename(src, dst)                       # agyw can no longer reach this path
        fd = os.open(dst, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            raw = f.read(MAX_REQ_BYTES + 1)
        os.unlink(dst)
        if len(raw) > MAX_REQ_BYTES:
            return None
        return json.loads(raw.decode("ascii"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def approval_matches(body, rid, sha_shown):
    m = re.fullmatch(r"\s*/approve\s+(\d+)\s+([0-9a-f]{16})\s*", body or "", re.I)
    return bool(m) and int(m.group(1)) == rid and m.group(2).lower() == sha_shown


def rejection_matches(body, rid):
    m = re.fullmatch(r"\s*/reject\s+(\d+)\b.*", body or "", re.I | re.S)
    return bool(m) and int(m.group(1)) == rid


def card_text(item, host, timeout_s, pre=False):
    """The approval card. boss/fleet_approve.py re-parses this exact format and re-checks the sha."""
    head = (f"🔐 **Approval #{item['id']}** for agy@{host}" if not pre else
            f"✅ **Approval #{item['id']}** for agy@{host}: pre-approved in the issue, running now")
    lines = [head, "", f"Reason: {item['reason']}", "",
             f"Plan: {len(item['cmds'])} command(s), run in order as root, stops at the first failure.", ""]
    for i, c in enumerate(item["cmds"], 1):
        lines += [f"{i}.", fence(c), ""]
    lines.append(f"plan sha256 `{item['sha']}`")
    if not pre:
        lines += ["", f"Approve: `/approve {item['id']} {item['sha'][:SHA_SHOWN]}`   Reject: `/reject {item['id']}`",
                  f"(expires in {timeout_s // 3600} h)"]
    return "\n".join(lines)


class Helper:
    def __init__(self, cfg, gh_call=None, root=None, runner=None, system=None):
        self.cfg = cfg
        self.p = paths(root=root)
        self.root = root
        self.gh_call = gh_call or self._gh
        self.runner = runner or self._run_cmd
        self.system = system or (lambda *a: run(["systemctl", *a], check=False))
        self.spool = self.p["requests"]
        self.state_path = os.path.join(self.spool, "state.json")
        self.state = read_json(self.state_path, None) or {"next_id": 1, "pending": {}, "strikes": {}}
        self.state.setdefault("strikes", {})

    # ---- GitHub (own token, from a root-only file, passed via env, never argv) ----
    def _gh(self, argv, input_text=None):
        env = dict(SAFE_ENV)
        with open("/etc/agy-fleet/helper.token") as f:
            env["GH_TOKEN"] = f.read().strip()
        return run(["gh", *argv], env=env, input_text=input_text, timeout=90)

    def api(self, path, method="GET", data=None):
        argv = ["api", "-X", method, path] + (["--input", "-"] if data is not None else [])
        r = self.gh_call(argv, input_text=json.dumps(data) if data is not None else None)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def comment(self, repo, issue, body):
        self.api(f"repos/{repo}/issues/{issue}/comments", "POST", {"body": f"{body}\n\n{MARK}"})

    def save(self):
        write_json_atomic(self.state_path, self.state, mode=0o600)

    def task_for_slug(self, slug):
        """repo + issue for a slug, from the watcher's state (agy cannot write it)."""
        ws = read_json(self.p["watcher_state"], {}) or {}
        key = ((ws.get("slugs") or {}).get(slug) or {}).get("current")
        t = (ws.get("tasks") or {}).get(key or "")
        if not t or t.get("slug") != slug:
            return None
        return t["repo"], int(t["issue"])

    # ---- requests ----
    def ingest(self):
        base = self.p["requests_in"]
        if not os.path.isdir(base):
            return
        for slug in sorted(os.listdir(base)):
            sdir = os.path.join(base, slug)
            if not SLUG_RE.match(slug) or not stat.S_ISDIR(os.lstat(sdir).st_mode):
                continue
            for name in sorted(os.listdir(sdir)):
                self.ingest_one(slug, sdir, name)

    def ingest_one(self, slug, sdir, name):
        req = read_request_safely(sdir, name, self.spool)
        target = self.task_for_slug(slug)
        if req is None or target is None:
            log("helper", f"dropped request {slug}/{name!r}: unreadable or no active task")
            return
        repo, issue = target
        try:
            cmds, reason = validate_plan(req)
        except ValueError as e:
            if self.refusal_allowed(slug):
                self.comment(repo, issue, f"🚫 agy@{self.cfg['host']} filed a request that was refused: {e}.")
            self.write_result({"id": 0, "slug": slug, "repo": repo, "issue": issue, "cmds": req.get("cmds") or [req.get("cmd")]},
                              f"refused ({e})")
            return
        if sum(1 for x in self.state["pending"].values() if x["slug"] == slug) >= self.cfg["max_pending_approvals_per_issue"]:
            self.write_result({"id": 0, "slug": slug, "repo": repo, "issue": issue, "cmds": cmds}, "rate-limited")
            return
        rid = self.state["next_id"]
        self.state["next_id"] += 1
        item = {"id": rid, "slug": slug, "repo": repo, "issue": issue, "cmds": cmds, "reason": reason,
                "sha": plan_sha(cmds), "created": int(time.time())}
        if self.preapproved(item):
            self.comment(repo, issue, card_text(item, self.cfg["host"], self.cfg["approval_timeout_seconds"], pre=True))
            self.execute(item)
            return
        self.state["pending"][str(rid)] = item
        self.comment(repo, issue, card_text(item, self.cfg["host"], self.cfg["approval_timeout_seconds"]))
        self.api(f"repos/{repo}/issues/{issue}/labels", "POST", {"labels": ["needs-approval"]})
        log("helper", f"request #{rid} filed for {repo}#{issue}")

    def refusal_allowed(self, slug):
        """At most REFUSALS_PER_HOUR refusal comments per slug, so spam cannot bury approvals."""
        now = time.time()
        r = [t for t in self.state.setdefault("refusals", {}).get(slug, []) if now - t < 3600]
        ok = len(r) < REFUSALS_PER_HOUR
        if ok:
            r.append(now)
        self.state["refusals"][slug] = r
        return ok

    def comments_since(self, repo, issue, since):
        out, page = [], 1
        while page <= 50:
            got = self.api(f"repos/{repo}/issues/{issue}/comments?per_page=100&since={since}&page={page}") or []
            out += got
            if len(got) < 100:
                break
            page += 1
        return out

    def preapproved(self, item):
        """Pre-approval counts only if EVERY command is pre-approved and the issue author and
        every editor is the owner."""
        owner = self.cfg["owner_login"].lower()
        iss = self.api(f"repos/{item['repo']}/issues/{item['issue']}") or {}
        if (iss.get("user") or {}).get("login", "").lower() != owner:
            return False
        allowed = set(parse_preapproved(iss.get("body") or ""))
        if not all(c in allowed for c in item["cmds"]):
            return False
        owner_name, name = item["repo"].split("/", 1)
        q = ("query($o:String!,$n:String!,$i:Int!){repository(owner:$o,name:$n){issue(number:$i)"
             "{userContentEdits(first:100){nodes{editor{login}}}}}}")
        r = self.gh_call(["api", "graphql", "-f", f"query={q}", "-f", f"o={owner_name}",
                          "-f", f"n={name}", "-F", f"i={item['issue']}"])
        nodes = (((json.loads(r.stdout).get("data") or {}).get("repository") or {}).get("issue") or {}) \
            .get("userContentEdits", {}).get("nodes", [])
        return all(((n.get("editor") or {}).get("login", "")).lower() == owner for n in nodes)

    def check_decisions(self):
        owner = self.cfg["owner_login"].lower()
        now = time.time()
        for rid, item in list(self.state["pending"].items()):
            try:
                self._decide(rid, item, owner, now)
            except Exception as e:      # one broken repo must not block the other approvals
                log("helper", f"approval #{rid}: {e}")

    def _decide(self, rid, item, owner, now):
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(item["created"] - 60))
        comments = self.comments_since(item["repo"], item["issue"], since)
        decided = None
        for c in comments:
            if (c.get("user") or {}).get("login", "").lower() != owner:
                continue
            if approval_matches(c.get("body"), item["id"], item["sha"][:SHA_SHOWN]):
                decided = "approve"
            elif rejection_matches(c.get("body"), item["id"]):
                decided = "reject"
        if decided == "approve":
            del self.state["pending"][rid]
            self.save()                 # on disk before running: a crash must never run it twice
            self.execute(item)
        elif decided == "reject":
            del self.state["pending"][rid]
            self.finish_request(item, "rejected by the owner")
        elif now - item["created"] > self.cfg["approval_timeout_seconds"]:
            del self.state["pending"][rid]
            self.finish_request(item, "expired (no answer in time)")

    def _run_cmd(self, cmd):
        try:
            r = subprocess.run(sandbox_argv(cmd), env=SAFE_ENV, cwd="/", stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=960)
            return r.returncode, (r.stdout + r.stderr)
        except subprocess.TimeoutExpired:
            return 124, "timed out after 900 s"

    def execute(self, item):
        log_dir = self.root or "/var/log/agy-fleet"
        os.makedirs(log_dir, exist_ok=True)
        outputs, code = [], 0
        for i, cmd in enumerate(item["cmds"], 1):
            code, out = self.runner(cmd)
            outputs.append(f"$ {cmd}\n{out}\n[exit {code}]")
            with open(os.path.join(log_dir, "audit.log"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": int(time.time()), "id": item["id"], "step": i, "repo": item["repo"],
                                    "issue": item["issue"], "sha": item["sha"], "cmd": cmd, "exit": code}) + "\n")
            if code != 0:
                outputs.append(f"stopped at step {i} of {len(item['cmds'])}")
                break
        output = "\n".join(outputs)
        self.comment(item["repo"], item["issue"],
                     f"🧾 **Approval #{item['id']}** ran on {self.cfg['host']}: exit {code}\n\n{fence(output, 4000)}")
        self.finish_request(item, "ran", code, output)

    def finish_request(self, item, outcome, code=None, output=""):
        if outcome != "ran" and item.get("id"):
            self.comment(item["repo"], item["issue"], f"🚫 Approval #{item['id']}: {outcome}.")
        self.write_result(item, outcome, code, output)

    def write_result(self, item, outcome, code=None, output=""):
        res = {"id": item.get("id"), "slug": item["slug"], "repo": item["repo"], "issue": item["issue"],
               "cmds": item.get("cmds"), "outcome": outcome, "exit": code, "output": output[-6000:]}
        write_json_atomic(os.path.join(self.p["results"], f"{int(time.time() * 1000)}-{item.get('id', 0)}.json"),
                          res, mode=0o640)

    # ---- watchdog ----
    def scan_hooks(self, managed_bytes, agyw_home=AGYW_HOME):
        """Return a list of problems. Uses lstat and never follows symlinks."""
        problems = []
        ws_root = os.path.join(self.p["root"], "ws")
        if os.path.isdir(ws_root):
            for slug in os.listdir(ws_root):
                # only once that session has really started (grace for the first copy)
                if not os.path.exists(os.path.join(self.p["root"], "sessions", slug, "raw.jsonl")):
                    continue
                problems += self._check_file(os.path.join(ws_root, slug, ".agents", "hooks.json"), managed_bytes)
                problems += self._check_hooks_loaded(slug)
        ignore = set(self.cfg.get("watchdog_ignore", []))   # calibrated per host in phase 2
        for dirpath, dirnames, filenames in os.walk(os.path.join(agyw_home, ".gemini"), followlinks=False):
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                if fn == "hooks.json" and full not in ignore:
                    problems.append(f"unexpected hooks file {full}")
        return problems

    def _check_hooks_loaded(self, slug):
        """agy used tools but the audit hook never wrote: hooks are not loading (untrusted workspace?)."""
        sdir = os.path.join(self.p["root"], "sessions", slug)
        raw = safe_read(os.path.join(sdir, "raw.jsonl"), 64 * 1024 * 1024)
        if raw is None:
            return []
        used_tools = re.search(rb'"step_type":\s*"tool"', raw) is not None   # init lists "tools": ignore
        if used_tools and not os.path.lexists(os.path.join(sdir, "tool-audit.jsonl")):
            return [f"hooks are not loading for {slug}: tools ran but no audit lines"]
        return []

    def _check_file(self, path, managed_bytes):
        if not os.path.lexists(path):
            return [f"missing {path}"]
        data = safe_read(path, 65536)
        if data is None:
            return [f"not a regular file: {path}"]
        if data != managed_bytes:
            return [f"modified {path}"]
        return []

    def watchdog(self, managed=None):
        if managed is None:
            try:
                with open(MANAGED_HOOKS, "rb") as f:
                    managed = f.read()
            except FileNotFoundError:
                return
        problems = self.scan_hooks(managed)
        key = "\n".join(sorted(problems))
        # two checks in a row with the same problem before pausing (no false alarm mid-copy)
        if not problems:
            self.state["strikes"] = {}
            return
        if self.state["strikes"].get("last") != key:
            self.state["strikes"] = {"last": key}
            return
        if os.path.exists(self.p["paused"]):
            return
        with open(self.p["paused"], "w") as f:
            f.write(key + "\n")
        self.system("stop", "agy-session@*.service")
        log("helper", "WATCHDOG: " + "; ".join(problems))
        if self.cfg.get("alert_issue") and self.cfg.get("alert_repo"):
            self.comment(self.cfg["alert_repo"], self.cfg["alert_issue"],
                         f"🚨 agy@{self.cfg['host']} PAUSED by the watchdog. All sessions stopped.\n\n"
                         f"{fence(key)}\n\nInvestigate, then remove `{self.p['paused']}` to resume.")

    def tick(self):
        self.watchdog()
        self.ingest()
        self.check_decisions()
        self.save()


def main():
    cfg = load_config()
    if os.geteuid() != 0:
        sys.exit("helper must run as root")
    h = Helper(cfg)
    log("helper", f"started for host:{cfg['host']}")
    while True:
        try:
            h.tick()
        except Exception as e:
            log("helper", f"tick error: {e}")
        time.sleep(cfg["helper_poll_seconds"])


if __name__ == "__main__":
    main()
